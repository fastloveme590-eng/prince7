"""Zero-dependency direct Chromium + lightweight CDP Python shim.

Replaces Playwright's persistent Node.js driver so Chrome runs independently
with minimal RAM/CPU overhead while preserving the Playwright-style API used
by messenger_call_audio*.py.
"""

from __future__ import annotations

import atexit
import base64
import glob
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

_UNSET = object()
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC5B11B"


def _find_chrome_executable() -> str:
    candidates = sorted(
        glob.glob("/root/.cache/ms-playwright/chromium-*/chrome-linux64/chrome"),
        reverse=True,
    )
    candidates.extend(
        sorted(
            glob.glob("/root/.cache/ms-playwright/chromium-*/chrome-linux/chrome"),
            reverse=True,
        )
    )
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    raise FileNotFoundError("Chromium/Chrome executable not found")


def _cleanup_dead_singleton(profile_dir: str) -> None:
    lock = Path(profile_dir) / "SingletonLock"
    if not lock.is_symlink():
        return
    try:
        target = os.readlink(lock)
        m = re.search(r"-(\d+)$", target)
        if not m:
            return
        pid = int(m.group(1))
        if Path(f"/proc/{pid}").exists():
            return
        for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            p = Path(profile_dir) / name
            if p.exists() or p.is_symlink():
                p.unlink()
    except Exception:
        pass


def _mask_bytes(data: bytes, mask: bytes) -> bytes:
    n = len(data)
    if not n:
        return b""
    kr = (mask * ((n + 3) // 4))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(kr, "big")).to_bytes(n, "big")


class _WSClient:
    """Minimal RFC 6455 WebSocket client over localhost TCP (stdlib only)."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        self._sock = socket.create_connection((host, port), timeout=timeout)
        try:
            self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self._buf = bytearray()
        self._write_lock = threading.Lock()
        self._closed = False
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        self._sock.sendall(req)
        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                self.close()
                raise ConnectionError("WebSocket handshake EOF")
            self._buf.extend(chunk)
            if len(self._buf) > 65536:
                self.close()
                raise ConnectionError("WebSocket handshake header too large")
        hdr_end = self._buf.index(b"\r\n\r\n") + 4
        header_text = bytes(self._buf[:hdr_end]).decode("latin-1", errors="replace")
        del self._buf[:hdr_end]
        lines = header_text.splitlines()
        if not lines or " 101 " not in lines[0] + " ":
            self.close()
            raise ConnectionError(f"WebSocket handshake failed: {lines[0] if lines else ''}")
        expected = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        got = headers.get("sec-websocket-accept", "")
        if not got:
            self.close()
            raise ConnectionError(f"WebSocket missing accept hdr={lines!r}")
        self._sock.settimeout(1.0)

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            if self._closed:
                raise ConnectionError("WebSocket closed")
            try:
                chunk = self._sock.recv(max(65536, n - len(self._buf)))
            except socket.timeout:
                continue
            except OSError as e:
                raise ConnectionError(str(e)) from e
            if not chunk:
                self._closed = True
                raise ConnectionError("WebSocket EOF")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._closed:
            raise ConnectionError("WebSocket closed")
        n = len(payload)
        mask = os.urandom(4)
        hdr = bytearray([0x80 | (opcode & 0x0F)])
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", n))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", n))
        hdr.extend(mask)
        frame = bytes(hdr) + _mask_bytes(payload, mask)
        with self._write_lock:
            if self._closed:
                raise ConnectionError("WebSocket closed")
            self._sock.sendall(frame)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self) -> str:
        chunks = []
        while not self._closed:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mkey = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length) if length else b""
            if masked and length:
                payload = _mask_bytes(payload, mkey)
            if opcode == 0x8:
                self.close()
                raise ConnectionError("WebSocket closed by Chrome")
            if opcode == 0x9:
                try:
                    self._send_frame(0xA, payload)
                except Exception:
                    pass
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x0, 0x1, 0x2):
                chunks.append(payload)
                if fin:
                    return b"".join(chunks).decode("utf-8", errors="replace")
        raise ConnectionError("WebSocket closed")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


class _CDPConn:
    def __init__(self, ws_url: str, on_event: Callable[[dict[str, Any]], None]) -> None:
        self._ws = _WSClient(ws_url, timeout=10.0)
        self._on_event = on_event
        self._lock = threading.Lock()
        self._next_id = 0
        self._pending: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                raw = self._ws.recv_text()
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                cid = msg.get("id")
                if cid is not None:
                    with self._lock:
                        slot = self._pending.get(cid)
                    if slot is not None:
                        ev, box = slot
                        box.append(msg)
                        ev.set()
                elif "method" in msg:
                    try:
                        _q = getattr(self, "_ev_q", None)
                        if _q is None:
                            _q = queue.Queue()
                            self._ev_q = _q
                            def _ev_worker(_wq=_q, _cb=self._on_event):
                                while True:
                                    _m = _wq.get()
                                    if _m is None:
                                        break
                                    try:
                                        _cb(_m)
                                    except Exception:
                                        pass
                            threading.Thread(target=_ev_worker, daemon=True).start()
                        _q.put(msg)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            self._closed = True
            with self._lock:
                pending = list(self._pending.values())
                self._pending.clear()
            for ev, box in pending:
                box.append({"error": {"message": "CDP disconnected"}})
                ev.set()
            try:
                self._on_event({"method": "__cdp_disconnected__", "params": {}})
            except Exception:
                pass

    def send(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
        session_id: Optional[str] = None,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        if self._closed:
            raise ConnectionError(f"CDP closed before {method}")
        ev = threading.Event()
        box: list[dict[str, Any]] = []
        with self._lock:
            if self._closed:
                raise ConnectionError(f"CDP closed before {method}")
            self._next_id += 1
            cid = self._next_id
            self._pending[cid] = (ev, box)
        payload: dict[str, Any] = {"id": cid, "method": method}
        if params:
            payload["params"] = params
        if session_id:
            payload["sessionId"] = session_id
        try:
            self._ws.send_text(json.dumps(payload, separators=(",", ":")))
            if not ev.wait(timeout):
                raise TimeoutError(f"CDP timeout on {method}")
            if not box:
                raise ConnectionError(f"CDP empty response on {method}")
            resp = box[0]
            if "error" in resp:
                err = resp["error"]
                raise RuntimeError(f"CDP {method}: {err.get('message', err)}")
            return resp.get("result") or {}
        finally:
            with self._lock:
                self._pending.pop(cid, None)

    def close(self) -> None:
        self._closed = True
        self._ws.close()


_RESOLVE_JS = r"""(spec, op, payload) => {
  const splitTop = (s, sep) => {
    const out = [];
    let cur = "", q = "", esc = false, depth = 0;
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (esc) { cur += ch; esc = false; continue; }
      if (ch === "\\" && q) { cur += ch; esc = true; continue; }
      if (q) { cur += ch; if (ch === q) q = ""; continue; }
      if (ch === '"' || ch === "'") { q = ch; cur += ch; continue; }
      if (ch === "(" || ch === "[") depth++;
      else if (ch === ")" || ch === "]") depth = Math.max(0, depth - 1);
      if (depth === 0 && s.slice(i, i + sep.length) === sep) {
        out.push(cur.trim());
        cur = "";
        i += sep.length - 1;
        continue;
      }
      cur += ch;
    }
    if (cur.trim()) out.push(cur.trim());
    return out;
  };

  const isVisible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const st = window.getComputedStyle(el);
    if (!st) return true;
    return st.display !== "none" && st.visibility !== "hidden" && parseFloat(st.opacity || "1") > 0;
  };

  const getRoleName = (el) => {
    return (
      el.getAttribute("aria-label") ||
      el.getAttribute("title") ||
      el.getAttribute("placeholder") ||
      el.innerText ||
      el.textContent ||
      ""
    ).trim();
  };

  const matchRole = (root, raw) => {
    const m = raw.match(/^([a-zA-Z0-9_-]+)(?:\[(.*)\])?$/);
    if (!m) return [];
    const role = m[1].toLowerCase();
    const attrStr = m[2] || "";
    const roleMap = {
      button: 'button, [role="button"], input[type="button"], input[type="submit"]',
      link: 'a[href], [role="link"]',
      textbox: 'input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="button"]):not([type="submit"]), textarea, [contenteditable="true"], [role="textbox"]',
      checkbox: 'input[type="checkbox"], [role="checkbox"]',
      radio: 'input[type="radio"], [role="radio"]',
      switch: '[role="switch"]',
      tab: '[role="tab"]',
      menuitem: '[role="menuitem"]',
      dialog: 'dialog, [role="dialog"]',
      heading: 'h1,h2,h3,h4,h5,h6,[role="heading"]',
      img: 'img,[role="img"]',
      listitem: 'li,[role="listitem"]',
      option: 'option,[role="option"]',
      region: '[role="region"],section[aria-label]',
      gridcell: 'td,[role="gridcell"]',
    };
    const q = roleMap[role] || `[role="${role}"]`;
    let els = Array.from(root.querySelectorAll(q));
    let nameWant = null, exact = false, ci = false;
    const nm = attrStr.match(/name\s*=\s*(["'])(.*?)\1(\s*i)?/i);
    if (nm) { nameWant = nm[2]; ci = !!nm[3]; }
    if (/\bexact\s*=\s*true\b/i.test(attrStr)) exact = true;
    if (nameWant !== null) {
      const target = exact ? nameWant : nameWant.toLowerCase();
      els = els.filter((el) => {
        const got = getRoleName(el);
        if (exact && !ci) return got === nameWant;
        if (exact && ci) return got.toLowerCase() === nameWant.toLowerCase();
        return got.toLowerCase().includes(target);
      });
    }
    return els;
  };

  const queryOneStep = (root, rawSel) => {
    let sel = rawSel.trim();
    if (sel.startsWith("css=")) sel = sel.slice(4).trim();
    if (sel.startsWith("xpath=") || sel.startsWith("//") || sel.startsWith("(//")) {
      const xp = sel.startsWith("xpath=") ? sel.slice(6) : sel;
      const snap = document.evaluate(xp, root, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
      const res = [];
      for (let i = 0; i < snap.snapshotLength; i++) res.push(snap.snapshotItem(i));
      return res;
    }
    if (sel.startsWith("role=")) return matchRole(root, sel.slice(5).trim());
    if (sel.startsWith("text=")) {
      let t = sel.slice(5).trim();
      let exact = false;
      if ((t.startsWith('"') && t.endsWith('"')) || (t.startsWith("'") && t.endsWith("'"))) {
        exact = true; t = t.slice(1, -1);
      }
      const low = t.toLowerCase();
      const all = Array.from(root.querySelectorAll("*")).filter((el) => {
        if (el.tagName === "SCRIPT" || el.tagName === "STYLE") return false;
        const txt = (el.innerText || el.textContent || "").trim();
        if (!txt) return false;
        return exact ? txt === t : txt.toLowerCase().includes(low);
      });
      return all.filter((el) => !all.some((other) => other !== el && el.contains(other)));
    }
    const ht = sel.match(/^(.*):has-text\((["'])(.*?)\2\)(.*)$/);
    if (ht) {
      const base = (ht[1] + ht[4]).trim() || "*";
      const want = ht[3].toLowerCase();
      return Array.from(root.querySelectorAll(base)).filter((el) =>
        (el.innerText || el.textContent || "").toLowerCase().includes(want)
      );
    }
    const parts = splitTop(sel, ",");
    if (parts.length > 1) {
      const seen = new Set(), out = [];
      for (const p of parts) {
        for (const el of queryOneStep(root, p)) {
          if (!seen.has(el)) { seen.add(el); out.push(el); }
        }
      }
      return out;
    }
    try {
      return Array.from(root.querySelectorAll(sel));
    } catch (e) {
      return [];
    }
  };

  let cur = [document];
  for (const step of spec) {
    if (step.kind === "sel") {
      const chain = splitTop(step.sel, ">>");
      for (const part of chain) {
        const next = [], seen = new Set();
        for (const r of cur) {
          for (const el of queryOneStep(r, part)) {
            if (!seen.has(el)) { seen.add(el); next.push(el); }
          }
        }
        cur = next;
      }
    } else if (step.kind === "nth") {
      const idx = step.idx < 0 ? cur.length + step.idx : step.idx;
      cur = idx >= 0 && idx < cur.length ? [cur[idx]] : [];
    } else if (step.kind === "filter") {
      if (step.has_text) {
        const w = String(step.has_text).toLowerCase();
        cur = cur.filter((el) => (el.innerText || el.textContent || "").toLowerCase().includes(w));
      }
      if (step.has_not_text) {
        const w = String(step.has_not_text).toLowerCase();
        cur = cur.filter((el) => !(el.innerText || el.textContent || "").toLowerCase().includes(w));
      }
    }
  }

  if (op === "count") return cur.length;
  const el = cur[0] || null;
  if (!el) return op === "visible" || op === "enabled" || op === "checked" ? false : null;
  if (op === "visible") return isVisible(el);
  if (op === "enabled") return !el.disabled;
  if (op === "checked") return !!el.checked;
  if (op === "inner_text") return el.innerText ?? el.textContent ?? "";
  if (op === "text_content") return el.textContent ?? "";
  if (op === "inner_html") return el.innerHTML ?? "";
  if (op === "get_attr") return el.getAttribute(payload);
  if (op === "scroll") { el.scrollIntoView({ block: "center", inline: "center" }); return true; }
  if (op === "box") {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 && r.height <= 0) return null;
    return { x: r.left, y: r.top, width: r.width, height: r.height };
  }
  if (op === "eval_click") {
    el.scrollIntoView({ block: "center", inline: "center" });
    el.click();
    return true;
  }
  if (op === "focus") { el.focus(); return true; }
  if (op === "fill") {
    el.focus();
    const val = String(payload ?? "");
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(el, val); else el.value = val;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }
  if (op === "eval_fn") {
    const fn = new Function("el", "arg", "return (" + payload.expr + ")(el, arg);");
    return fn(el, payload.arg);
  }
  return null;
}"""


def _eval_js(
    conn: _CDPConn,
    session_id: str,
    expression: str,
    arg: Any = _UNSET,
    context_id: Optional[int] = None,
    timeout: float = 15.0,
) -> Any:
    s = expression.strip()
    has_arg = arg is not _UNSET
    arg_js = json.dumps(arg) if has_arg else ""
    s_clean = s[:-1].rstrip() if s.endswith(";") else s
    wrapped = (
        "(async () => {\n"
        f"  const __v = (\n{s_clean}\n  );\n"
        f"  if (typeof __v === 'function') return await __v({arg_js});\n"
        "  return await __v;\n"
        "})()"
    )
    params: dict[str, Any] = {
        "expression": wrapped,
        "returnByValue": True,
        "awaitPromise": True,
    }
    if context_id is not None:
        params["contextId"] = context_id
    res = conn.send("Runtime.evaluate", params, session_id=session_id, timeout=timeout)
    exc = res.get("exceptionDetails")
    if exc:
        txt = (exc.get("exception") or {}).get("description") or exc.get("text") or "JS error"
        if "SyntaxError" in txt and not has_arg:
            p2 = {"expression": s, "returnByValue": True, "awaitPromise": True}
            if context_id is not None:
                p2["contextId"] = context_id
            res = conn.send("Runtime.evaluate", p2, session_id=session_id, timeout=timeout)
            exc2 = res.get("exceptionDetails")
            if exc2:
                t2 = (exc2.get("exception") or {}).get("description") or exc2.get("text") or "JS error"
                raise RuntimeError(t2)
        else:
            raise RuntimeError(txt)
    r = res.get("result") or {}
    return r.get("value")


def _call_resolve(
    conn: _CDPConn,
    session_id: str,
    spec: list[dict[str, Any]],
    op: str,
    payload: Any = None,
    context_id: Optional[int] = None,
    timeout: float = 20.0,
) -> Any:
    expr = (
        f"({_RESOLVE_JS})("
        f"{json.dumps(spec)}, {json.dumps(op)}, {json.dumps(payload)})"
    )
    params: dict[str, Any] = {
        "expression": expr,
        "returnByValue": True,
        "awaitPromise": True,
    }
    if context_id is not None:
        params["contextId"] = context_id
    res = conn.send("Runtime.evaluate", params, session_id=session_id, timeout=timeout)
    exc = res.get("exceptionDetails")
    if exc:
        txt = (exc.get("exception") or {}).get("description") or exc.get("text") or "JS error"
        raise RuntimeError(txt)
    return (res.get("result") or {}).get("value")


class CDPMouse:
    def __init__(self, page: "CDPPage") -> None:
        self._page = page
        self._x = 0.0
        self._y = 0.0

    def _send(self, etype: str, x: float, y: float, button: str = "none", click_count: int = 0, **extra: Any) -> None:
        params: dict[str, Any] = {"type": etype, "x": float(x), "y": float(y)}
        if button != "none":
            params["button"] = button
            params["clickCount"] = int(click_count)
        params.update(extra)
        self._page._send("Input.dispatchMouseEvent", params)

    def move(self, x: float, y: float, steps: int = 1) -> None:
        steps = max(1, int(steps or 1))
        sx, sy = self._x, self._y
        for i in range(1, steps + 1):
            nx = sx + (float(x) - sx) * i / steps
            ny = sy + (float(y) - sy) * i / steps
            self._send("mouseMoved", nx, ny)
        self._x, self._y = float(x), float(y)

    def down(self, button: str = "left", click_count: int = 1) -> None:
        self._send("mousePressed", self._x, self._y, button=button, click_count=click_count)

    def up(self, button: str = "left", click_count: int = 1) -> None:
        self._send("mouseReleased", self._x, self._y, button=button, click_count=click_count)

    def click(self, x: float, y: float, button: str = "left", delay: float = 0, click_count: int = 1) -> None:
        self.move(x, y)
        self.down(button=button, click_count=click_count)
        if delay:
            time.sleep(float(delay) / 1000.0)
        self.up(button=button, click_count=click_count)

    def dblclick(self, x: float, y: float, button: str = "left", delay: float = 0) -> None:
        self.click(x, y, button=button, delay=delay, click_count=1)
        self.click(x, y, button=button, delay=delay, click_count=2)

    def wheel(self, delta_x: float, delta_y: float) -> None:
        self._send("mouseWheel", self._x, self._y, deltaX=float(delta_x), deltaY=float(delta_y))


class CDPKeyboard:
    _SPECIAL = {
        "Enter": (13, "Enter", "\r"),
        "Escape": (27, "Escape", ""),
        "Tab": (9, "Tab", ""),
        "Backspace": (8, "Backspace", ""),
        "Delete": (46, "Delete", ""),
        "ArrowLeft": (37, "ArrowLeft", ""),
        "ArrowUp": (38, "ArrowUp", ""),
        "ArrowRight": (39, "ArrowRight", ""),
        "ArrowDown": (40, "ArrowDown", ""),
        "Home": (36, "Home", ""),
        "End": (35, "End", ""),
        "PageUp": (33, "PageUp", ""),
        "PageDown": (34, "PageDown", ""),
        "Space": (32, "Space", " "),
        " ": (32, "Space", " "),
    }

    def __init__(self, page: "CDPPage") -> None:
        self._page = page

    def press(self, key: str, delay: float = 0) -> None:
        parts = key.split("+")
        mods = 0
        main = parts[-1]
        for m in parts[:-1]:
            ml = m.lower()
            if ml in ("alt",):
                mods |= 1
            elif ml in ("control", "ctrl"):
                mods |= 2
            elif ml in ("meta", "cmd"):
                mods |= 4
            elif ml in ("shift",):
                mods |= 8
        if main in self._SPECIAL:
            vk, code, text = self._SPECIAL[main]
            p = {"key": " " if main == "Space" else main, "code": code, "windowsVirtualKeyCode": vk, "modifiers": mods}
            if text and not (mods & 6):
                p["text"] = text
            self._page._send("Input.dispatchKeyEvent", {"type": "keyDown", **p})
            if delay:
                time.sleep(float(delay) / 1000.0)
            self._page._send("Input.dispatchKeyEvent", {"type": "keyUp", **p})
        elif len(main) == 1:
            vk = ord(main.upper())
            p = {"key": main, "windowsVirtualKeyCode": vk, "modifiers": mods}
            if not (mods & 6):
                p["text"] = main
            self._page._send("Input.dispatchKeyEvent", {"type": "keyDown", **p})
            if delay:
                time.sleep(float(delay) / 1000.0)
            self._page._send("Input.dispatchKeyEvent", {"type": "keyUp", **p})
        else:
            self._page._send("Input.insertText", {"text": main})

    def type(self, text: str, delay: float = 0) -> None:
        if not delay:
            self._page._send("Input.insertText", {"text": text})
            return
        for ch in text:
            self._page._send("Input.insertText", {"text": ch})
            time.sleep(float(delay) / 1000.0)


class CDPLocator:
    def __init__(self, target: Any, spec: list[dict[str, Any]]) -> None:
        self._target = target
        self._spec = spec

    def _run(self, op: str, payload: Any = None, timeout: float = 10.0) -> Any:
        return self._target._resolve(self._spec, op, payload=payload, timeout=timeout)

    def _page(self) -> "CDPPage":
        return self._target._owner_page()

    @property
    def first(self) -> "CDPLocator":
        return CDPLocator(self._target, self._spec + [{"kind": "nth", "idx": 0}])

    @property
    def last(self) -> "CDPLocator":
        return CDPLocator(self._target, self._spec + [{"kind": "nth", "idx": -1}])

    def nth(self, index: int) -> "CDPLocator":
        return CDPLocator(self._target, self._spec + [{"kind": "nth", "idx": int(index)}])

    def locator(self, selector: str) -> "CDPLocator":
        return CDPLocator(self._target, self._spec + [{"kind": "sel", "sel": selector}])

    def filter(self, has_text: Optional[str] = None, has_not_text: Optional[str] = None, **_: Any) -> "CDPLocator":
        return CDPLocator(
            self._target,
            self._spec + [{"kind": "filter", "has_text": has_text, "has_not_text": has_not_text}],
        )

    def count(self, timeout: Optional[float] = None) -> int:
        return int(self._run("count", timeout=max(2.0, (timeout or 5000) / 1000.0)) or 0)

    def all(self) -> list["CDPLocator"]:
        return [self.nth(i) for i in range(self.count())]

    def is_visible(self, timeout: Optional[float] = None) -> bool:
        return bool(self._run("visible", timeout=max(2.0, (timeout or 5000) / 1000.0)))

    def is_enabled(self, timeout: Optional[float] = None) -> bool:
        return bool(self._run("enabled", timeout=max(2.0, (timeout or 5000) / 1000.0)))

    def is_checked(self, timeout: Optional[float] = None) -> bool:
        return bool(self._run("checked", timeout=max(2.0, (timeout or 5000) / 1000.0)))

    def inner_text(self, timeout: Optional[float] = None) -> str:
        v = self._run("inner_text", timeout=max(2.0, (timeout or 5000) / 1000.0))
        return "" if v is None else str(v)

    def text_content(self, timeout: Optional[float] = None) -> Optional[str]:
        v = self._run("text_content", timeout=max(2.0, (timeout or 5000) / 1000.0))
        return None if v is None else str(v)

    def inner_html(self, timeout: Optional[float] = None) -> str:
        v = self._run("inner_html", timeout=max(2.0, (timeout or 5000) / 1000.0))
        return "" if v is None else str(v)

    def get_attribute(self, name: str, timeout: Optional[float] = None) -> Optional[str]:
        return self._run("get_attr", name, timeout=max(2.0, (timeout or 5000) / 1000.0))

    def bounding_box(self, timeout: Optional[float] = None) -> Optional[dict[str, float]]:
        return self._run("box", timeout=max(2.0, (timeout or 5000) / 1000.0))

    def scroll_into_view_if_needed(self, timeout: Optional[float] = None) -> None:
        self._run("scroll", timeout=max(2.0, (timeout or 5000) / 1000.0))

    def _wait_box(self, timeout_ms: float) -> Optional[dict[str, float]]:
        deadline = time.monotonic() + max(0.5, timeout_ms / 1000.0)
        while time.monotonic() < deadline:
            try:
                if self._run("count"):
                    self._run("scroll")
                    box = self._run("box")
                    if box and box.get("width", 0) > 0 and box.get("height", 0) > 0:
                        return box
            except Exception:
                pass
            time.sleep(0.12)
        return None

    def click(
        self,
        timeout: Optional[float] = None,
        force: bool = False,
        button: str = "left",
        delay: float = 0,
        position: Optional[dict[str, float]] = None,
        **_: Any,
    ) -> None:
        t_ms = timeout if timeout is not None else 5000
        if force:
            if not self._run("eval_click", timeout=max(2.0, t_ms / 1000.0)):
                raise RuntimeError("Locator click target not found")
            return
        box = self._wait_box(t_ms)
        if not box:
            if self._run("eval_click", timeout=3.0):
                return
            raise TimeoutError(f"Locator click timed out: {self._spec}")
        if position:
            cx = box["x"] + float(position.get("x", box["width"] / 2))
            cy = box["y"] + float(position.get("y", box["height"] / 2))
        else:
            cx = box["x"] + box["width"] / 2.0
            cy = box["y"] + box["height"] / 2.0
        self._page().mouse.click(cx, cy, button=button, delay=delay)

    def dblclick(self, timeout: Optional[float] = None, **kw: Any) -> None:
        box = self._wait_box(timeout if timeout is not None else 5000)
        if not box:
            raise TimeoutError(f"Locator dblclick timed out: {self._spec}")
        self._page().mouse.dblclick(box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0)

    def hover(self, timeout: Optional[float] = None, **_: Any) -> None:
        box = self._wait_box(timeout if timeout is not None else 5000)
        if box:
            self._page().mouse.move(box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0)

    def fill(self, value: str, timeout: Optional[float] = None, **_: Any) -> None:
        if not self._run("fill", str(value), timeout=max(2.0, (timeout or 5000) / 1000.0)):
            raise RuntimeError("Locator fill target not found")

    def press(self, key: str, timeout: Optional[float] = None, **_: Any) -> None:
        self._run("focus", timeout=max(2.0, (timeout or 5000) / 1000.0))
        self._page().keyboard.press(key)

    def wait_for(self, state: str = "visible", timeout: Optional[float] = None) -> None:
        deadline = time.monotonic() + max(0.5, (timeout or 5000) / 1000.0)
        while time.monotonic() < deadline:
            cnt = self.count()
            if state == "attached" and cnt > 0:
                return
            if state == "detached" and cnt == 0:
                return
            if state == "visible" and cnt > 0 and self.is_visible():
                return
            if state == "hidden" and (cnt == 0 or not self.is_visible()):
                return
            time.sleep(0.15)
        raise TimeoutError(f"Locator wait_for({state}) timed out")

    def evaluate(self, expression: str, arg: Any = None, timeout: Optional[float] = None) -> Any:
        return self._run("eval_fn", {"expr": expression, "arg": arg}, timeout=max(2.0, (timeout or 5000) / 1000.0))


class CDPFrame:
    def __init__(self, page: "CDPPage", frame_id: str, url: str, name: str = "", parent_id: Optional[str] = None) -> None:
        self._page = page
        self._frame_id = frame_id
        self.url = url
        self.name = name
        self._parent_id = parent_id

    def _owner_page(self) -> "CDPPage":
        return self._page

    def _target_session_and_ctx(self) -> tuple[str, Optional[int]]:
        if not self._parent_id:
            return self._page._session_id, None
        ctx = self._page._ctx
        oopif_sid = ctx._get_iframe_session(self._frame_id)
        if oopif_sid:
            return oopif_sid, None
        world_ctx = self._page._get_frame_world(self._frame_id)
        return self._page._session_id, world_ctx

    def _resolve(self, spec: list[dict[str, Any]], op: str, payload: Any = None, timeout: float = 10.0) -> Any:
        sid, cid = self._target_session_and_ctx()
        return _call_resolve(self._page._ctx._conn, sid, spec, op, payload=payload, context_id=cid, timeout=timeout)

    def evaluate(self, expression: str, arg: Any = _UNSET, timeout: float = 25.0) -> Any:
        sid, cid = self._target_session_and_ctx()
        return _eval_js(self._page._ctx._conn, sid, expression, arg=arg, context_id=cid, timeout=timeout)

    def locator(self, selector: str) -> CDPLocator:
        return CDPLocator(self, [{"kind": "sel", "sel": selector}])

    def is_detached(self) -> bool:
        return self._page.is_closed()


class CDPPage:
    def __init__(self, ctx: "CDPBrowserContext", target_id: str, session_id: str, url: str = "") -> None:
        self._ctx = ctx
        self._target_id = target_id
        self._session_id = session_id
        self._url = url
        self._closed = False
        self._ready = threading.Event()
        self._dcl_ev = threading.Event()
        self._load_ev = threading.Event()
        self._world_cache: dict[str, int] = {}
        self._listeners: dict[str, list[Callable[..., Any]]] = {}
        self.mouse = CDPMouse(self)
        self.keyboard = CDPKeyboard(self)

    def _owner_page(self) -> "CDPPage":
        return self

    def _send(self, method: str, params: Optional[dict[str, Any]] = None, timeout: float = 20.0) -> dict[str, Any]:
        return self._ctx._conn.send(method, params, session_id=self._session_id, timeout=timeout)

    def _get_frame_world(self, frame_id: str) -> int:
        if frame_id in self._world_cache:
            return self._world_cache[frame_id]
        if len(self._world_cache) > 64:
            self._world_cache.clear()
        res = self._send("Page.createIsolatedWorld", {"frameId": frame_id, "worldName": "cdp_helper"})
        cid = int(res["executionContextId"])
        self._world_cache[frame_id] = cid
        return cid

    def _resolve(self, spec: list[dict[str, Any]], op: str, payload: Any = None, timeout: float = 10.0) -> Any:
        return _call_resolve(self._ctx._conn, self._session_id, spec, op, payload=payload, timeout=timeout)

    @property
    def url(self) -> str:
        return self._url

    def is_closed(self) -> bool:
        return self._closed or self._ctx._closed

    def title(self) -> str:
        return str(self.evaluate("document.title || ''") or "")

    def content(self) -> str:
        return str(self.evaluate("document.documentElement ? document.documentElement.outerHTML : ''") or "")

    def bring_to_front(self) -> None:
        try:
            self._send("Page.bringToFront", timeout=5.0)
        except Exception:
            pass

    def add_init_script(self, script: str) -> None:
        self._send("Page.addScriptToEvaluateOnNewDocument", {"source": script})

    def evaluate(self, expression: str, arg: Any = _UNSET, timeout: float = 25.0) -> Any:
        return _eval_js(self._ctx._conn, self._session_id, expression, arg=arg, timeout=timeout)

    def locator(self, selector: str) -> CDPLocator:
        return CDPLocator(self, [{"kind": "sel", "sel": selector}])

    def wait_for_timeout(self, timeout: float) -> None:
        time.sleep(max(0.0, float(timeout) / 1000.0))

    def wait_for_load_state(self, state: str = "load", timeout: float = 30000) -> None:
        deadline = time.monotonic() + max(0.5, float(timeout) / 1000.0)
        want = ("interactive", "complete") if state == "domcontentloaded" else ("complete",)
        while time.monotonic() < deadline:
            try:
                rs = self.evaluate("document.readyState", timeout=5.0)
                if rs in want:
                    if state == "networkidle":
                        time.sleep(0.5)
                    return
            except Exception:
                pass
            time.sleep(0.15)

    def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: float = 30000) -> None:
        self._ready.wait(timeout=4.0)
        self._dcl_ev.clear()
        self._load_ev.clear()
        self._world_cache.clear()
        t_s = max(1.0, float(timeout) / 1000.0)
        res = self._send("Page.navigate", {"url": url}, timeout=min(t_s, 30.0))
        if res.get("errorText"):
            raise RuntimeError(f"Navigation failed: {res['errorText']}")
        self._url = url
        if wait_until == "commit":
            return
        if wait_until == "domcontentloaded":
            if not self._dcl_ev.wait(timeout=t_s):
                self.wait_for_load_state("domcontentloaded", timeout=2000)
        else:
            if not self._load_ev.wait(timeout=t_s):
                self.wait_for_load_state(wait_until, timeout=2000)

    def reload(self, wait_until: str = "domcontentloaded", timeout: float = 30000) -> None:
        self._dcl_ev.clear()
        self._load_ev.clear()
        self._world_cache.clear()
        self._send("Page.reload", timeout=max(5.0, float(timeout) / 1000.0))
        if wait_until == "domcontentloaded":
            self._dcl_ev.wait(timeout=max(1.0, float(timeout) / 1000.0))
        else:
            self._load_ev.wait(timeout=max(1.0, float(timeout) / 1000.0))

    @property
    def frames(self) -> list[CDPFrame]:
        try:
            tree = self._send("Page.getFrameTree", timeout=5.0).get("frameTree") or {}
        except Exception:
            return [CDPFrame(self, self._target_id, self._url)]
        out: list[CDPFrame] = []

        def walk(node: dict[str, Any], parent_id: Optional[str]) -> None:
            fr = node.get("frame") or {}
            fid = fr.get("id", "")
            if fid:
                out.append(CDPFrame(self, fid, fr.get("url", ""), fr.get("name", ""), parent_id))
            for ch in node.get("childFrames") or []:
                walk(ch, fid or parent_id)

        walk(tree, None)
        return out or [CDPFrame(self, self._target_id, self._url)]

    def on(self, event: str, handler: Callable[..., Any]) -> None:
        self._listeners.setdefault(event, []).append(handler)

    def once(self, event: str, handler: Callable[..., Any]) -> None:
        def wrapper(*args: Any, **kw: Any) -> Any:
            self.remove_listener(event, wrapper)
            return handler(*args, **kw)
        self.on(event, wrapper)

    def remove_listener(self, event: str, handler: Callable[..., Any]) -> None:
        lst = self._listeners.get(event)
        if lst and handler in lst:
            lst.remove(handler)

    def _emit(self, event: str, *args: Any) -> None:
        for cb in list(self._listeners.get(event) or []):
            try:
                cb(*args)
            except Exception:
                pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._ctx._conn.send("Target.closeTarget", {"targetId": self._target_id}, timeout=5.0)
        except Exception:
            pass
        self._ctx._drop_page(self._target_id)


class _CDPSession:
    def __init__(self, ctx: 'CDPBrowserContext', page: 'CDPPage') -> None:
        self._ctx, self._page = ctx, page
    def send(self, method: str, params=None):
        return self._ctx._conn.send(method, params, session_id=self._page._session_id, timeout=15.0)
    def detach(self) -> None: pass
    def on(self, event: str, handler) -> None: pass
    def remove_listener(self, event: str, handler) -> None: pass


class CDPBrowserContext:
    def __init__(self, proc: subprocess.Popen, cdp_port: int, ws_url: str, permissions: Optional[list[str]] = None) -> None:
        self._proc = proc
        self._cdp_port = cdp_port
        self._closed = False
        self._lock = threading.Lock()
        self._pages: dict[str, CDPPage] = {}
        self._iframes: dict[str, str] = {}
        self._injected: dict[str, set[int]] = {}
        self._init_scripts: list[str] = []
        self._listeners: dict[str, list[Callable[..., Any]]] = {}
        self._first_page_ev = threading.Event()
        self._evt_q: "queue.Queue[tuple[str, dict[str, Any]]]" = queue.Queue(maxsize=256)

        self._conn = _CDPConn(ws_url, self._on_event)
        self._worker = threading.Thread(target=self._event_worker, daemon=True)
        self._worker.start()

        if permissions:
            mapped = []
            for perm in permissions:
                if perm == "microphone":
                    mapped.append("audioCapture")
                elif perm == "camera":
                    mapped.append("videoCapture")
                else:
                    mapped.append(perm)
            for origin in (
                "https://www.messenger.com",
                "https://messenger.com",
                "https://www.facebook.com",
                "https://facebook.com",
            ):
                try:
                    self._conn.send("Browser.grantPermissions", {"permissions": mapped, "origin": origin}, timeout=5.0)
                except Exception:
                    pass

        self._conn.send(
            "Target.setAutoAttach",
            {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True},
            timeout=10.0,
        )
        try:
            self._conn.send("Target.setDiscoverTargets", {"discover": True}, timeout=5.0)
        except Exception:
            pass

        if not self._first_page_ev.wait(timeout=4.0):
            try:
                self.new_page()
            except Exception:
                pass
        else:
            p0 = self.pages[0] if self.pages else None
            if p0:
                p0._ready.wait(timeout=4.0)

    def _get_iframe_session(self, frame_id: str) -> Optional[str]:
        with self._lock:
            return self._iframes.get(frame_id)

    def _find_page_by_session(self, session_id: Optional[str]) -> Optional[CDPPage]:
        if not session_id:
            return None
        with self._lock:
            for pg in self._pages.values():
                if pg._session_id == session_id:
                    return pg
        return None

    def _drop_page(self, target_id: str) -> None:
        pg = None
        with self._lock:
            pg = self._pages.pop(target_id, None)
            if pg:
                self._injected.pop(pg._session_id, None)
        if pg:
            pg._closed = True
            pg._emit("close", pg)

    def _on_event(self, msg: dict[str, Any]) -> None:
        method = msg.get("method", "")
        params = msg.get("params") or {}
        sid = msg.get("sessionId")
        if method == "__cdp_disconnected__":
            self._closed = True
            with self._lock:
                pages = list(self._pages.values())
            for pg in pages:
                pg._closed = True
            return
        if method == "Page.domContentEventFired":
            pg = self._find_page_by_session(sid)
            if pg:
                pg._dcl_ev.set()
            return
        if method == "Page.loadEventFired":
            pg = self._find_page_by_session(sid)
            if pg:
                pg._load_ev.set()
            return
        if method == "Page.frameNavigated":
            fr = params.get("frame") or {}
            if not fr.get("parentId"):
                pg = self._find_page_by_session(sid)
                if pg:
                    pg._url = fr.get("url", pg._url)
                    pg._world_cache.clear()
            return
        if method == "Target.targetInfoChanged":
            ti = params.get("targetInfo") or {}
            tid = ti.get("targetId")
            with self._lock:
                pg = self._pages.get(tid)
            if pg and ti.get("url"):
                pg._url = ti["url"]
            return
        if method in ("Target.attachedToTarget", "Target.detachedFromTarget", "Target.targetDestroyed"):
            try:
                self._evt_q.put_nowait((method, params))
            except queue.Full:
                pass

    def _inject_missing(self, session_id: str) -> None:
        with self._lock:
            scripts = list(enumerate(self._init_scripts))
            done = self._injected.setdefault(session_id, set())
        for idx, js in scripts:
            if idx in done:
                continue
            try:
                self._conn.send("Page.addScriptToEvaluateOnNewDocument", {"source": js}, session_id=session_id, timeout=5.0)
                with self._lock:
                    self._injected.setdefault(session_id, set()).add(idx)
            except Exception:
                pass

    def _event_worker(self) -> None:
        while not self._closed:
            try:
                method, params = self._evt_q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if method == "Target.attachedToTarget":
                    ti = params.get("targetInfo") or {}
                    sid = params.get("sessionId")
                    tid = ti.get("targetId", "")
                    ttype = ti.get("type", "")
                    if not sid:
                        continue
                    if ttype == "page":
                        is_new = False
                        with self._lock:
                            pg = self._pages.get(tid)
                            if pg is None:
                                pg = CDPPage(self, tid, sid, ti.get("url", ""))
                                self._pages[tid] = pg
                                is_new = True
                            else:
                                pg._session_id = sid
                                pg._url = ti.get("url", pg._url)
                        try:
                            self._conn.send("Page.enable", session_id=sid, timeout=5.0)
                        except Exception:
                            pass
                        self._inject_missing(sid)
                        pg._ready.set()
                        self._first_page_ev.set()
                        if is_new:
                            self._emit("page", pg)
                    elif ttype == "iframe":
                        with self._lock:
                            self._iframes[tid] = sid
                        try:
                            self._conn.send("Page.enable", session_id=sid, timeout=5.0)
                        except Exception:
                            pass
                        self._inject_missing(sid)
                    else:
                        try:
                            self._conn.send("Target.detachFromTarget", {"sessionId": sid}, timeout=3.0)
                        except Exception:
                            pass
                elif method == "Target.detachedFromTarget":
                    sid = params.get("sessionId")
                    tid = params.get("targetId")
                    with self._lock:
                        self._injected.pop(sid, None)
                        if tid in self._iframes:
                            self._iframes.pop(tid, None)
                elif method == "Target.targetDestroyed":
                    tid = params.get("targetId")
                    if tid:
                        with self._lock:
                            self._iframes.pop(tid, None)
                        self._drop_page(tid)
            except Exception:
                pass

    @property
    def pages(self) -> list[CDPPage]:
        with self._lock:
            return [p for p in self._pages.values() if not p._closed]

    def new_page(self) -> CDPPage:
        res = self._conn.send("Target.createTarget", {"url": "about:blank"}, timeout=10.0)
        tid = res["targetId"]
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with self._lock:
                pg = self._pages.get(tid)
            if pg is not None and pg._ready.is_set():
                return pg
            time.sleep(0.05)
        att = self._conn.send("Target.attachToTarget", {"targetId": tid, "flatten": True}, timeout=5.0)
        sid = att["sessionId"]
        with self._lock:
            pg = self._pages.get(tid) or CDPPage(self, tid, sid, "about:blank")
            pg._session_id = sid
            self._pages[tid] = pg
        self._conn.send("Page.enable", session_id=sid, timeout=5.0)
        self._inject_missing(sid)
        pg._ready.set()
        return pg

    def add_init_script(self, script: str) -> None:
        with self._lock:
            idx = len(self._init_scripts)
            self._init_scripts.append(script)
            sids = [p._session_id for p in self._pages.values() if not p._closed] + list(self._iframes.values())
        for sid in sids:
            try:
                self._conn.send("Page.addScriptToEvaluateOnNewDocument", {"source": script}, session_id=sid, timeout=5.0)
                with self._lock:
                    self._injected.setdefault(sid, set()).add(idx)
            except Exception:
                pass

    def on(self, event: str, handler: Callable[..., Any]) -> None:
        self._listeners.setdefault(event, []).append(handler)

    def remove_listener(self, event: str, handler: Callable[..., Any]) -> None:
        lst = self._listeners.get(event)
        if lst:
            try: lst.remove(handler)
            except ValueError: pass

    def new_cdp_session(self, page: CDPPage) -> _CDPSession:
        return _CDPSession(self, page)

    def _emit(self, event: str, *args: Any) -> None:
        for cb in list(self._listeners.get(event) or []):
            try:
                cb(*args)
            except Exception:
                pass

    def set_default_timeout(self, timeout: float) -> None:
        pass

    def set_default_navigation_timeout(self, timeout: float) -> None:
        pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._conn.send("Browser.close", timeout=3.0)
        except Exception:
            pass
        self._conn.close()
        try:
            self._proc.wait(timeout=4.0)
        except Exception:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
            except Exception:
                pass
            try:
                self._proc.wait(timeout=2.0)
            except Exception:
                try:
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGKILL)
                except Exception:
                    pass


def _wait_ws_url(cdp_port: int, proc: subprocess.Popen, timeout: float = 20.0) -> str:
    url = f"http://127.0.0.1:{cdp_port}/json/version"
    deadline = time.monotonic() + timeout
    last_err = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Chrome exited early with code {proc.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                ws = data.get("webSocketDebuggerUrl")
                if ws:
                    return ws
        except Exception as e:
            last_err = str(e)
        time.sleep(0.15)
    raise TimeoutError(f"Chrome CDP port {cdp_port} not ready: {last_err}")


class _ChromiumShim:
    def __init__(self, cdp_port: int) -> None:
        self._cdp_port = cdp_port
        self._active_ctx: Optional[CDPBrowserContext] = None

    def launch_persistent_context(
        self,
        user_data_dir: str,
        headless: bool = False,
        env: Optional[dict[str, str]] = None,
        ignore_default_args: Optional[list[str]] = None,
        args: Optional[list[str]] = None,
        permissions: Optional[list[str]] = None,
        **_: Any,
    ) -> CDPBrowserContext:
        os.makedirs(user_data_dir, exist_ok=True)
        _cleanup_dead_singleton(user_data_dir)
        exe = _find_chrome_executable()
        ign = set(ignore_default_args or [])
        cmd_args = [
            exe,
            f"--user-data-dir={user_data_dir}",
            f"--remote-debugging-port={self._cdp_port}",
            "--remote-debugging-address=127.0.0.1",
            "--no-default-browser-check",
        ]
        if headless:
            cmd_args.append("--headless=new")
        for a in args or []:
            if a.startswith("--remote-debugging-"):
                continue
            if a.startswith("--user-data-dir"):
                continue
            cmd_args.append(a)
        if "--disable-dev-shm-usage" not in ign and not any(
            a.startswith("--disable-dev-shm-usage") for a in cmd_args
        ):
            cmd_args.append("--disable-dev-shm-usage")
        cmd_args.append("about:blank")

        log_path = f"/tmp/cdp_chrome_{self._cdp_port}.log"
        logf = open(log_path, "ab")
        try:
            proc = subprocess.Popen(
                cmd_args,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=logf,
                stderr=logf,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            logf.close()

        try:
            ws_url = _wait_ws_url(self._cdp_port, proc, timeout=20.0)
            ctx = CDPBrowserContext(proc, self._cdp_port, ws_url, permissions=permissions)
        except Exception:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                pass
            raise

        self._active_ctx = ctx
        atexit.register(ctx.close)
        prev = signal.getsignal(signal.SIGTERM)
        if prev in (signal.SIG_DFL, None):
            def _on_sigterm(_signum, _frame):
                raise KeyboardInterrupt()
            try:
                signal.signal(signal.SIGTERM, _on_sigterm)
            except Exception:
                pass
        return ctx


class _PlaywrightShim:
    def __init__(self, cdp_port: int) -> None:
        self.chromium = _ChromiumShim(cdp_port)

    def __enter__(self) -> "_PlaywrightShim":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        ctx = self.chromium._active_ctx
        if ctx is not None and not ctx._closed:
            ctx.close()
        return False


def make_playwright(cdp_port: int):
    from playwright.sync_api import sync_playwright as _real_pw
    return _real_pw
