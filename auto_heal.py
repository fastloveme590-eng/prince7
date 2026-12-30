#!/usr/bin/env python3
"""Hardened rolling auto-heal + cold-start + remote join/leave for IDs 2-5 (ID 1 permanently locked)."""
import argparse, fcntl, json, os, re, signal, subprocess, sys, time, unicodedata
from pathlib import Path

BASE = Path("/root/prince7")
CFG_FILE = BASE / "autoheal_config.json"
STATE_FILE = BASE / "autoheal_runtime.json"
ALIAS_FILE = BASE / "gc_aliases.json"
LOCK_FILE = Path("/tmp/auto_heal.lock")

def bot_lock_path(bid: int) -> Path:
    return Path(f"/tmp/auto_heal_bot_{int(bid)}.lock")
LOG_FILE = Path("/var/log/auto_heal.log")
ROLL_SH = "/usr/local/bin/prince_roll.sh"
HARD_LOCKED_IDS = set()

def _read_profile(script_path: Path, fallback: str) -> str:
    try:
        m = re.search(r'PROFILE_DIR\s*=\s*os\.path\.join\(BASE_DIR,\s*"([^"]+)"\)', script_path.read_text(encoding="utf-8"))
        if m:
            return m.group(1)
    except Exception:
        pass
    return fallback

BOTS = {
    i: {
        "script": str(BASE / f"messenger_call_audio{i}.py"),
        "profile": _read_profile(BASE / f"messenger_call_audio{i}.py", f"prince_profile_{i}"),
        "display": f":10{i}",
        "cmd_file": f"/tmp/prince_browser_cmd_{i}.json",
        "res_file": f"/tmp/prince_browser_res_{i}.json",
        "hb_file": f"/tmp/prince_hb_{i}.json",
        "url_file": str(BASE / f"autoheal_url_{i}.json"),
        "log_file": f"/tmp/prince_roll_{i}.log",
    }
    for i in (2, 3, 4, 5)
}
BOTS[1] = {
    "script": str(BASE / "messenger_call_audio.py"),
    "profile": _read_profile(BASE / "messenger_call_audio.py", "messenger_browser_profile_3"),
    "display": ":101",
    "cmd_file": "/tmp/prince_browser_cmd_1.json",
    "res_file": "/tmp/prince_browser_res_1.json",
    "hb_file": "/tmp/prince_hb_1.json",
    "url_file": str(BASE / "autoheal_url_1.json"),
    "log_file": "/tmp/prince_roll_1.log",
}

def _norm(s: str) -> str:
    nk = unicodedata.normalize("NFKD", str(s or "").strip())
    asc = "".join(ch for ch in nk if not unicodedata.combining(ch))
    asc = re.sub(r"[^a-zA-Z0-9\s]", " ", asc.encode("ascii", "ignore").decode("ascii"))
    asc = re.sub(r"\s+", " ", asc).strip().lower()
    return asc or re.sub(r"\s+", " ", str(s or "")).strip().lower()

def _extract_tid(u: str) -> str:
    u = str(u or "")
    m = re.search(r"/messages/(?:e2ee/)?t/(\d+)", u)
    if m:
        return m.group(1)
    m = re.search(r"group_thread_id=(\d+)", u)
    if m:
        return m.group(1)
    return ""

def log(msg: str):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

def atomic_json(path: Path, data: dict):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)

def load_json(path: Path, default: dict) -> dict:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        pass
    return dict(default)

def load_cfg() -> dict:
    cfg = load_json(CFG_FILE, {})
    cfg.setdefault("enabled", False)
    cfg.setdefault("protected_ids", [1])
    cfg.setdefault("allowed_ids", [2, 3, 4, 5])
    cfg.setdefault("ram_mb_limit", 1536)
    cfg.setdefault("total_anon_mb_limit", 1800)
    cfg.setdefault("ram_pressure_bot_mb", 1100)
    cfg.setdefault("mem_avail_floor_mb", 700)
    cfg.setdefault("cpu_pct_limit", 95)
    cfg.setdefault("cpu_streak_required", 4)
    cfg.setdefault("min_uptime_sec", 600)
    cfg.setdefault("cooldown_sec", 1800)
    cfg.setdefault("global_gap_sec", 300)
    cfg.setdefault("max_restarts_per_hour", 2)
    cfg["protected_ids"] = sorted(set(list(cfg["protected_ids"]) + list(HARD_LOCKED_IDS)))
    cfg["allowed_ids"] = [int(x) for x in cfg["allowed_ids"] if int(x) not in HARD_LOCKED_IDS and int(x) in BOTS]
    return cfg

def resolve_target(target: str) -> tuple:
    t = str(target or "").strip()
    if not t:
        return "", "", "", ""
    m = re.search(r"https?://(?:www\.|m\.)?(?:facebook\.com/messages/(?:e2ee/)?t/|messenger\.com/(?:e2ee/)?t/)[0-9A-Za-z._%-]+", t)
    if m:
        u = m.group(0).rstrip("/") + "/"
        return u, "", _extract_tid(u), ""
    if "groupcall" in t.lower() and t.startswith("http"):
        return "", t, _extract_tid(t), ""
    if t.isdigit() and len(t) >= 8:
        return f"https://www.facebook.com/messages/t/{t}/", "", t, ""
    aliases = load_json(ALIAS_FILE, {})
    nt = _norm(t)
    for k, v in aliases.items():
        if _norm(k) == nt:
            vs = str(v).strip()
            if vs.isdigit():
                return f"https://www.facebook.com/messages/t/{vs}/", "", vs, ""
            return resolve_target(vs)
    return "", "", "", t

def _mem_avail_mb() -> float:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024.0
    except Exception:
        pass
    return 9999.0

def _read_proc_stat(pid: int):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(fields[11]) + int(fields[12]), int(fields[19])
    except Exception:
        return None, None

def _sys_uptime() -> float:
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except Exception:
        return 0.0

def _smaps_mb(pid: int):
    d = {}
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                d[k.strip()] = int(v.split()[0]) / 1024.0
    except Exception:
        return 0.0, 0.0, 0.0
    return d.get("Rss", 0.0), d.get("Pss_Anon", 0.0), d.get("SwapPss", 0.0)

def _ps_lines():
    try:
        return subprocess.check_output(["ps", "-eo", "pid,rss,args"], text=True, stderr=subprocess.DEVNULL).splitlines()[1:]
    except Exception:
        return []

def find_login_pid(bid: int):
    if bid not in BOTS:
        return None
    name = os.path.basename(BOTS[bid]["script"])
    for ln in _ps_lines():
        if re.search(rf'\b{re.escape(name)}\s+login\b', ln):
            try:
                return int(ln.split(None, 1)[0])
            except Exception:
                pass
    return None

def find_renderer_pid(profile: str):
    best = None
    for line in _ps_lines():
        if f"/{profile}" not in line or "--type=renderer" not in line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        pid, rss_kb = int(parts[0]), int(parts[1])
        if best is None or rss_kb > best[1]:
            best = (pid, rss_kb)
    return best[0] if best else None

def _read_env(pid: int) -> dict:
    env = {}
    try:
        for kv in Path(f"/proc/{pid}/environ").read_bytes().split(b"\x00"):
            if b"=" in kv:
                k, v = kv.split(b"=", 1)
                env[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
    except Exception:
        pass
    return env

def cold_start_bot(bid: int) -> dict:
    if bid in HARD_LOCKED_IDS or bid not in BOTS:
        return {"ok": False, "error": f"ID {bid} locked/invalid"}
    info = BOTS[bid]
    disp = info["display"]
    xsock = Path(f"/tmp/.X11-unix/X{disp.lstrip(':')}")
    if not xsock.exists():
        return {"ok": False, "error": f"X display {disp} socket missing"}

    # Kill any orphan chrome holding this bot's profile ONLY
    prof = info["profile"]
    orphans = []
    for ln in _ps_lines():
        if f"/{prof}" in ln and ("chrome" in ln.lower() or "chromium" in ln.lower()):
            try: orphans.append(int(ln.split(None, 1)[0]))
            except Exception: pass
    if orphans:
        for op in orphans:
            try: os.kill(op, signal.SIGTERM)
            except Exception: pass
        time.sleep(2.5)
        for op in orphans:
            try: os.kill(op, signal.SIGKILL)
            except Exception: pass
        time.sleep(0.8)

    # Clean stale Singleton locks only when zero processes hold this profile
    still = [l for l in _ps_lines() if f"/{prof}" in l and ("chrome" in l.lower() or "chromium" in l.lower())]
    if not still:
        for lk in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            try: (BASE / prof / lk).unlink(missing_ok=True)
            except Exception: pass

    # Inherit safe runtime env from a live sibling bot
    ref_env = {}
    for sid in (5, 3, 2, 4):
        if sid == bid:
            continue
        spid = find_login_pid(sid)
        if spid:
            ref_env = _read_env(spid)
            if ref_env:
                break
    if not ref_env:
        for ln in _ps_lines():
            if re.search(r'messenger_call_audio\.py\s+login\b', ln):
                try:
                    ref_env = _read_env(int(ln.split(None, 1)[0]))
                    break
                except Exception:
                    pass

    env = dict(os.environ)
    for k in ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "XAUTHORITY", "XDG_RUNTIME_DIR", "PULSE_SERVER", "DBUS_SESSION_BUS_ADDRESS"):
        if k in ref_env:
            env[k] = ref_env[k]
    env["DISPLAY"] = disp
    env["MALLOC_ARENA_MAX"] = "2"

    for fp in (info["cmd_file"], info["res_file"], info["hb_file"]):
        try: Path(fp).unlink(missing_ok=True)
        except Exception: pass

    log_f = open(info["log_file"], "w", encoding="utf-8")
    proc = subprocess.Popen(
        ["python3", "-u", info["script"], "login"],
        cwd=str(BASE),
        env=env,
        stdout=log_f,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    time.sleep(3.5)
    if proc.poll() is not None:
        tail = ""
        try: tail = Path(info["log_file"]).read_text(errors="replace")[-220:]
        except Exception: pass
        return {"ok": False, "error": f"cold_start exited rc={proc.returncode}: {tail}"}
    log(f"COLD START ID {bid} | PID={proc.pid} | DISP={disp}")
    return {"ok": True, "pid": proc.pid, "display": disp}

def hb_age_sec(bid: int):
    p = Path(BOTS[bid]["hb_file"])
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return round(max(0.0, time.time() - float(d.get("ts", 0))), 1)
    except Exception:
        return None

def measure_bot(bid: int, sample_sec: float = 1.5) -> dict:
    pid = find_renderer_pid(BOTS[bid]["profile"])
    if not pid:
        return {"id": bid, "running": False, "pid": None, "rss_mb": 0.0, "total_anon_mb": 0.0, "cpu_pct": 0.0, "uptime_sec": 0, "hb_age": hb_age_sec(bid)}
    t1, st = _read_proc_stat(pid)
    time.sleep(sample_sec)
    t2, _ = _read_proc_stat(pid)
    clk = os.sysconf("SC_CLK_TCK")
    cpu_pct = max(0.0, ((t2 - t1) / clk) / sample_sec * 100.0) if (t1 is not None and t2 is not None and sample_sec > 0) else 0.0
    up = int(max(0.0, _sys_uptime() - (st / clk))) if st is not None else 0
    rss, pa, sw = _smaps_mb(pid)
    return {"id": bid, "running": True, "pid": pid, "rss_mb": round(rss, 1), "total_anon_mb": round(pa + sw, 1), "cpu_pct": round(cpu_pct, 1), "uptime_sec": up, "hb_age": hb_age_sec(bid)}

def send_browser_cmd(bid: int, action: str, extra: dict = None, timeout: float = 15.0) -> dict:
    if bid in HARD_LOCKED_IDS or bid not in BOTS:
        return {"ok": False, "error": f"ID {bid} locked/invalid"}
    info = BOTS[bid]
    cmd_p, res_p = Path(info["cmd_file"]), Path(info["res_file"])
    req_id = f"ah_{bid}_{int(time.time()*1000)}_{os.getpid()}"
    atomic_json(cmd_p, {"id": req_id, "target_id": bid, "action": action, "ts": time.time(), **(extra or {})})
    dl = time.time() + timeout
    while time.time() < dl:
        time.sleep(0.4)
        if res_p.exists():
            try:
                r = json.loads(res_p.read_text(encoding="utf-8", errors="replace"))
                if r.get("id") == req_id:
                    return r
            except Exception:
                pass
    return {"ok": False, "error": f"timeout waiting for {action}"}

def get_saved_urls(bid: int) -> dict:
    return load_json(Path(BOTS[bid]["url_file"]), {})

def set_manual_left(bid: int, flag: bool, thread_url: str = "", call_url: str = ""):
    p = Path(BOTS[bid]["url_file"])
    cur = load_json(p, {"id": bid})
    cur["manual_left"] = bool(flag)
    if thread_url:
        cur["thread_url"] = thread_url
    if call_url:
        cur["call_url"] = call_url
    cur["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    atomic_json(p, cur)

def save_url(bid: int, url: str) -> dict:
    t_url, c_url, _, _ = resolve_target(url)
    if not t_url and not c_url:
        return {"ok": False, "error": "Invalid URL or TID. Use facebook.com/messages/t/... or numeric TID"}
    cur = get_saved_urls(bid)
    if t_url:
        cur["thread_url"] = t_url
        cur["thread_updated"] = time.time()
    if c_url:
        cur["call_url"] = c_url
        cur["call_updated"] = time.time()
    cur["id"] = bid
    cur["manual_left"] = False
    cur["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    atomic_json(Path(BOTS[bid]["url_file"]), cur)
    return {"ok": True, "saved": cur}

def save_pin(bid: int, target: str, label: str = "") -> dict:
    t_url, c_url, tid, _ = resolve_target(target)
    if not t_url:
        return {"ok": False, "error": "Invalid TID or group URL"}
    p = Path(BOTS[bid]["url_file"])
    cur = load_json(p, {"id": bid})
    cur["id"] = bid
    cur["pinned"] = True
    cur["pinned_thread_url"] = t_url
    cur["pinned_tid"] = tid or _extract_tid(t_url)
    cur["pinned_label"] = (label or "").strip() or cur["pinned_tid"] or t_url
    cur["manual_left"] = False
    cur["pinned_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    cur["updated_at"] = cur["pinned_at"]
    atomic_json(p, cur)
    log(f"PIN SET ID {bid} | tid={cur['pinned_tid']} | label={cur['pinned_label']!r}")
    return {"ok": True, "id": bid, "saved": cur}

def clear_pin(bid: int) -> dict:
    p = Path(BOTS[bid]["url_file"])
    cur = load_json(p, {"id": bid})
    cur["pinned"] = False
    for k in ("pinned_thread_url", "pinned_tid", "pinned_label", "pinned_at"):
        cur.pop(k, None)
    cur["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    atomic_json(p, cur)
    log(f"PIN CLEARED ID {bid}")
    return {"ok": True, "id": bid, "saved": cur}

def daemon_is_playing(bid: int) -> bool:
    try:
        out = subprocess.check_output(["python3", BOTS[bid]["script"], "status"], text=True, timeout=8)
        return bool(json.loads(out).get("playing", False))
    except Exception:
        return False

def find_one(bid: int, target: str) -> dict:
    if bid in HARD_LOCKED_IDS or bid not in BOTS:
        return {"ok": False, "error": f"ID {bid} locked/invalid"}
    if not str(target or "").strip():
        return {"ok": False, "error": "empty_query"}
    return send_browser_cmd(bid, "find_thread", {"query": str(target).strip()}, timeout=45.0)

def join_one(bid: int, target: str, switch: bool = True) -> dict:
    if bid in HARD_LOCKED_IDS or bid not in BOTS:
        return {"ok": False, "error": f"ID {bid} locked/invalid"}
    t_url, c_url, tid, search_name = resolve_target(target)
    if not t_url and not c_url and not search_name:
        return {"ok": False, "error": "Target GC name or TID missing"}
    log(f"JOIN START ID {bid} | target={target!r} | tid={tid or '-'} | search={search_name or '-'}")

    # 1. Verify actual login PID first (never wrongly blame "!ds" when browser is just busy)
    if find_login_pid(bid) is None:
        return {"ok": False, "joined": False, "stage": "bot_not_running", "error": f"ID {bid} offline (run !ds {bid})"}

    pre = send_browser_cmd(bid, "get_tabs", {"fast": True}, timeout=8.0)
    if not pre.get("ok"):
        time.sleep(1.5)
        pre = send_browser_cmd(bid, "get_tabs", {"fast": True}, timeout=10.0)
    if not pre.get("ok"):
        return {"ok": False, "joined": False, "stage": "browser_busy", "error": f"ID {bid} busy, retry in 3s"}
    if int(pre.get("ipc_ver") or 0) < 6:
        return {"ok": False, "joined": False, "stage": "stale_bot_code_run_ds", "error": f"ID {bid} old code (run !ds {bid})"}

    # 2. Call join_call (IPC v6 searches target name FIRST before touching any active call!)
    jres = send_browser_cmd(
        bid,
        "join_call",
        {
            "thread_url": t_url,
            "call_url": c_url,
            "target_tid": tid,
            "search_name": search_name,
            "allow_start_call": True,
            "switch_call": bool(switch),
        },
        timeout=135.0,
    )
    if not jres.get("joined"):
        log(f"JOIN FAIL ID {bid} -> {jres}")
        return {"ok": False, "joined": False, "stage": jres.get("stage", "fail"), "btn1": jres.get("btn1", ""), "detail": jres}
    time.sleep(3.0)
    ver = send_browser_cmd(bid, "get_tabs", {"fast": False}, timeout=12.0)
    stayed = bool(ver.get("ok") and ver.get("in_call"))
    act_tid = _extract_tid(ver.get("active_call_url", ""))
    if stayed and tid and act_tid and tid != act_tid:
        log(f"JOIN MISMATCH ID {bid} | want={tid} got={act_tid}")
        return {"ok": False, "joined": False, "stage": "wrong_group_joined", "want_tid": tid, "got_tid": act_tid}
    if stayed and search_name and not jres.get("searched"):
        log(f"JOIN IGNORED_SEARCH ID {bid} | search={search_name!r}")
        return {"ok": False, "joined": False, "stage": "stale_bot_code_run_ds", "error": f"ID {bid} old code (run !ds {bid})"}
    if stayed:
        # Updates thread_url/call_url ONLY — pinned_thread_url from !ds save stays untouched!
        set_manual_left(bid, False, thread_url=jres.get("thread_url", t_url), call_url=ver.get("active_call_url", ""))
    log(f"JOIN DONE ID {bid} | stayed={stayed} | btn1={jres.get('btn1')!r} | ver={ver.get('reason')}")
    return {
        "ok": stayed,
        "joined": stayed,
        "id": bid,
        "btn1": jres.get("btn1", ""),
        "btn2": jres.get("btn2", ""),
        "matched": jres.get("matched", ""),
        "thread_url": jres.get("thread_url", t_url),
        "active_call_url": ver.get("active_call_url", jres.get("active_call_url", "")),
        "reason": ver.get("reason", ""),
    }

def leave_one(bid: int, match_gc: str = "") -> dict:
    if bid in HARD_LOCKED_IDS or bid not in BOTS:
        return {"ok": False, "error": f"ID {bid} locked/invalid"}
    gt = send_browser_cmd(bid, "get_tabs", {"fast": False}, timeout=10.0)
    if match_gc:
        t_url, c_url, want_tid, search_name = resolve_target(match_gc)
        active_u = str(gt.get("active_call_url", ""))
        cur_tid = _extract_tid(active_u)
        saved_u = str(get_saved_urls(bid).get("thread_url", ""))
        saved_tid = _extract_tid(saved_u)
        matched = False
        if want_tid and (want_tid == cur_tid or (not cur_tid and want_tid == saved_tid)):
            matched = True
        elif search_name and _norm(search_name) in _norm(json.dumps(gt.get("tabs", []), ensure_ascii=False)):
            matched = True
        if gt.get("in_call") and not matched:
            return {"ok": False, "error": "active_call_mismatch", "active_call_url": active_u, "requested": match_gc}

    if gt.get("ok") and not gt.get("in_call"):
        set_manual_left(bid, True)
        log(f"LEAVE ID {bid} | already_out=True")
        return {"ok": True, "left": True, "already_out": True, "id": bid}

    log(f"LEAVE START ID {bid} | match={match_gc or '-'}")
    res = send_browser_cmd(bid, "leave_call", {}, timeout=18.0)
    if not res.get("ok") or not res.get("left"):
        try:
            subprocess.run(["python3", BOTS[bid]["script"], "hangup", "force"], timeout=22, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        time.sleep(2.5)
        gt2 = send_browser_cmd(bid, "get_tabs", {"fast": False}, timeout=10.0)
        left_ok = bool(gt2.get("ok") and not gt2.get("in_call"))
        res = {"ok": left_ok, "left": left_ok, "already_out": False, "fallback": "hangup_force"}
    if res.get("left"):
        set_manual_left(bid, True)
    log(f"LEAVE DONE ID {bid} | left={res.get('left')}")
    return {"ok": bool(res.get("left")), "left": bool(res.get("left")), "already_out": False, "id": bid, "detail": res}

def heal_one(bid: int, reason: str, force: bool = False) -> dict:
    if bid in HARD_LOCKED_IDS:
        return {"ok": False, "error": "ID 1 is permanently locked"}
    if bid not in BOTS:
        return {"ok": False, "error": f"ID {bid} not configured"}

    info = BOTS[bid]
    urls = get_saved_urls(bid)
    skip_rejoin = (not force) and bool(urls.get("manual_left", False))
    was_alive = find_login_pid(bid) is not None
    if was_alive:
        live_tabs = send_browser_cmd(bid, "get_tabs", {"fast": True}, timeout=6.0)
        if live_tabs.get("ok") and live_tabs.get("saved"):
            urls.update(live_tabs["saved"])

    pin_mode = bool(urls.get("pinned") and urls.get("pinned_thread_url"))
    if pin_mode:
        t_url = str(urls.get("pinned_thread_url") or "").strip()
        c_url = ""
    else:
        t_url = (urls.get("thread_url") or "").strip()
        c_url = (urls.get("call_url") or "").strip()
    pin_tid = _extract_tid(t_url) or str(urls.get("pinned_tid") or "").strip()
    if not skip_rejoin and not t_url and not c_url:
        msg = f"ABORT ID {bid}: no saved group URL! Run !join {bid} <tid/name> or !autoheal url {bid} <link>"
        log(msg)
        return {"ok": False, "error": msg}

    if force:
        set_manual_left(bid, False)

    was_playing = daemon_is_playing(bid) if was_alive else False
    log(f"HEAL START ID {bid} | reason={reason} | force={force} | was_alive={was_alive} | skip_rejoin={skip_rejoin} | thread={t_url or 'none'}")

    if was_alive:
        try:
            subprocess.run(["python3", info["script"], "hangup"], timeout=18, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        time.sleep(1.5)
        for fp in (info["cmd_file"], info["res_file"], info["hb_file"]):
            try: Path(fp).unlink(missing_ok=True)
            except Exception: pass
        r = subprocess.run(["bash", ROLL_SH, str(bid)], capture_output=True, text=True, timeout=45)
        if r.returncode != 0:
            log(f"HEAL ID {bid}: prince_roll.sh failed rc={r.returncode}, trying cold_start_bot...")
            cs = cold_start_bot(bid)
            if not cs.get("ok"):
                err = f"roll+cold_start failed: {cs.get('error')}"
                log(f"HEAL FAIL ID {bid}: {err}")
                return {"ok": False, "error": err}
    else:
        cs = cold_start_bot(bid)
        if not cs.get("ok"):
            err = f"cold_start failed: {cs.get('error')}"
            log(f"HEAL FAIL ID {bid}: {err}")
            return {"ok": False, "error": err}

    ready = False
    for _ in range(20):
        time.sleep(2.5)
        if send_browser_cmd(bid, "get_tabs", {"fast": True}, timeout=6.0).get("ok"):
            ready = True
            break
    if not ready:
        log(f"HEAL FAIL ID {bid}: fresh browser IPC timeout")
        return {"ok": False, "restarted": True, "error": "Fresh browser IPC timeout"}

    if skip_rejoin:
        log(f"HEAL DONE ID {bid} | restarted=True | skipped_rejoin=manual_left")
        return {"ok": True, "restarted": True, "joined": False, "skipped_rejoin": "manual_left"}

    jres = {}
    for attempt in range(1, 3):
        jres = send_browser_cmd(bid, "join_call", {"thread_url": t_url, "call_url": c_url, "target_tid": pin_tid, "allow_start_call": False, "switch_call": pin_mode}, timeout=110.0)
        if jres.get("joined"):
            break
        log(f"HEAL ID {bid} attempt {attempt} failed: {jres}")
        time.sleep(4.0)
    if not jres.get("joined"):
        log(f"HEAL FAIL ID {bid}: rejoin failed -> {jres}")
        return {"ok": False, "restarted": True, "joined": False, "stage": jres.get("stage", "rejoin_failed"), "pinned": pin_mode, "pinned_label": str(urls.get("pinned_label") or "") if pin_mode else "", "detail": jres}

    time.sleep(20.0)
    ver = send_browser_cmd(bid, "get_tabs", {"fast": False}, timeout=15.0)
    stayed = bool(ver.get("ok") and ver.get("in_call"))
    act_tid = _extract_tid(ver.get("active_call_url", ""))
    if pin_mode and stayed and pin_tid and act_tid and act_tid != pin_tid:
        log(f"HEAL PIN MISMATCH ID {bid} | want={pin_tid} got={act_tid}")
        return {"ok": False, "restarted": True, "joined": False, "stage": "wrong_pinned_group", "pinned": True, "pinned_label": str(urls.get("pinned_label") or ""), "want_tid": pin_tid, "got_tid": act_tid}
    if was_playing and stayed:
        try:
            subprocess.run(["python3", info["script"], "play"], timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    st = load_json(STATE_FILE, {})
    now = time.time()
    hist = st.get("restart_history", {})
    hist[str(bid)] = [t for t in hist.get(str(bid), []) if now - t < 3600] + [now]
    st["restart_history"] = hist
    st["last_global_restart_ts"] = now
    st["last_event"] = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "id": bid,
        "reason": reason,
        "joined": True,
        "stayed_20s": stayed,
        "btn1": jres.get("btn1", ""),
        "btn2": jres.get("btn2", ""),
        "verify_reason": ver.get("reason", ""),
    }
    st.setdefault("cpu_streaks", {})[str(bid)] = 0
    atomic_json(STATE_FILE, st)
    log(f"HEAL DONE ID {bid} | joined=True | stayed_20s={stayed} | btn1={jres.get('btn1')!r} | btn2={jres.get('btn2')!r} | ver={ver.get('reason')}")
    return {
        "ok": stayed,
        "restarted": True,
        "joined": True,
        "stayed_20s": stayed,
        "btn1": jres.get("btn1", ""),
        "btn2": jres.get("btn2", ""),
        "verify_reason": ver.get("reason", ""),
        "active_call_url": ver.get("active_call_url", jres.get("active_call_url", "")),
        "thread_url": t_url,
        "pinned": pin_mode,
        "pinned_label": str(urls.get("pinned_label") or "") if pin_mode else "",
    }

def build_status() -> dict:
    cfg = load_cfg()
    st = load_json(STATE_FILE, {})
    bots_st = {}
    for bid in sorted(BOTS.keys()):
        m = measure_bot(bid, sample_sec=0.8)
        u = get_saved_urls(bid)
        m["has_thread_url"] = bool(u.get("thread_url"))
        m["manual_left"] = bool(u.get("manual_left", False))
        m["cpu_streak"] = int(st.get("cpu_streaks", {}).get(str(bid), 0))
        if m["running"]:
            gt = send_browser_cmd(bid, "get_tabs", {"fast": False}, timeout=4.0)
            m["ipc_ok"] = bool(gt.get("ok"))
            m["ipc_ver"] = gt.get("ipc_ver", 0)
            m["in_call"] = bool(gt.get("in_call")) if gt.get("ok") else None
        else:
            m["ipc_ok"] = False
            m["ipc_ver"] = 0
            m["in_call"] = False
        bots_st[str(bid)] = m
    return {"ok": True, "mem_avail_mb": round(_mem_avail_mb(), 0), "config": cfg, "bots": bots_st, "last_event": st.get("last_event"), "configured_ids": sorted(BOTS.keys())}

def run_tick():
    cfg = load_cfg()
    if not cfg.get("enabled"):
        return {"ok": True, "skipped": "disabled"}
    st = load_json(STATE_FILE, {})
    now = time.time()
    if now - float(st.get("last_global_restart_ts", 0)) < cfg["global_gap_sec"]:
        return {"ok": True, "skipped": "global_gap"}
    streaks = st.get("cpu_streaks", {})
    hist = st.get("restart_history", {})
    mem_avail = _mem_avail_mb()
    candidates = []

    for bid in cfg["allowed_ids"]:
        if bid in HARD_LOCKED_IDS or bid in cfg["protected_ids"] or bid not in BOTS:
            continue
        m = measure_bot(bid, sample_sec=2.0)
        if not m["running"]:
            continue
        streaks[str(bid)] = int(streaks.get(str(bid), 0)) + 1 if m["cpu_pct"] >= cfg["cpu_pct_limit"] else 0
        if m["uptime_sec"] < cfg["min_uptime_sec"]:
            continue
        recent = [t for t in hist.get(str(bid), []) if now - t < 3600]
        hist[str(bid)] = recent
        if len(recent) >= cfg["max_restarts_per_hour"]:
            continue
        if recent and (now - max(recent) < cfg["cooldown_sec"]):
            continue
        reason = None
        if m["rss_mb"] >= cfg["ram_mb_limit"]:
            reason = f"rss={m['rss_mb']}M>={cfg['ram_mb_limit']}M(avail={mem_avail:.0f}M)"
        elif m["total_anon_mb"] >= cfg["total_anon_mb_limit"]:
            reason = f"total_anon={m['total_anon_mb']}M>={cfg['total_anon_mb_limit']}M(avail={mem_avail:.0f}M)"
        elif streaks[str(bid)] >= cfg["cpu_streak_required"]:
            reason = f"cpu={m['cpu_pct']}%>={cfg['cpu_pct_limit']}%x{streaks[str(bid)]}"
        elif mem_avail < cfg["mem_avail_floor_mb"] and m["rss_mb"] >= cfg["ram_pressure_bot_mb"]:
            reason = f"low_sys_ram={mem_avail:.0f}M,bot_rss={m['rss_mb']}M"
        if reason:
            candidates.append((m["rss_mb"], bid, reason))

    st["cpu_streaks"], st["restart_history"] = streaks, hist
    atomic_json(STATE_FILE, st)
    if candidates:
        candidates.sort(reverse=True)
        for _, bid, reason in candidates:
            bp = bot_lock_path(bid)
            bp.touch(exist_ok=True)
            with open(bp, "a+") as blf:
                if not acquire_lock(blf, wait_sec=0.0):
                    log(f"TICK SKIP ID {bid}: busy with join/leave")
                    continue
                return heal_one(bid, reason, force=False)
        return {"ok": True, "skipped": "candidates_busy"}
    return {"ok": True, "skipped": "all_healthy", "mem_avail_mb": round(mem_avail, 0)}

def acquire_lock(lf, wait_sec: float = 0.0) -> bool:
    dl = time.time() + wait_sec
    while True:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.time() >= dl:
                return False
            time.sleep(0.5)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--force-id", type=int)
    ap.add_argument("--start-id", type=int)
    ap.add_argument("--join-id", type=int)
    ap.add_argument("--leave-id", type=int)
    ap.add_argument("--find-id", type=int)
    ap.add_argument("--target", default="")
    ap.add_argument("--match", default="")
    ap.add_argument("--no-switch", action="store_true")
    ap.add_argument("--url-show", type=int)
    ap.add_argument("--url-set", nargs=2, metavar=("ID", "URL"))
    ap.add_argument("--pin-set", nargs=2, metavar=("ID", "TARGET"))
    ap.add_argument("--label", default="")
    ap.add_argument("--pin-clear", type=int)
    ap.add_argument("--pin-show", action="store_true")
    args = ap.parse_args()

    if args.status:
        print(json.dumps(build_status())); return
    if args.url_show is not None:
        if args.url_show in HARD_LOCKED_IDS or args.url_show not in BOTS:
            print(json.dumps({"ok": False, "error": f"ID {args.url_show} locked/invalid"})); return
        print(json.dumps({"ok": True, "id": args.url_show, "saved": get_saved_urls(args.url_show)})); return
    if args.pin_show:
        out = {}
        for bid in sorted(BOTS.keys()):
            u = get_saved_urls(bid)
            is_pin = bool(u.get("pinned") and u.get("pinned_thread_url"))
            out[str(bid)] = {
                "pinned": is_pin,
                "label": u.get("pinned_label", "") if is_pin else "",
                "tid": (u.get("pinned_tid") or _extract_tid(u.get("pinned_thread_url", ""))) if is_pin else _extract_tid(u.get("thread_url", "")),
                "url": u.get("pinned_thread_url", "") if is_pin else u.get("thread_url", ""),
            }
        print(json.dumps({"ok": True, "pins": out})); return
    if args.pin_clear is not None:
        if args.pin_clear in HARD_LOCKED_IDS or args.pin_clear not in BOTS:
            print(json.dumps({"ok": False, "error": f"ID {args.pin_clear} locked/invalid"})); return
        print(json.dumps(clear_pin(args.pin_clear))); return
    if args.pin_set:
        bid = int(args.pin_set[0])
        if bid in HARD_LOCKED_IDS or bid not in BOTS:
            print(json.dumps({"ok": False, "error": f"ID {bid} locked/invalid"})); return
        print(json.dumps(save_pin(bid, args.pin_set[1], label=args.label))); return
    if args.url_set:
        bid = int(args.url_set[0])
        if bid in HARD_LOCKED_IDS or bid not in BOTS:
            print(json.dumps({"ok": False, "error": f"ID {bid} locked/invalid"})); return
        print(json.dumps(save_url(bid, args.url_set[1]))); return

    # Per-bot lock ONLY for find / join / leave (NEVER blocked while !ds restarts other IDs!)
    bot_only_id = args.find_id if args.find_id is not None else (args.join_id if args.join_id is not None else args.leave_id)
    if bot_only_id is not None:
        if bot_only_id in HARD_LOCKED_IDS or bot_only_id not in BOTS:
            print(json.dumps({"ok": False, "error": f"ID {bot_only_id} locked/invalid"})); return
        bp = bot_lock_path(bot_only_id)
        bp.touch(exist_ok=True)
        with open(bp, "a+") as blf:
            if not acquire_lock(blf, wait_sec=20.0):
                print(json.dumps({"ok": False, "stage": "browser_busy", "error": f"ID {bot_only_id} busy"})); return
            if args.find_id is not None:
                print(json.dumps(find_one(args.find_id, args.target))); return
            if args.join_id is not None:
                print(json.dumps(join_one(args.join_id, args.target, switch=not args.no_switch))); return
            if args.leave_id is not None:
                print(json.dumps(leave_one(args.leave_id, match_gc=args.match))); return

    # Global lock for restart / cold-start / auto-heal tick (protects 2-core CPU)
    LOCK_FILE.touch(exist_ok=True)
    with open(LOCK_FILE, "a+") as lf:
        wait = 15.0 if (args.force_id is not None or args.start_id is not None) else 0.0
        if not acquire_lock(lf, wait_sec=wait):
            print(json.dumps({"ok": False, "error": "Another restart operation is running"})); return
        if args.start_id is not None or args.force_id is not None:
            bid = args.start_id if args.start_id is not None else args.force_id
            if bid in HARD_LOCKED_IDS or bid not in BOTS:
                print(json.dumps({"ok": False, "error": f"ID {bid} locked/invalid"})); return
            bp = bot_lock_path(bid)
            bp.touch(exist_ok=True)
            with open(bp, "a+") as blf:
                if not acquire_lock(blf, wait_sec=15.0):
                    print(json.dumps({"ok": False, "error": f"ID {bid} busy"})); return
                if args.start_id is not None:
                    print(json.dumps(cold_start_bot(args.start_id))); return
                print(json.dumps(heal_one(args.force_id, "manual_test", force=True))); return
        if args.run:
            print(json.dumps(run_tick())); return
    ap.print_help()

if __name__ == "__main__":
    main()
