"""
Siyam Virus — Messenger Web Virtual-Mic Audio & Call Controller (ID 2 / Echo Twin)
-------------------------------------------------------------------------
Features:
  - Live zero-lag master volume (0-400%) with monotonic clean -> overdrive curve
  - Live zero-lag multi-device call echo (eco 1-20) simulating separate IDs/mics
  - Live seamless track swap (main + optional bg layer) without dropping the call
  - Disables Chromium WebRTC AGC/NS/AEC so loudness & echo are never crushed
  - Remote hangup control (`call-0`) supporting popup tabs, embedded UI & iframes

CLI Usage:
  python3 messenger_call_audio.py login
  python3 messenger_call_audio.py daemon
  python3 messenger_call_audio.py play [audio_file] [vol_0_to_400]
  python3 messenger_call_audio.py stop
  python3 messenger_call_audio.py vol <0-400>
  python3 messenger_call_audio.py bgvol <0-400>
  python3 messenger_call_audio.py eco <1-20>
  python3 messenger_call_audio.py reload
  python3 messenger_call_audio.py status
  python3 messenger_call_audio.py hangup [force]
  python3 messenger_call_audio.py daemon-stop
"""

import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import wave

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(BASE_DIR, "messenger_browser_profile_3")
MAIN_RAW_SHARED = os.path.join(BASE_DIR, "call_main_raw.wav")
MAIN_RAW_OWN = os.path.join(BASE_DIR, "call_main_raw_2.wav")
MAIN_RAW = MAIN_RAW_OWN if os.path.exists(MAIN_RAW_OWN) else MAIN_RAW_SHARED
BG_RAW_SHARED = os.path.join(BASE_DIR, "call_bg_raw.wav")
BG_RAW_OWN = os.path.join(BASE_DIR, "call_bg_raw_2.wav")
BG_RAW = BG_RAW_OWN if os.path.exists(BG_RAW_OWN) else BG_RAW_SHARED
STATE_FILE = os.path.join(BASE_DIR, "call_audio_state_4.json")

AUDIO_SOCK = "/tmp/siyam_audio_4.sock"
DAEMON_LOG = "/tmp/siyam_audio_daemon_4.log"
DAEMON_PID_FILE = os.path.join(BASE_DIR, ".msg_audio_daemon_id2.pid")
BROWSER_CMD_FILE = "/tmp/prince_browser_cmd_1.json"
BROWSER_RES_FILE = "/tmp/prince_browser_res_1.json"

SINK_NAME = "SiyamSink3"
SOURCE_NAME = "SiyamVirtualMic3"
START_URL = "https://www.facebook.com/messages/"

SR = 48000
CHANNELS = 2
BLOCK = 960  # 20ms WebRTC frame size
RING_LEN = SR * 3  # 3.0s ring buffer (~1.15 MB float32)
MAX_VOL = 400
MAX_ECO = 20

# Only update these selectors if Facebook changes call button labels in the future.
LEAVE_CALL_SELECTORS = [
    '[aria-label="Leave call"]',
    '[aria-label="End call"]',
    '[aria-label="Hang up"]',
    '[aria-label="Leave"]',
    '[aria-label="End"]',
    '[role="button"][aria-label*="Leave" i]',
    '[role="button"][aria-label*="End call" i]',
    '[role="button"][aria-label*="Hang up" i]',
    '[title*="Leave call" i]',
    '[title*="End call" i]',
    '[aria-label*="কল কাট" i]',
    '[aria-label*="Leave call" i]',
    '[aria-label*="End call" i]',
    '[aria-label*="Hang up" i]',
    '[aria-label*="Disconnect" i]',
    '[aria-label*="কল কেটে" i]',
    '[aria-label*="কল শেষ" i]',
    '[aria-label*="কল থেকে বের" i]',
    '[data-testid*="end_call" i]',
    '[data-testid*="leave_call" i]',
]

# 20 realistic virtual device profiles:
# (base_delay_ms, jitter_ms, jitter_hz, phase_rad, gain, pan, mic_tone)
ECO_DEVICES = [
    (0.0,    0.0,  0.00, 0.0, 1.00,  0.00, "clean"),
    (74.0,   8.0,  0.21, 0.7, 0.94, -0.38, "mid"),
    (149.0,  11.0, 0.17, 1.9, 0.90,  0.42, "bright"),
    (237.0,  13.0, 0.29, 3.1, 0.87, -0.58, "warm"),
    (329.0,  10.0, 0.14, 0.4, 0.91,  0.25, "bright"),
    (438.0,  15.0, 0.24, 2.5, 0.85,  0.61, "mid"),
    (552.0,  12.0, 0.19, 4.2, 0.84, -0.27, "warm"),
    (679.0,  16.0, 0.27, 1.3, 0.82, -0.68, "bright"),
    (791.0,  14.0, 0.15, 5.1, 0.86,  0.50, "mid"),
    (926.0,  18.0, 0.23, 2.9, 0.80, -0.14, "warm"),
    (1063.0, 15.0, 0.18, 0.9, 0.81,  0.72, "bright"),
    (1198.0, 19.0, 0.26, 3.7, 0.78, -0.45, "mid"),
    (1347.0, 16.0, 0.13, 5.6, 0.79,  0.33, "warm"),
    (1492.0, 20.0, 0.22, 1.6, 0.77, -0.74, "bright"),
    (1649.0, 17.0, 0.16, 4.0, 0.76,  0.18, "mid"),
    (1794.0, 21.0, 0.25, 0.2, 0.75,  0.64, "warm"),
    (1958.0, 18.0, 0.20, 3.3, 0.74, -0.31, "bright"),
    (2121.0, 22.0, 0.14, 5.2, 0.73,  0.47, "mid"),
    (2287.0, 19.0, 0.28, 2.1, 0.72, -0.62, "warm"),
    (2463.0, 23.0, 0.17, 4.7, 0.72,  0.12, "bright"),
]

# Inject before page scripts so Messenger Web cannot crush loudness or echo via AGC/NS/AEC.
RAW_AUDIO_INIT_JS = r"""
(() => {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
  const orig = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
  const rawAudio = {
    echoCancellation: false,
    noiseSuppression: false,
    autoGainControl: false,
    highpassFilter: false,
    typingNoiseDetection: false,
    googEchoCancellation: false,
    googEchoCancellation2: false,
    googDAEchoCancellation: false,
    googAutoGainControl: false,
    googAutoGainControl2: false,
    googNoiseSuppression: false,
    googNoiseSuppression2: false,
    googHighpassFilter: false,
    googTypingNoiseDetection: false,
    googAudioMirroring: false
  };
  navigator.mediaDevices.getUserMedia = async (constraints) => {
    if (constraints && constraints.audio) {
      const base = typeof constraints.audio === "object" ? { ...constraints.audio } : {};
      delete base.optional;
      delete base.mandatory;
      const next = { ...constraints, audio: { ...base, ...rawAudio } };
      if (base.deviceId) next.audio.deviceId = base.deviceId;
      try {
        return await orig(next);
      } catch (_) {
        try {
          return await orig({
            ...constraints,
            audio: {
              ...(base.deviceId ? { deviceId: base.deviceId } : {}),
              echoCancellation: false,
              noiseSuppression: false,
              autoGainControl: false
            }
          });
        } catch (__) {
          return await orig(constraints);
        }
      }
    }
    return orig(constraints);
  };
  if (typeof MediaStreamTrack !== "undefined" && MediaStreamTrack.prototype.applyConstraints) {
    const origApply = MediaStreamTrack.prototype.applyConstraints;
    MediaStreamTrack.prototype.applyConstraints = function (c) {
      if (this.kind === "audio" && c && typeof c === "object") {
        return origApply.call(this, { ...c, ...rawAudio });
      }
      return origApply.call(this, c);
    };
  }
})();
"""



# === AUTO NO_MEDIA OPTIMIZATION ===
NO_MEDIA_JS = """
(() => {
  const OrigPC = window.RTCPeerConnection;
  if (OrigPC && !OrigPC.__noMediaWrapped) {
    const activePCs = new Set();
    const isInCall = () => {
      for (const pc of activePCs) {
        if (
          pc.connectionState === 'connected' ||
          pc.iceConnectionState === 'connected' ||
          pc.iceConnectionState === 'completed'
        ) return true;
      }
      return false;
    };

    const origSRD = OrigPC.prototype.setRemoteDescription;
    if (origSRD) {
      OrigPC.prototype.setRemoteDescription = function(...args) {
        return origSRD.apply(this, args).then((res) => {
          try {
            if (this.getTransceivers) {
              this.getTransceivers().forEach((tr) => {
                const kind = (tr.receiver && tr.receiver.track && tr.receiver.track.kind) || '';
                if (kind === 'video' && !tr.stopped && tr.direction !== 'inactive') {
                  tr.direction = 'inactive';
                }
              });
            }
          } catch (_) {}
          return res;
        });
      };
    }

    const WrappedPC = function(...args) {
      const pc = new OrigPC(...args);
      activePCs.add(pc);
      pc.addEventListener('track', (e) => {
        try { e.track.enabled = false; } catch (_) {}
      });
      pc.addEventListener('connectionstatechange', () => {
        if (pc.connectionState === 'closed' || pc.connectionState === 'failed') {
          activePCs.delete(pc);
        }
      });
      return pc;
    };
    WrappedPC.prototype = OrigPC.prototype;
    Object.setPrototypeOf(WrappedPC, OrigPC);
    WrappedPC.__noMediaWrapped = true;
    window.RTCPeerConnection = WrappedPC;

    // Throttle rAF to ~2fps only while connected in a call
    const origRAF = window.requestAnimationFrame;
    const origCAF = window.cancelAnimationFrame;
    if (origRAF) {
      let nextFakeId = 10000000;
      const fakeTimers = new Map();
      window.requestAnimationFrame = function(cb) {
        if (isInCall()) {
          const fid = nextFakeId++;
          const tid = window.setTimeout(() => {
            fakeTimers.delete(fid);
            cb(performance.now());
          }, 500);
          fakeTimers.set(fid, tid);
          return fid;
        }
        return origRAF.call(window, cb);
      };
      window.cancelAnimationFrame = function(id) {
        if (fakeTimers.has(id)) {
          const tid = fakeTimers.get(id);
          fakeTimers.delete(id);
          return window.clearTimeout(tid);
        }
        return origCAF ? origCAF.call(window, id) : undefined;
      };
    }
  }

  const killMedia = () => {
    document.querySelectorAll('audio, video').forEach((el) => {
      try {
        el.muted = true;
        el.volume = 0;
        if (!el.paused) el.pause();
        if (el.srcObject) {
          if (el.srcObject.getTracks) {
            el.srcObject.getTracks().forEach((t) => {
              try { t.enabled = false; } catch (_) {}
            });
          }
          el.srcObject = null;
        }
      } catch (_) {}
    });
  };
  setInterval(killMedia, 2500);
  setInterval(() => {
    try { performance.clearResourceTimings(); } catch (_) {}
  }, 30000);

  const applyStyle = () => {
    if (document.getElementById('no-media-opt-style')) return;
    const style = document.createElement('style');
    style.id = 'no-media-opt-style';
    style.textContent = `
      video, canvas { display: none !important; }
      * { animation: none !important; transition: none !important; }
    `;
    (document.head || document.documentElement).appendChild(style);
  };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', applyStyle);
  } else {
    applyStyle();
  }
})();
"""
# === END AUTO NO_MEDIA OPTIMIZATION ===

def _safe_int(val, default: int, lo: int, hi: int) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


def atomic_write_json(path: str, data: dict):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8", "replace").decode("utf-8"))
    os.replace(tmp, path)


def load_state() -> dict:
    default = {
        "mainVol": 200,
        "bgVol": 40,
        "eco": 2,
        "jam": 1,
        "hasBg": os.path.exists(BG_RAW),
        "playing": False,
    }
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                default.update(saved)
    except Exception:
        pass
    default["mainVol"] = _safe_int(default.get("mainVol", 200), 200, 0, MAX_VOL)
    default["bgVol"] = _safe_int(default.get("bgVol", 40), 40, 0, MAX_VOL)
    default["eco"] = _safe_int(default.get("eco", 2), 2, 1, MAX_ECO)
    default["jam"] = _safe_int(default.get("jam", 1), 1, 1, MAX_ECO)
    default["hasBg"] = os.path.exists(BG_RAW)
    default["playing"] = bool(default.get("playing", False))
    return default


def save_state(st: dict):
    try:
        atomic_write_json(STATE_FILE, st)
    except Exception:
        pass


def _run_quiet(cmd: list):
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
    except Exception:
        pass


def lock_pa_volumes():
    """Keep virtual sink/source unmuted at 100% clean unity gain (zero PA clipping)."""
    _run_quiet(["pactl", "set-sink-mute", SINK_NAME, "0"])
    _run_quiet(["pactl", "set-sink-volume", SINK_NAME, "100%"])
    _run_quiet(["pactl", "set-source-mute", SOURCE_NAME, "0"])
    _run_quiet(["pactl", "set-source-volume", SOURCE_NAME, "100%"])
    _run_quiet(["pactl", "set-sink-mute", "SiyamBrowserOut3", "1"])
    sinks_out = subprocess.getoutput("pactl list short sinks 2>/dev/null")
    sink_ids = {p[0] for p in (ln.split() for ln in sinks_out.splitlines()) if len(p) >= 2 and p[1] == SINK_NAME}
    for ln in subprocess.getoutput("pactl list short sink-inputs 2>/dev/null").splitlines():
        ps = ln.split()
        if len(ps) >= 2 and ps[0].isdigit() and ps[1] in sink_ids:
            _run_quiet(["pactl", "set-sink-input-mute", ps[0], "0"])
            _run_quiet(["pactl", "set-sink-input-volume", ps[0], "100%"])
    src_out = subprocess.getoutput("pactl list short sources 2>/dev/null")
    src_ids = {p[0] for p in (ln.split() for ln in src_out.splitlines()) if len(p) >= 2 and p[1] in (SOURCE_NAME, f"{SINK_NAME}.monitor")}
    for ln in subprocess.getoutput("pactl list short source-outputs 2>/dev/null").splitlines():
        ps = ln.split()
        if len(ps) >= 2 and ps[0].isdigit() and ps[1] in src_ids:
            _run_quiet(["pactl", "set-source-output-mute", ps[0], "0"])
            _run_quiet(["pactl", "set-source-output-volume", ps[0], "100%"])


def ensure_virtual_mic():
    """Ensure PulseAudio/PipeWire virtual sink & mic exist (with fallback flags)."""
    subprocess.run(
        "pulseaudio --check >/dev/null 2>&1 || pulseaudio -D --exit-idle-time=-1 >/dev/null 2>&1 || true",
        shell=True,
    )
    sinks = subprocess.getoutput("pactl list short sinks 2>/dev/null")
    if not any(len(p.split()) >= 2 and p.split()[1] == SINK_NAME for p in sinks.splitlines()):
        r = subprocess.run(
            f"pactl load-module module-null-sink sink_name={SINK_NAME} format=s16le rate={SR} channels={CHANNELS} sink_properties=device.description={SINK_NAME}",
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if r.returncode != 0 or SINK_NAME not in subprocess.getoutput("pactl list short sinks 2>/dev/null"):
            subprocess.run(
                f"pactl load-module module-null-sink sink_name={SINK_NAME} sink_properties=device.description={SINK_NAME}",
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    sources = subprocess.getoutput("pactl list short sources 2>/dev/null")
    if not any(len(p.split()) >= 2 and p.split()[1] == SOURCE_NAME for p in sources.splitlines()):
        r = subprocess.run(
            f"pactl load-module module-remap-source master={SINK_NAME}.monitor source_name={SOURCE_NAME} format=s16le rate={SR} channels={CHANNELS} source_properties=device.description={SOURCE_NAME}",
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if r.returncode != 0 or SOURCE_NAME not in subprocess.getoutput("pactl list short sources 2>/dev/null"):
            subprocess.run(
                f"pactl load-module module-remap-source master={SINK_NAME}.monitor source_name={SOURCE_NAME} source_properties=device.description={SOURCE_NAME}",
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    _sinks_now = subprocess.getoutput("pactl list short sinks 2>/dev/null")
    if not any(len(p.split()) >= 2 and p.split()[1] == "SiyamBrowserOut3" for p in _sinks_now.splitlines()):
        _run_quiet(["pactl", "load-module", "module-null-sink", "sink_name=SiyamBrowserOut3", "sink_properties=device.description=SiyamBrowserOut3"])
    # Isolated ID 2: do NOT override global default sink/source
    lock_pa_volumes()


def is_browser_running() -> bool:
    try:
        r = subprocess.run(
            ["pgrep", "-f", "[m]essenger_browser_profile_2"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return r.returncode == 0
    except Exception:
        return False


def send_daemon(req: dict, timeout: float = 3.0) -> dict:
    if not os.path.exists(AUDIO_SOCK):
        return {"ok": False, "error": "Daemon not running"}
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(AUDIO_SOCK)
        s.sendall((json.dumps(req) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        lines = buf.decode("utf-8", errors="ignore").strip().splitlines()
        if not lines:
            return {"ok": False, "error": "Empty daemon response"}
        return json.loads(lines[0])
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        try:
            s.close()
        except Exception:
            pass


def ensure_daemon(timeout: float = 4.0) -> dict:
    if send_daemon({"cmd": "ping"}, timeout=0.6).get("ok"):
        return {"ok": True, "started": False}

    try:
        import numpy  # noqa: F401
    except ImportError:
        return {"ok": False, "error": "python3-numpy missing. Run: bash setup_virtual_mic.sh"}

    ensure_virtual_mic()
    logf = open(DAEMON_LOG, "a", encoding="utf-8")
    subprocess.Popen(
        [sys.executable, "-u", os.path.abspath(__file__), "daemon"],
        cwd=BASE_DIR,
        stdout=logf,
        stderr=logf,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    logf.close()

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.12)
        if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
            return {"ok": True, "started": True}
    return {"ok": False, "error": f"Audio daemon failed to start. Check {DAEMON_LOG}"}


def convert_to_wav(src_path: str, dst_wav: str) -> bool:
    tmp_wav = f"{dst_wav}.tmp.{os.getpid()}.wav"
    cmd = [
        "ffmpeg", "-y", "-i", src_path,
        "-vn", "-ar", str(SR), "-ac", str(CHANNELS),
        "-c:a", "pcm_s16le", tmp_wav,
    ]
    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.returncode == 0 and os.path.exists(tmp_wav) and os.path.getsize(tmp_wav) > 1000:
        os.replace(tmp_wav, dst_wav)
        return True
    try:
        if os.path.exists(tmp_wav):
            os.remove(tmp_wav)
    except Exception:
        pass
    return False


def vol_to_gain(v: float) -> float:
    v = float(v)
    if v <= 0.0:
        return 0.0
    if v <= 100.0:
        return (v / 100.0) * 2.0
    if v <= 200.0:
        return 2.0 + ((v - 100.0) / 100.0) * 4.0
    return 6.0 + ((v - 200.0) / 200.0) * 39.0


def create_engine_class(np):
    class TrackReader:
        def __init__(self, path: str):
            self.path = path
            self.wf = None
            self.open_file()

        def open_file(self) -> bool:
            self.close()
            if not self.path or not os.path.exists(self.path):
                return False
            try:
                wf = wave.open(self.path, "rb")
                if (
                    wf.getnchannels() != CHANNELS
                    or wf.getframerate() != SR
                    or wf.getsampwidth() != 2
                    or wf.getnframes() <= 0
                ):
                    wf.close()
                    return False
                self.wf = wf
                return True
            except Exception:
                self.close()
                return False

        def rewind(self):
            if self.wf:
                try:
                    self.wf.rewind()
                except Exception:
                    self.open_file()

        def read_block(self, n: int):
            if not self.wf:
                return np.zeros((n, CHANNELS), dtype=np.float32)
            chunks = []
            remain = n
            loops = 0
            while remain > 0 and loops < 4:
                try:
                    raw = self.wf.readframes(remain)
                except Exception:
                    if not self.open_file():
                        break
                    loops += 1
                    continue
                if not raw:
                    self.rewind()
                    loops += 1
                    continue
                got = len(raw) // (CHANNELS * 2)
                if got <= 0:
                    self.rewind()
                    loops += 1
                    continue
                chunks.append(np.frombuffer(raw[: got * CHANNELS * 2], dtype=np.int16))
                remain -= got
            if not chunks:
                return np.zeros((n, CHANNELS), dtype=np.float32)
            flat = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
            arr = (flat.astype(np.float32) / 32768.0).reshape(-1, CHANNELS)
            if arr.shape[0] < n:
                pad = np.zeros((n - arr.shape[0], CHANNELS), dtype=np.float32)
                arr = np.vstack([arr, pad])
            return arr

        def close(self):
            if self.wf:
                try:
                    self.wf.close()
                except Exception:
                    pass
            self.wf = None

    class AudioEngine:
        def __init__(self):
            st = load_state()
            self.lock = threading.Lock()
            self.running = True
            self.playing = False
            self.fade_mode = "idle"  # idle | fade_in | running | fade_out
            self.main_vol = st["mainVol"]
            self.bg_vol = st["bgVol"]
            self.clean_eco = int(st.get("eco", 1))
            self.eco = int(st.get("jam", 1))
            self.last_vol = float(self.main_vol)
            self.sample_time = 0.0

            self.main_reader = TrackReader(MAIN_RAW)
            self.bg_reader = TrackReader(BG_RAW)

            self.ring = np.zeros((RING_LEN, CHANNELS), dtype=np.float32)
            self.write_pos = 0
            self.tap_prev = np.zeros((MAX_ECO, CHANNELS), dtype=np.float32)
            self.tap_last_delay = np.array([d[0] * (SR / 1000.0) for d in ECO_DEVICES], dtype=np.float64)
            self.arange_block = np.arange(BLOCK, dtype=np.float64)
            self.fade_in_ramp = np.linspace(0.0, 1.0, BLOCK, dtype=np.float32)[:, None]
            self.fade_out_ramp = np.linspace(1.0, 0.0, BLOCK, dtype=np.float32)[:, None]
            self.silence_bytes = np.zeros((BLOCK, CHANNELS), dtype=np.int16).tobytes()
            self.hp_prev_in = np.zeros((CHANNELS,), dtype=np.float32)

            # Precompute constant-power panning weights for mono-compatible spread.
            self.tap_lr = []
            for (_, _, _, _, gain, pan, tone) in ECO_DEVICES:
                ang = (pan + 1.0) * (math.pi * 0.25)
                gl = math.cos(ang) * 1.41421356 * gain
                gr = math.sin(ang) * 1.41421356 * gain
                self.tap_lr.append((np.float32(gl), np.float32(gr), tone))

            self.persist_state()

        def persist_state(self):
            save_state({
                "mainVol": int(self.main_vol),
                "bgVol": int(self.bg_vol),
                "eco": int(getattr(self, "clean_eco", 1)),
                "jam": int(self.eco),
                "hasBg": bool(os.path.exists(BG_RAW)),
                "playing": bool(self.playing),
            })

        def get_status(self) -> dict:
            with self.lock:
                return {
                    "ok": True,
                    "running": True,
                    "playing": bool(self.playing),
                    "mainVol": int(self.main_vol),
                    "bgVol": int(self.bg_vol),
                    "eco": int(getattr(self, "clean_eco", 1)),
                    "jam": int(self.eco),
                    "hasMain": bool(os.path.exists(MAIN_RAW) and self.main_reader.wf is not None),
                    "hasBg": bool(os.path.exists(BG_RAW) and self.bg_reader.wf is not None),
                    "browserRunning": is_browser_running(),
                    "engine": "realtime-numpy-pacat",
                }

        def _init_clean_dsp(self, n_ch):
            # Zero EQ / zero noise-gate: full-band voice + BG sound + 5ms lookahead maximizer
            la = int(float(globals().get("SR", 48000)) * 0.005)
            la = max(16, (la // 16) * 16)
            dsp = {
                "n_ch": n_ch,
                "la": la,
                "la_buf": np.zeros((la, n_ch), dtype=np.float32),
                "agc_g": 3.0,
                "lim_g": 1.0,
            }
            self._clean_dsp = dsp
            return dsp

        def _bq_apply(self, x, ker, st):
            return x

        def _get_clean_dsp(self, n_ch):
            dsp = getattr(self, "_clean_dsp", None)
            if dsp is None or dsp.get("n_ch") != n_ch or "la_buf" not in dsp:
                dsp = self._init_clean_dsp(n_ch)
            return dsp

        def _reset_echo(self):
            self.ring.fill(0.0)
            self.tap_prev.fill(0.0)
            self.hp_prev_in.fill(0.0)
            self.write_pos = 0
            self.tap_last_delay[:] = [d[0] * (SR / 1000.0) for d in ECO_DEVICES]
            self._clean_ring = None
            self._clean_wp = 0
            dsp = getattr(self, "_clean_dsp", None)
            if dsp is not None:
                if "la_buf" in dsp:
                    dsp["la_buf"].fill(0.0)
                dsp["agc_g"] = 3.0
                dsp["lim_g"] = 1.0

        def _apply_clean_eco(self, x):
            return x

        def _prep_clean_voice(self, x):
            return x.astype(np.float32, copy=False)

        def apply_vol_curve(self, x, v_start: float, v_end: float):
            v0 = max(0.0, float(v_start))
            v1 = max(0.0, float(v_end))
            vm = 0.5 * (v0 + v1)
            xf = x.astype(np.float32, copy=False)
            n_blk = xf.shape[0]
            n_ch = xf.shape[1]
            if max(v0, v1) <= 0.0:
                st = getattr(self, "_pro_st", None)
                if st is not None:
                    st["ag"] = 1.0
                    st["pu"].fill(0.0)
                    st["pe"].fill(0.0)
                    st["s1"].fill(0.0)
                    st["s2"].fill(0.0)
                if getattr(self, "_clean_ring", None) is not None:
                    self._clean_ring.fill(0.0)
                    self._clean_wp = 0
                return np.zeros_like(xf, dtype=np.float32)

            sr = float(globals().get("SR", 48000))
            st = getattr(self, "_pro_st", None)
            if st is None or st["n_ch"] != n_ch or st["sr"] != sr:
                ck = 160
                fc = 8500.0
                q = 0.7071
                w = 2.0 * math.pi * fc / sr
                cw, sw = math.cos(w), math.sin(w)
                al = sw / (2.0 * q)
                a0 = 1.0 + al
                b0 = (1.0 - cw) * 0.5 / a0
                b1 = (1.0 - cw) / a0
                b2 = b0
                a1 = -2.0 * cw / a0
                a2 = (1.0 - al) / a0
                h = np.zeros(ck, dtype=np.float32)
                z1 = z2 = 0.0
                for i in range(ck):
                    x0 = 1.0 if i == 0 else 0.0
                    y0 = b0 * x0 + z1
                    z1 = b1 * x0 - a1 * y0 + z2
                    z2 = b2 * x0 - a2 * y0
                    h[i] = y0
                idx = np.arange(ck)[:, None] - np.arange(ck)[None, :]
                M = np.where(idx >= 0, h[np.maximum(idx, 0)], 0.0).astype(np.float32)
                s1_v = np.zeros(ck, dtype=np.float32)
                s2_v = np.zeros(ck, dtype=np.float32)
                for iz1, iz2, arr in ((1.0, 0.0, s1_v), (0.0, 1.0, s2_v)):
                    z1, z2 = iz1, iz2
                    for i in range(ck):
                        y0 = z1
                        z1 = -a1 * y0 + z2
                        z2 = -a2 * y0
                        arr[i] = y0
                B1 = np.zeros(ck, dtype=np.float32)
                B2 = np.zeros(ck, dtype=np.float32)
                for j in range(ck):
                    z1 = z2 = 0.0
                    for i in range(j, ck):
                        x0 = 1.0 if i == j else 0.0
                        y0 = b0 * x0 + z1
                        z1 = b1 * x0 - a1 * y0 + z2
                        z2 = b2 * x0 - a2 * y0
                    B1[j] = z1
                    B2[j] = z2
                A = np.zeros((2, 2), dtype=np.float32)
                for col, (iz1, iz2) in enumerate(((1.0, 0.0), (0.0, 1.0))):
                    z1, z2 = iz1, iz2
                    for i in range(ck):
                        y0 = z1
                        z1 = -a1 * y0 + z2
                        z2 = -a2 * y0
                    A[0, col] = z1
                    A[1, col] = z2
                st = {
                    "n_ch": n_ch,
                    "sr": sr,
                    "ker": (M, s1_v[:, None], s2_v[:, None], A, B1, B2),
                    "s1": np.zeros((2, n_ch), dtype=np.float32),
                    "s2": np.zeros((2, n_ch), dtype=np.float32),
                    "pu": np.zeros((1, n_ch), dtype=np.float32),
                    "pe": np.zeros((1, n_ch), dtype=np.float32),
                    "ag": 1.0,
                }
                self._pro_st = st

            def _lpf(sig_in, state):
                M, s1_v, s2_v, A, B1, B2 = st["ker"]
                ck = M.shape[0]
                res = np.empty_like(sig_in, dtype=np.float32)
                z1, z2 = state[0:1, :], state[1:2, :]
                for pos in range(0, sig_in.shape[0], ck):
                    seg = sig_in[pos:pos + ck]
                    k = seg.shape[0]
                    if k == ck:
                        y = M @ seg + s1_v * z1 + s2_v * z2
                        nz1 = A[0, 0] * z1 + A[0, 1] * z2 + B1 @ seg
                        nz2 = A[1, 0] * z1 + A[1, 1] * z2 + B2 @ seg
                    else:
                        y = M[:k, :k] @ seg + s1_v[:k] * z1 + s2_v[:k] * z2
                        nz1, nz2 = z1, z2
                    res[pos:pos + k] = y
                    z1, z2 = nz1, nz2
                state[0] = z1[0]
                state[1] = z2[0]
                return res

            def _sat4x(a_p, b_p, knee, hard):
                head = hard - knee
                def _sh(z):
                    az = np.abs(z)
                    return np.where(az <= knee, z, np.sign(z) * (knee + head * np.tanh(np.maximum(az - knee, 0.0) / head)))
                m1 = 0.75 * a_p + 0.25 * b_p
                m2 = 0.50 * a_p + 0.50 * b_p
                m3 = 0.25 * a_p + 0.75 * b_p
                return (0.25 * (_sh(m1) + _sh(m2) + _sh(m3) + _sh(b_p))).astype(np.float32)

            if vm <= 100.0:
                f = vm / 100.0
                t_rms, min_g, max_g, knee = 0.62 * f, f, max(f, 30.0 * f), 0.90
            elif vm <= 200.0:
                u = (vm - 100.0) / 100.0
                t_rms, min_g, max_g, knee = 0.62 + 0.14 * u, 1.00 + 0.18 * u, 30.0 + 18.0 * u, 0.86
            elif vm <= 300.0:
                u = (vm - 200.0) / 100.0
                t_rms, min_g, max_g, knee = 0.76 + 0.12 * u, 1.18 + 0.26 * u, 48.0 + 22.0 * u, 0.80
            else:
                u = min(1.0, (vm - 300.0) / 100.0)
                t_rms, min_g, max_g, knee = 0.88 + 0.10 * u, 1.44 + 0.40 * u, 70.0 + 26.0 * u, 0.72

            blk_rms = float(np.sqrt(np.mean(xf * xf)) + 1e-9)
            ag = float(st["ag"])
            if blk_rms > 0.005:
                des = min(max_g, max(min_g, t_rms / blk_rms))
                ag_n = ag + (0.28 if des < ag else 0.10) * (des - ag)
            else:
                ag_n = ag
            g_ramp = np.linspace(ag, ag_n, n_blk, dtype=np.float32)[:, None]
            if abs(v1 - v0) > 0.01:
                g_ramp *= np.linspace(v0 / max(vm, 1e-6), v1 / max(vm, 1e-6), n_blk, dtype=np.float32)[:, None]
            st["ag"] = ag_n
            u_sig = xf * g_ramp

            u_ext = np.vstack((st["pu"], u_sig))
            st["pu"] = u_sig[-1:].copy()
            sat = _sat4x(u_ext[:-1], u_ext[1:], np.float32(knee), np.float32(0.968))
            sat = _lpf(sat, st["s1"])
            sat = np.clip(sat, -0.965, 0.965).astype(np.float32)

            eco_n = int(getattr(self, "clean_eco", 1) or 1)
            if int(getattr(self, "eco", 1) or 1) > 1:
                eco_n = 1
            if eco_n <= 1 or n_ch < 2:
                if getattr(self, "_clean_ring", None) is not None:
                    self._clean_ring = None
                    self._clean_wp = 0
                st["pe"].fill(0.0)
                st["s2"].fill(0.0)
                return sat

            rl = int(sr * 3.0)
            ring = getattr(self, "_clean_ring", None)
            if ring is None or ring.shape[0] != rl or ring.shape[1] != n_ch:
                ring = np.zeros((rl, n_ch), dtype=np.float32)
                self._clean_ring = ring
                self._clean_wp = 0
            wp = int(self._clean_wp)
            end = wp + n_blk
            if end <= rl:
                ring[wp:end] = sat
            else:
                p1 = rl - wp
                ring[wp:] = sat[:p1]
                ring[:n_blk - p1] = sat[p1:]

            def _tap(d_ms):
                ds = max(int(sr * 0.105), min(rl - n_blk - 4, int(sr * d_ms / 1000.0)))
                si = (wp - ds) % rl
                if si + n_blk <= rl:
                    return ring[si:si + n_blk]
                p1 = rl - si
                return np.concatenate((ring[si:], ring[:n_blk - p1]), axis=0)

            mv = 0.5 * (sat[:, 0] + sat[:, 1])
            mx = np.empty_like(sat, dtype=np.float32)
            c = np.float32(0.14)
            cg = np.float32(0.57)
            if eco_n == 2:
                t1 = _tap(170.0)
                tm1 = 0.5 * (t1[:, 0] + t1[:, 1])
                mx[:, 0] = mv + tm1 * np.float32(0.88)
                mx[:, 1] = mv * np.float32(0.92) + tm1
                self._clean_wp = end % rl
                e_ext = np.vstack((st["pe"], mx))
                st["pe"] = mx[-1:].copy()
                st["s2"].fill(0.0)
                out = _sat4x(e_ext[:-1], e_ext[1:], np.float32(0.86), np.float32(0.962))
                return np.clip(out, -0.965, 0.965).astype(np.float32)
            elif eco_n == 3:
                t1 = _tap(160.0)
                tm1 = 0.5 * (t1[:, 0] + t1[:, 1])
                t2 = _tap(320.0)
                tm2 = 0.5 * (t2[:, 0] + t2[:, 1])
                mx[:, 0] = mv + tm1 * np.float32(0.82) + tm2 * np.float32(0.78)
                mx[:, 1] = mv * np.float32(0.92) + tm1 * np.float32(0.95) + tm2 * np.float32(0.78)
                mk_e = np.float32(1.08)
            else:
                mx[:, 0] = mv
                mx[:, 1] = mv * np.float32(0.94)
                step_ms = 148.0 if eco_n <= 6 else (132.0 if eco_n <= 12 else 118.0)
                for k in range(1, eco_n):
                    tk = _tap(k * step_ms)
                    tmk = 0.5 * (tk[:, 0] + tk[:, 1])
                    gn = np.float32(max(0.55, 0.90 - 0.018 * (k - 1)))
                    if k % 2 == 1:
                        mx[:, 0] += tmk * (np.float32(0.76) * gn)
                        mx[:, 1] += tmk * gn
                    else:
                        mx[:, 0] += tmk * gn
                        mx[:, 1] += tmk * (np.float32(0.76) * gn)
                mx *= np.float32(1.0 / math.sqrt(1.0 + 0.10 * (eco_n - 1)))
                mk_e = np.float32(1.12 if eco_n <= 6 else (1.20 if eco_n <= 12 else 1.28))
            self._clean_wp = end % rl

            e_ext = np.vstack((st["pe"], mx))
            st["pe"] = mx[-1:].copy()
            out = _sat4x(e_ext[:-1] * mk_e, e_ext[1:] * mk_e, np.float32(0.84), np.float32(0.962))
            out = _lpf(out, st["s2"])
            return np.clip(out, -0.965, 0.965).astype(np.float32)



        def next_pcm_bytes(self) -> bytes:
            with self.lock:
                playing = self.playing
                fade_mode = self.fade_mode
                target_vol = float(self.main_vol)
                bg_vol = float(self.bg_vol)
                eco = int(self.eco)

                if not playing and fade_mode == "idle":
                    self.last_vol = target_vol
                    return self.silence_bytes

                main_dry = self.main_reader.read_block(BLOCK)
                has_bg = self.bg_reader.wf is not None and bg_vol > 0.0
                bg_dry = (
                    self.bg_reader.read_block(BLOCK) * np.float32(bg_vol / 100.0)
                    if has_bg
                    else None
                )
                dry = (main_dry + bg_dry) if has_bg else main_dry

                wpos = self.write_pos
                end_pos = wpos + BLOCK
                if end_pos <= RING_LEN:
                    self.ring[wpos:end_pos] = dry
                else:
                    first = RING_LEN - wpos
                    self.ring[wpos:] = dry[:first]
                    self.ring[: BLOCK - first] = dry[first:]

                if eco <= 1:
                    mixed = dry
                else:
                    mixed = dry.copy()
                    t_now = self.sample_time
                    for i in range(1, eco):
                        base_ms, jit_ms, jit_hz, phase, _, _, _ = ECO_DEVICES[i]
                        gl, gr, tone = self.tap_lr[i]
                        d_start = self.tap_last_delay[i]
                        d_end = (
                            base_ms + jit_ms * math.sin(2.0 * math.pi * jit_hz * t_now + phase)
                        ) * (SR / 1000.0)
                        d_end = max(0.0, min(float(RING_LEN - BLOCK - 2), d_end))
                        self.tap_last_delay[i] = d_end

                        delays = np.linspace(d_start, d_end, BLOCK, dtype=np.float64)
                        pos = (wpos + self.arange_block - delays) % RING_LEN
                        i0 = pos.astype(np.int32)
                        frac = (pos - i0).astype(np.float32)[:, None]
                        i1 = (i0 + 1) % RING_LEN
                        sig = self.ring[i0] * (1.0 - frac) + self.ring[i1] * frac

                        shifted = np.empty_like(sig)
                        shifted[0] = self.tap_prev[i]
                        shifted[1:] = sig[:-1]
                        self.tap_prev[i] = sig[-1]
                        if tone == "warm":
                            sig = 0.65 * sig + 0.35 * shifted
                        elif tone == "bright":
                            sig = 1.18 * sig - 0.18 * shifted
                        elif tone == "mid":
                            sig = 1.00 * sig - 0.12 * shifted

                        sig[:, 0] *= gl
                        sig[:, 1] *= gr
                        mixed += sig

                    # Natural density scaling: more devices feel thicker without collapsing.
                    scale = np.float32(1.0 / math.sqrt(1.0 + 0.25 * (eco - 1)))
                    mixed *= scale

                self.write_pos = end_pos % RING_LEN
                self.sample_time += BLOCK / float(SR)

                if eco <= 1:
                    clean_v = self._prep_clean_voice(main_dry)
                    if has_bg:
                        clean_v = clean_v + bg_dry
                    clean_v = self._apply_clean_eco(clean_v)
                else:
                    clean_v = self._prep_clean_voice(mixed)
                out = self.apply_vol_curve(clean_v, self.last_vol, target_vol)
                self.last_vol = target_vol

                if fade_mode == "fade_in":
                    out *= self.fade_in_ramp
                    self.fade_mode = "running"
                elif fade_mode == "fade_out":
                    out *= self.fade_out_ramp
                    self.fade_mode = "idle"
                    self.main_reader.rewind()
                    self.bg_reader.rewind()
                    self._reset_echo()

            return (np.clip(out, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()

        def handle_cmd(self, req: dict) -> dict:
            cmd = str(req.get("cmd", "")).lower()
            if cmd == "ping":
                return {"ok": True}
            if cmd == "status":
                return self.get_status()
            if cmd == "play":
                with self.lock:
                    if self.main_reader.wf is None:
                        self.main_reader.open_file()
                    if self.main_reader.wf is None:
                        return {"ok": False, "error": "Main audio not set (use live or call set)"}
                    if self.bg_reader.wf is None and os.path.exists(BG_RAW):
                        self.bg_reader.open_file()
                    if not self.playing:
                        self.playing = True
                        self.fade_mode = "fade_in"
                    self.persist_state()
                return self.get_status()
            if cmd == "stop":
                with self.lock:
                    if self.playing:
                        self.playing = False
                        self.fade_mode = "fade_out"
                    else:
                        self.fade_mode = "idle"
                        self._reset_echo()
                    self.persist_state()
                return self.get_status()
            if cmd == "vol":
                try:
                    val = max(0, min(MAX_VOL, int(req.get("val"))))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "Volume must be a whole number (0-400)"}
                with self.lock:
                    self.main_vol = val
                    self.persist_state()
                return self.get_status()
            if cmd == "bgvol":
                try:
                    val = max(0, min(MAX_VOL, int(req.get("val"))))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "BG volume must be a whole number (0-400)"}
                with self.lock:
                    self.bg_vol = val
                    self.persist_state()
                return self.get_status()
            if cmd == "eco":
                try:
                    val = max(1, min(MAX_ECO, int(req.get("val"))))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "Eco must be a whole number (1-20)"}
                with self.lock:
                    self.clean_eco = val
                    if self.clean_eco > 1:
                        self.eco = 1
                    self.persist_state()
                return self.get_status()
            elif cmd == "jam":
                try:
                    val = max(1, min(MAX_ECO, int(req.get("val"))))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "Eco must be a whole number (1-20)"}
                with self.lock:
                    self.eco = val
                    if self.eco > 1:
                        self.clean_eco = 1
                    self.persist_state()
                return self.get_status()
            if cmd == "reload":
                with self.lock:
                    self.main_reader.open_file()
                    self.bg_reader.open_file()
                    self._reset_echo()
                    if self.playing and self.main_reader.wf is not None:
                        self.fade_mode = "fade_in"
                    self.persist_state()
                return self.get_status()
            if cmd == "shutdown":
                with self.lock:
                    self.playing = False
                    self.running = False
                    self.persist_state()
                return {"ok": True, "shutdown": True}
            return {"ok": False, "error": f"Unknown command: {cmd}"}

    return AudioEngine


def run_daemon():
    try:
        import numpy as np
    except ImportError:
        print("ERROR: python3-numpy not installed. Run: bash setup_virtual_mic.sh", flush=True)
        sys.exit(1)

    if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
        print("Audio daemon already running.", flush=True)
        return

    if os.path.exists(AUDIO_SOCK):
        try:
            os.remove(AUDIO_SOCK)
        except Exception:
            pass

    ensure_virtual_mic()
    AudioEngine = create_engine_class(np)
    engine = AudioEngine()

    def start_pacat():
        env = os.environ.copy()
        env["PULSE_SINK"] = SINK_NAME
        env["PULSE_SOURCE"] = SOURCE_NAME
        return subprocess.Popen(
            [
                "pacat", "--playback", "--raw",
                f"--device={SINK_NAME}",
                "--format=s16le",
                f"--rate={SR}",
                f"--channels={CHANNELS}",
                "--latency-msec=60",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )

    def pa_watchdog():
        while engine.running:
            time.sleep(5.0)
            if not engine.running:
                break
            lock_pa_volumes()

    def audio_loop():
        proc = None
        while engine.running:
            try:
                if proc is None or proc.poll() is not None or proc.stdin is None:
                    lock_pa_volumes()
                    proc = start_pacat()
                pcm = engine.next_pcm_bytes()
                proc.stdin.write(pcm)
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                try:
                    if proc:
                        proc.terminate()
                except Exception:
                    pass
                proc = None
                time.sleep(0.1)
            except Exception as e:
                print(f"[audio_loop] {e}", flush=True)
                time.sleep(0.1)
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    with open(DAEMON_PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    def on_signal(signum, frame):
        engine.running = False

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(AUDIO_SOCK)
    os.chmod(AUDIO_SOCK, 0o600)
    server.listen(16)
    server.settimeout(0.5)

    threading.Thread(target=pa_watchdog, daemon=True).start()
    ath = threading.Thread(target=audio_loop, daemon=True)
    ath.start()

    print(f"Audio daemon started (PID={os.getpid()}, sock={AUDIO_SOCK})", flush=True)
    try:
        while engine.running:
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(2.0)
                buf = b""
                while b"\n" not in buf and len(buf) < 16384:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                lines = buf.decode("utf-8", errors="ignore").strip().splitlines()
                if lines:
                    req = json.loads(lines[0])
                    res = engine.handle_cmd(req)
                else:
                    res = {"ok": False, "error": "Empty request"}
                conn.sendall((json.dumps(res) + "\n").encode("utf-8"))
            except Exception as e:
                try:
                    conn.sendall((json.dumps({"ok": False, "error": str(e)}) + "\n").encode("utf-8"))
                except Exception:
                    pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
    finally:
        engine.running = False
        try:
            server.close()
        except Exception:
            pass
        for fp in (AUDIO_SOCK, DAEMON_PID_FILE):
            try:
                if os.path.exists(fp):
                    os.remove(fp)
            except Exception:
                pass
        engine.main_reader.close()
        engine.bg_reader.close()
        ath.join(timeout=2.0)
        print("Audio daemon stopped.", flush=True)


def is_call_page(page) -> bool:
    try:
        url = (page.url or "").lower()
        title = (page.title() or "").lower()
    except Exception:
        return False
    if any(k in url for k in ("groupcall", "/call/", "rtc", "videocall")):
        return True
    if "facebook.com/messages" not in url and "call" in title:
        return True
    return False


def _click_leave_button(target) -> str:
    for sel in LEAVE_CALL_SELECTORS:
        try:
            loc = target.locator(sel).first
            if loc.count() > 0 and loc.is_visible(timeout=400):
                loc.click(timeout=1500)
                return sel
        except Exception:
            continue
    return ""



# === [UI-MUTE-IPC] ===
def _ui_mute_toggle(ctx, want: str = "status") -> dict:
    want = str(want or "status").strip().lower()
    if want not in ("mute", "unmute", "status"):
        return {"ok": False, "reason": "bad_want"}
    pages = [x for x in list(ctx.pages) if not x.is_closed()]
    call_pgs = [x for x in pages if "groupcall" in str(getattr(x, "url", "")).lower()]
    if not call_pgs:
        return {"ok": False, "reason": "not_in_call"}
    last = None
    for pg in call_pgs:
        try:
            r = pg.evaluate(r"""(want) => {
                const bad = /leave|end\s*call|hang\s*up|hangup|disconnect|decline|reject|camera|video|share|screen|people|participant|member|chat|message|react|emoji|raise|hand|setting|more|close|exit|minimize|full\s*screen|record|invite|add\s+person|layout|view|speaker|volume|কল\s*(কেটে|শেষ|কাট)|ভিডিও|ক্যামেরা/i;
                const isMuteRe = /^mute(\s+(your\s+)?(microphone|mic|audio))?$|turn\s+off\s+(your\s+)?(microphone|mic)|mute\s+(your\s+)?(microphone|mic|audio)|মাইক্রোফোন\s+মিউট|মিউট\s+করুন/i;
                const isUnmuteRe = /^unmute(\s+(your\s+)?(microphone|mic|audio))?$|turn\s+on\s+(your\s+)?(microphone|mic)|unmute\s+(your\s+)?(microphone|mic|audio)|মাইক্রোফোন\s+আনমিউট|আনমিউট\s+করুন/i;
                const isRed = (bg) => {
                    const m = (bg || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/i);
                    if (!m) return false;
                    return Number(m[1]) > 180 && Number(m[2]) < 90 && Number(m[3]) < 90;
                };
                const bs = Array.from(document.querySelectorAll('[role="button"], button'));
                const cands = [];
                for (const b of bs) {
                    const st = window.getComputedStyle(b);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                    const rect = b.getBoundingClientRect();
                    if (rect.width < 18 || rect.height < 18) continue;
                    const al = (b.getAttribute('aria-label') || '').trim();
                    const ti = (b.getAttribute('title') || '').trim();
                    const tx = (b.innerText || '').replace(/\s+/g, ' ').trim();
                    const lbl = (al || ti || tx).replace(/\s+/g, ' ').trim();
                    if (!lbl || lbl.length > 60) continue;
                    if (bad.test(lbl)) continue;
                    const red = isRed(st.backgroundColor || '');
                    const pressed = b.getAttribute('aria-pressed');
                    const mHit = isMuteRe.test(lbl) && !/unmute|turn\s+on/i.test(lbl);
                    const uHit = isUnmuteRe.test(lbl);
                    if (mHit || uHit) {
                        const state = uHit ? 'muted' : (pressed === 'true' ? 'muted' : 'unmuted');
                        cands.push({el: b, lbl, red, state, pressed, mHit, uHit});
                    }
                }
                if (want === 'status') {
                    return {ok: true, found: cands.length > 0, state: cands[0] ? cands[0].state : 'unknown', labels: cands.map(c => c.lbl + ' [' + c.state + (c.red ? ',RED' : '') + ']')};
                }
                if (!cands.length) {
                    return {ok: false, reason: 'no_mute_btn', url: location.href};
                }
                const target = cands.find(c => !c.red) || null;
                if (!target) {
                    return {ok: false, reason: 'blocked_red_btn', labels: cands.map(c => c.lbl)};
                }
                if (want === 'mute' && target.state === 'muted') {
                    return {ok: true, already: true, state: 'muted', label: target.lbl};
                }
                if (want === 'unmute' && target.state === 'unmuted') {
                    return {ok: true, already: true, state: 'unmuted', label: target.lbl};
                }
                target.el.click();
                return {ok: true, clicked: true, label: target.lbl, from_state: target.state, to_state: want === 'mute' ? 'muted' : 'unmuted'};
            }""", want)
            if isinstance(r, dict) and r.get("ok"):
                return r
            last = r
        except Exception as e:
            last = {"ok": False, "reason": str(e)}
    return last or {"ok": False, "reason": "no_match"}
# === [/UI-MUTE-IPC] ===

def do_hangup(ctx, force: bool = False) -> dict:
    hung_up = False
    method = "none"
    detail = ""
    closed_tabs = 0
    try:
        pages = [x for x in list(ctx.pages) if not x.is_closed()]
    except Exception:
        pages = []
    if not pages:
        return {"ok": False, "hung_up": False, "method": "none", "detail": "no_pages", "closed_tabs": 0}
    def _is_gc(pg):
        try:
            u = str(getattr(pg, "url", "") or "").lower()
            return bool(is_call_page(pg) or "groupcall" in u or "/call/" in u or "room:" in u)
        except Exception:
            return False
    call_pages = [x for x in pages if _is_gc(x)]
    targets = call_pages if call_pages else pages
    js_find = r"""() => {
      const vh = window.innerHeight || 720;
      const vw = window.innerWidth || 1280;
      const bs = Array.from(document.querySelectorAll('[role=button], button, a[role=button]'));
      const bad = /mute|unmute|mic|camera|video|screen|share|chat|people|participant|setting|audio|speaker|more|react|raise/i;
      const good = /leave call|end call|hang ?up|disconnect|কল (কেটে|শেষ|থেকে বের|কাট)|^leave$|^end$/i;
      for (const b of bs) {
        const l = (b.getAttribute('aria-label') || b.getAttribute('title') || b.innerText || '').trim();
        if (!l || bad.test(l)) continue;
        if (good.test(l)) {
          const r = b.getBoundingClientRect();
          if (r.width >= 16 && r.height >= 16 && r.right > 0 && r.bottom > 0 && r.left < vw && r.top < vh) {
            return {x: r.left + r.width / 2, y: r.top + r.height / 2, label: 'label:' + l.slice(0, 40)};
          }
        }
      }
      for (const b of bs) {
        const r = b.getBoundingClientRect();
        if (r.width < 26 || r.width > 110 || r.height < 26 || r.height > 110 || r.top < vh * 0.42) continue;
        const cs = getComputedStyle(b);
        const bg = cs.backgroundColor || '';
        const m = bg.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
        if (m && +m[1] > 165 && +m[2] < 100 && +m[3] < 100) {
          return {x: r.left + r.width / 2, y: r.top + r.height / 2, label: 'red_btn'};
        }
        const sv = b.querySelector('svg');
        if (sv) {
          const sb = getComputedStyle(sv).fill || '';
          const sm = sb.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
          if (sm && +sm[1] > 165 && +sm[2] < 100 && +sm[3] < 100 && r.top > vh * 0.65) {
            return {x: r.left + r.width / 2, y: r.top + r.height / 2, label: 'red_svg'};
          }
        }
      }
      return null;
    }"""
    js_confirm = """() => {
      const bs = Array.from(document.querySelectorAll('[role=dialog] [role=button], [role=dialog] button, [role=button], button'));
      for (const b of bs) {
        const l = (b.getAttribute('aria-label') || b.getAttribute('title') || b.innerText || '').trim();
        if (/^(leave call|end call|end call for everyone|leave|কল কাটুন|বের হন)$/i.test(l)) {
          const r = b.getBoundingClientRect();
          if (r.width >= 20 && r.height >= 16) return {x: r.left + r.width / 2, y: r.top + r.height / 2, label: 'confirm:' + l};
        }
      }
      return null;
    }"""
    js_ended = """() => {
      const t = (document.body && document.body.innerText || '').toLowerCase();
      return /you left the call|call ended|rejoin|কল শেষ|আপনি কল থেকে বের/.test(t);
    }"""
    def _mouse_click_xy(pg, x, y):
        pg.mouse.move(float(x), float(y), steps=8)
        time.sleep(0.12)
        pg.mouse.down()
        time.sleep(0.08)
        pg.mouse.up()
    for p in targets:
        if hung_up:
            break
        try:
            if p.is_closed():
                continue
            p.bring_to_front()
            time.sleep(0.4)
        except Exception:
            pass
        try:
            vp = p.viewport_size or {"width": 1280, "height": 720}
            vw, vh = float(vp.get("width", 1280)), float(vp.get("height", 720))
        except Exception:
            vw, vh = 1280.0, 720.0
        started_gc = _is_gc(p)
        clicked_once = False
        for attempt in range(6):
            try:
                if p.is_closed():
                    hung_up = True
                    method = "mouse_click" if clicked_once else "tab_closed"
                    detail = f"closed_attempt_{attempt}"
                    break
                if clicked_once and p.evaluate(js_ended):
                    hung_up = True
                    method = "mouse_click"
                    detail = f"verified_ended_attempt_{attempt}"
                    break
            except Exception:
                pass
            try:
                p.mouse.move(vw * 0.5, vh * 0.42, steps=6)
                time.sleep(0.15)
                if attempt >= 1:
                    p.mouse.click(vw * 0.5, vh * 0.25)
                    time.sleep(0.25)
                p.mouse.move(vw * 0.5, vh * 0.86, steps=8)
                time.sleep(0.35)
                p.mouse.move(vw * (0.38 if attempt % 2 == 0 else 0.62), vh * 0.88, steps=6)
                time.sleep(0.35)
            except Exception:
                pass
            hit = None
            try:
                hit = p.evaluate(js_find)
            except Exception:
                hit = None
            if hit:
                try:
                    _mouse_click_xy(p, hit["x"], hit["y"])
                    clicked_once = True
                    detail = str(hit.get("label", "mouse"))
                    time.sleep(0.7)
                    try:
                        cf = p.evaluate(js_confirm)
                        if cf:
                            _mouse_click_xy(p, cf["x"], cf["y"])
                            detail += "+" + str(cf.get("label", "confirm"))
                            time.sleep(0.7)
                    except Exception:
                        pass
                    if p.is_closed():
                        hung_up = True
                        method = "mouse_click"
                        break
                    try:
                        u_now = str(getattr(p, "url", "") or "").lower()
                        if p.evaluate(js_ended) or (started_gc and "groupcall" not in u_now and "room:" not in u_now and not _is_gc(p)):
                            hung_up = True
                            method = "mouse_click"
                            break
                        if not p.evaluate(js_find):
                            time.sleep(0.6)
                            if p.is_closed() or not p.evaluate(js_find):
                                hung_up = True
                                method = "mouse_click"
                                break
                    except Exception:
                        pass
                except Exception as ex:
                    detail = str(ex)[:60]
            if not hung_up:
                frames = [p]
                try:
                    frames.extend(list(p.frames))
                except Exception:
                    pass
                for fr in frames:
                    for sel in LEAVE_CALL_SELECTORS:
                        try:
                            loc = fr.locator(sel).first
                            if loc.count() > 0 and loc.is_visible():
                                box = loc.bounding_box()
                                if box and box["width"] >= 12 and box["height"] >= 12:
                                    _mouse_click_xy(p, box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0)
                                else:
                                    loc.click(timeout=1500, force=True)
                                clicked_once = True
                                detail = "sel:" + sel[:30]
                                time.sleep(0.8)
                                if p.is_closed() or (not _is_gc(p)):
                                    hung_up = True
                                    method = "mouse_selector"
                                    break
                                try:
                                    cf = p.evaluate(js_confirm)
                                    if cf:
                                        _mouse_click_xy(p, cf["x"], cf["y"])
                                        time.sleep(0.6)
                                    if p.is_closed() or p.evaluate(js_ended) or not p.evaluate(js_find):
                                        hung_up = True
                                        method = "mouse_selector"
                                        break
                                except Exception:
                                    pass
                        except Exception:
                            continue
                    if hung_up:
                        break
        if not hung_up and _is_gc(p):
            try:
                alive = [x for x in list(ctx.pages) if not x.is_closed()]
                if len(alive) > 1 and (force or clicked_once or len(call_pages) >= 1):
                    p.close()
                    closed_tabs += 1
                    hung_up = True
                    method = "mouse_then_tab_close" if clicked_once else "tab_close_fallback"
                    if not detail:
                        detail = "closed_call_tab"
            except Exception as ex:
                detail = "close_err:" + str(ex)[:50]
    if not hung_up and not detail:
        detail = "tabs=" + str([str(getattr(x, "url", ""))[:60] for x in pages])
    return {
        "ok": hung_up,
        "hung_up": hung_up,
        "method": method,
        "detail": detail,
        "closed_tabs": closed_tabs,
    }


# === [AUTOHEAL-IPC] ===
AUTOHEAL_ID = 1
AUTOHEAL_IPC_VER = 6
AUTOHEAL_URL_FILE = os.path.join(BASE_DIR, f"autoheal_url_{AUTOHEAL_ID}.json")

def _ah_wait_ms(pg, ms: int):
    try:
        pg.wait_for_timeout(int(ms))
    except Exception:
        time.sleep(max(0.05, ms / 1000.0))

def _ah_force_hangup_fallback(ctx, prev_res=None):
    try:
        def _is_cp(pg):
            try:
                if "is_call_page" in globals():
                    return bool(is_call_page(pg))
            except Exception:
                pass
            return "groupcall" in str(getattr(pg, "url", "")).lower()

        pages = [x for x in list(ctx.pages) if not x.is_closed()]
        call_pgs = [x for x in pages if _is_cp(x)]
        if not call_pgs:
            out = dict(prev_res) if isinstance(prev_res, dict) else {}
            out.update({"ok": True, "left": True, "closed_tabs": 0})
            return out

        clicked = []
        for pg in call_pgs:
            try:
                c = pg.evaluate(r"""() => {
                    const re = /leave call|end call|hang ?up|disconnect|কল (কেটে|শেষ|কাট)/i;
                    const bad = /\b(mute|unmute|mic|camera|video|share|people|setting|more|react)\b/i;
                    const vh = window.innerHeight || 720;
                    const bs = Array.from(document.querySelectorAll('[role="button"], button, a[role="button"]'));
                    for (const b of bs) {
                        const st = window.getComputedStyle(b);
                        if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                        const r = b.getBoundingClientRect();
                        if (r.width < 22 || r.height < 22) continue;
                        const lbl = ((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || '') + ' ' + (b.getAttribute('title') || '')).replace(/\s+/g, ' ').trim();
                        if (lbl && lbl.length <= 50 && !bad.test(lbl) && re.test(lbl)) {
                            b.click();
                            return 'btn:' + lbl;
                        }
                    }
                    for (const b of bs) {
                        const st = window.getComputedStyle(b);
                        if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                        const r = b.getBoundingClientRect();
                        if (r.top > vh * 0.5 && r.width >= 30 && r.height >= 30 && b.querySelector('svg')) {
                            const bg = st.backgroundColor || '';
                            const m = bg.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
                            if (m && +m[1] >= 180 && +m[2] <= 95 && +m[3] <= 95) {
                                b.click();
                                return 'red_svg';
                            }
                        }
                    }
                    return '';
                }""")
                if c:
                    clicked.append(c)
            except Exception:
                pass
        if clicked:
            time.sleep(1.8)
        closed = 0
        for pg in [x for x in list(ctx.pages) if not x.is_closed()]:
            try:
                if _is_cp(pg):
                    pg.close()
                    closed += 1
            except Exception:
                pass
        if closed:
            time.sleep(0.8)
        still = any(_is_cp(x) for x in [x for x in list(ctx.pages) if not x.is_closed()])
        out = dict(prev_res) if isinstance(prev_res, dict) else {}
        out.update({"ok": not still, "left": not still, "fallback_clicked": clicked, "closed_tabs": closed, "still_has_call_tab": still})
        return out
    except Exception as e:
        out = dict(prev_res) if isinstance(prev_res, dict) else {}
        out.update({"ok": False, "left": False, "fallback_err": str(e)})
        return out

def _ah_raw_norm(s: str) -> str:
    import re as _re
    s = _re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff\ufe0e\ufe0f]", "", str(s or ""))
    return _re.sub(r"\s+", " ", s).strip().lower()

def _ah_norm_text(s: str) -> str:
    import unicodedata, re as _re
    s = _re.sub(r"^group\s+chat\s*:\s*", "", str(s or "").strip(), flags=_re.I)
    if not s:
        return ""
    nk = unicodedata.normalize("NFKD", s)
    out = []
    for ch in nk:
        o = ord(ch)
        if 0x0300 <= o <= 0x036F:
            continue
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "N") or (cat[0] == "M" and o > 0x036F):
            out.append(ch)
        else:
            out.append(" ")
    return _re.sub(r"\s+", " ", "".join(out)).strip().lower()

def _ah_extract_tid(u: str) -> str:
    import re as _re
    u = str(u or "")
    m = _re.search(r"/messages/(?:e2ee/)?t/(\d+)", u)
    if m:
        return m.group(1)
    m = _re.search(r"group_thread_id=(\d+)", u)
    if m:
        return m.group(1)
    return ""

def _ah_classify_url(u: str):
    import re as _re
    u = str(u or "").strip()
    if not u:
        return None, ""
    m = _re.search(r"https?://(?:www\.|m\.)?(?:facebook\.com/messages/(?:e2ee/)?t/|messenger\.com/(?:e2ee/)?t/)[0-9A-Za-z._%-]+", u)
    if m:
        return "thread", m.group(0).rstrip("/") + "/"
    if "groupcall" in u.lower() and u.startswith("http"):
        return "call", u
    return None, ""

def _ah_save_urls(ctx) -> dict:
    cur = {}
    if os.path.exists(AUTOHEAL_URL_FILE):
        try:
            with open(AUTOHEAL_URL_FILE, "r", encoding="utf-8") as f:
                cur = json.load(f)
        except Exception:
            cur = {}
    changed = False
    try:
        pages = [x for x in list(ctx.pages) if not x.is_closed()]
    except Exception:
        pages = []
    for pg in pages:
        try:
            kind, val = _ah_classify_url(getattr(pg, "url", ""))
        except Exception:
            continue
        if kind == "thread" and cur.get("thread_url") != val:
            cur["thread_url"] = val
            cur["thread_updated"] = time.time()
            changed = True
        elif kind == "call" and cur.get("call_url") != val:
            cur["call_url"] = val
            cur["call_updated"] = time.time()
            changed = True
    if changed:
        cur["id"] = AUTOHEAL_ID
        cur["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        try:
            atomic_write_json(AUTOHEAL_URL_FILE, cur)
        except Exception:
            pass
    return cur

def _ah_dom_hint(pg) -> dict:
    try:
        return pg.evaluate(r"""() => {
            const pick = (root) => {
                if (!root) return [];
                return Array.from(root.querySelectorAll('[role="button"], button, a[role="button"]'))
                    .map(b => {
                        const r = b.getBoundingClientRect();
                        if (r.width < 12 || r.height < 12) return '';
                        const t = (b.getAttribute('aria-label') || b.innerText || b.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
                        return t ? t.slice(0, 60) : '';
                    })
                    .filter(Boolean);
            };
            const mainEl = document.querySelector('[role="main"]');
            const dlgEl = document.querySelector('[role="dialog"], [aria-modal="true"]');
            const mBtns = pick(mainEl);
            const kw = /call|audio|voice|join|chat|start|leave|hang|ring|return|কল|যোগ/i;
            const callBtns = Array.from(new Set(mBtns.filter(x => kw.test(x)))).slice(0, 12);
            const headerBtns = Array.from(new Set(mBtns)).slice(0, 12);
            const dlgBtns = Array.from(new Set(pick(dlgEl))).slice(0, 10);
            const opened = Array.isArray(window.__ah_opened_urls) ? window.__ah_opened_urls.slice(-5) : [];
            return {
                url: location.href.slice(0, 140),
                call_btns: callBtns,
                main_btns: headerBtns,
                dlg_btns: dlgBtns,
                opened_urls: opened,
                body: ((mainEl || document.body) ? (mainEl || document.body).innerText : '').replace(/\s+/g, ' ').trim().slice(0, 220),
            };
        }""")
    except Exception as e:
        return {"err": str(e)}

def _ah_install_open_hook(pg):
    try:
        pg.evaluate(r"""() => {
            window.__ah_opened_urls = [];
            if (!window.__ah_orig_open) {
                window.__ah_orig_open = window.open;
                window.open = function(u, n, s) {
                    try {
                        if (u) window.__ah_opened_urls.push(new URL(String(u), location.href).href);
                    } catch (_) {
                        if (u) window.__ah_opened_urls.push(String(u));
                    }
                    return window.__ah_orig_open.apply(this, arguments);
                };
            }
        }""")
    except Exception:
        pass

def _ah_get_opened_urls(pg) -> list:
    try:
        res = pg.evaluate("() => Array.isArray(window.__ah_opened_urls) ? window.__ah_opened_urls.slice(-6) : []")
        return list(res or [])
    except Exception:
        return []

def _ah_call_state(pg) -> tuple:
    try:
        if pg.is_closed() or not is_call_page(pg):
            return False, "not_call_page", {}
    except Exception:
        return False, "err_url", {}
    try:
        st = pg.evaluate(r"""() => {
            const body = (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').trim();
            const bl = body.toLowerCase();
            if (/ready to call\??|call ended|you left the call|left the call|couldn't join|can't join|unable to join|no longer available/.test(bl)) {
                return {ok: false, reason: 'lobby_or_ended', body: body.slice(0, 160)};
            }
            const bs = Array.from(document.querySelectorAll('[role="button"], button, a[role="button"]'));
            const startRe = /^(start call|start|start audio call|start audio chat|start voice call|join call|join now|join audio call|join audio chat|rejoin|rejoin call|শুরু করুন|কল শুরু করুন|কলে যোগ দিন)$/i;
            const leaveRe = /leave call|end call|hang ?up|disconnect|কল (কেটে|শেষ|কাট)/i;
            const badLeave = /\b(mute|unmute|mic|camera|video|share|people|setting|more|react)\b/i;
            let hasStart = false, hasLeave = false, hasRed = false;
            const vh = window.innerHeight || 720;
            for (const b of bs) {
                const st = window.getComputedStyle(b);
                if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                const r = b.getBoundingClientRect();
                if (r.width < 22 || r.height < 22) continue;
                const al = (b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
                const ti = (b.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
                const tx = (b.innerText || '').replace(/\s+/g, ' ').trim();
                const lbl = (al || tx || ti);
                if (startRe.test(al) || startRe.test(tx) || startRe.test(ti)) hasStart = true;
                if (lbl && lbl.length <= 40 && !badLeave.test(lbl) && leaveRe.test(lbl)) hasLeave = true;
                if (r.top > vh * 0.5 && r.width >= 30 && r.height >= 30 && b.querySelector('svg')) {
                    const bg = st.backgroundColor || '';
                    const m = bg.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
                    if (m && +m[1] >= 180 && +m[2] <= 95 && +m[3] <= 95) hasRed = true;
                }
            }
            if (hasStart) return {ok: false, reason: 'start_or_join_visible', body: body.slice(0, 160)};
            if (hasLeave) return {ok: true, reason: 'leave_btn', body: body.slice(0, 160)};
            if (hasRed) return {ok: true, reason: 'red_hangup_btn', body: body.slice(0, 160)};
            if (bl.includes('waiting for others') || bl.includes('connected microphone') || bl.includes('connected speaker') || bl.includes('calling...') || bl.includes('ringing')) {
                return {ok: true, reason: 'call_text', body: body.slice(0, 160)};
            }
            return {ok: false, reason: 'no_active_call_signal', body: body.slice(0, 160)};
        }""")
        return bool(st.get("ok")), str(st.get("reason", "")), {"body": st.get("body", "")}
    except Exception as e:
        return False, "eval_err", {"err": str(e)}

def _ah_has_leave_btn(pg) -> bool:
    return _ah_call_state(pg)[0]

def _ah_is_in_call(ctx) -> tuple:
    try:
        pages = [x for x in list(ctx.pages) if not x.is_closed()]
    except Exception:
        return False, "", "no_pages", {}
    for pg in pages:
        ok, reason, info = _ah_call_state(pg)
        if ok:
            return True, str(getattr(pg, "url", "")), reason, info
    return False, "", "not_in_call", {}

def _ah_get_tabs(ctx, fast: bool = False) -> dict:
    tabs = []
    try:
        pages = [x for x in list(ctx.pages) if not x.is_closed()]
    except Exception:
        pages = []
    saved = _ah_save_urls(ctx)
    if fast:
        for pg in pages:
            try:
                tabs.append({"url": str(getattr(pg, "url", ""))[:160], "is_call": bool(is_call_page(pg))})
            except Exception:
                continue
        return {"ok": True, "id": AUTOHEAL_ID, "ipc_ver": AUTOHEAL_IPC_VER, "fast": True, "in_call": None, "tabs": tabs, "saved": saved}
    for pg in pages:
        try:
            u = str(getattr(pg, "url", ""))
            ic = bool(is_call_page(pg))
            ok, reason, info = _ah_call_state(pg) if ic else (False, "not_call_page", {})
            tabs.append({"url": u[:160], "is_call": ic, "has_leave": ok, "reason": reason, "body": info.get("body", "")})
        except Exception as e:
            tabs.append({"error": str(e)})
    in_call, call_u, c_reason, _ = _ah_is_in_call(ctx)
    return {"ok": True, "id": AUTOHEAL_ID, "ipc_ver": AUTOHEAL_IPC_VER, "fast": False, "in_call": in_call, "reason": c_reason, "active_call_url": call_u, "tabs": tabs, "saved": saved}

def _ah_smart_click(pg, attr_name: str, label: str, x: float = 0, y: float = 0) -> dict:
    sel = f'[{attr_name}="1"]'
    try:
        pg.locator(sel).first.click(timeout=3000)
        return {"clicked": True, "label": label, "method": "pw", "x": x, "y": y}
    except Exception:
        try:
            if x > 5 and y > 5:
                pg.mouse.click(x, y)
                return {"clicked": True, "label": label, "method": "mouse", "x": x, "y": y}
        except Exception:
            pass
        try:
            pg.locator(sel).first.click(timeout=2500, force=True)
            return {"clicked": True, "label": label, "method": "pw_force", "x": x, "y": y}
        except Exception:
            try:
                pg.evaluate(f"() => {{ const el = document.querySelector('{sel}'); if (el) el.click(); }}")
                return {"clicked": True, "label": label, "method": "js", "x": x, "y": y}
            except Exception as e2:
                return {"clicked": False, "label": label, "error": str(e2)}
    finally:
        try:
            pg.evaluate(f"() => document.querySelectorAll('{sel}').forEach(el => el.removeAttribute('{attr_name}'))")
        except Exception:
            pass

def _ah_click_join(pg, allow_start: bool = False, dry_run: bool = False) -> dict:
    js = r"""(args) => {
        const allowStart = !!args.allowStart;
        const dryRun = !!args.dryRun;
        document.querySelectorAll('[data-ah-join="1"]').forEach(el => el.removeAttribute('data-ah-join'));
        const bad = /\b(leave|end call|hang ?up|disconnect|decline|cancel|reject|invite|create|new message|start a new|setting|settings|device|speaker|mic|microphone|mute|unmute|camera|turn on|turn off|share|screen|open chat|show chat|hide chat|more options|react|raise|close|dismiss|message sent|go to replied)\b|কল (কেটে|শেষ|কাট|বন্ধ)|ছেড়ে|ছেড়ে|ত্যাগ|বাতিল|আমন্ত্রণ/i;
        const p1 = /^(join call|join now|join audio call|join video call|join room|return to call|rejoin|rejoin call|join|কলে যোগ দিন|এখনই যোগ দিন|আবার যোগ দিন|যোগ দিন|কলে ফিরুন)$/i;
        const p2 = /^(join audio chat|join voice chat|join voice call|join chat|অডিও চ্যাটে যোগ দিন)$/i;
        const p3 = /^(start call|start|start audio call|start audio chat|start voice call|start voice chat|শুরু করুন|কল শুরু করুন)$/i;
        const soft = /(join audio chat|join voice chat|join call|join now|join audio call|join voice call|return to call|rejoin call|কলে যোগ দিন|অডিও চ্যাটে যোগ দিন)/i;
        const roots = [document.querySelector('[role="dialog"], [aria-modal="true"]'), document.querySelector('[role="main"]'), document].filter(Boolean);
        let chosen = null;
        for (const root of roots) {
            const cands = [];
            for (const el of root.querySelectorAll('[role="button"], button, a[role="button"]')) {
                if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
                const st = window.getComputedStyle(el);
                if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                const r = el.getBoundingClientRect();
                if (r.width < 20 || r.height < 20) continue;
                if (root === document && r.left < 220) continue;
                const al = (el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
                const ti = (el.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
                const tx = (el.innerText || '').replace(/\s+/g, ' ').trim();
                const label = (al + ' ' + ti + ' ' + tx).replace(/\s+/g, ' ').trim();
                if (!label || label.length > 75 || bad.test(label)) continue;
                if (p1.test(al) || p1.test(tx) || p1.test(ti)) cands.push({el, label: al || tx || ti, prio: 1, r});
                else if (p2.test(al) || p2.test(tx) || p2.test(ti)) cands.push({el, label: al || tx || ti, prio: 2, r});
                else if (allowStart && (p3.test(al) || p3.test(tx) || p3.test(ti))) cands.push({el, label: al || tx || ti, prio: 3, r});
                else if (soft.test(label)) cands.push({el, label, prio: 4, r});
            }
            if (cands.length) {
                cands.sort((a, b) => a.prio - b.prio);
                chosen = cands[0];
                break;
            }
        }
        if (!chosen) return {found: false, label: ''};
        if (!dryRun) {
            chosen.el.scrollIntoView({block: 'center', inline: 'center'});
            chosen.el.setAttribute('data-ah-join', '1');
        }
        const cr = chosen.el.getBoundingClientRect();
        return {found: true, label: chosen.label, prio: chosen.prio, x: cr.left + cr.width / 2, y: cr.top + cr.height / 2};
    }"""
    try:
        info = pg.evaluate(js, {"allowStart": bool(allow_start), "dryRun": bool(dry_run)})
    except Exception as e:
        return {"clicked": False, "found": False, "error": str(e)}
    if not info or not info.get("found"):
        return {"clicked": False, "found": False, "label": ""}
    if dry_run:
        return {"clicked": False, "found": True, "label": info.get("label", ""), "x": info.get("x", 0), "y": info.get("y", 0)}
    return _ah_smart_click(pg, "data-ah-join", info.get("label", ""), info.get("x", 0), info.get("y", 0))

def _ah_click_start_audio_call(pg, dry_run: bool = False) -> dict:
    js = r"""(dryRun) => {
        document.querySelectorAll('[data-ah-startcall="1"]').forEach(el => el.removeAttribute('data-ah-startcall'));
        const okRe = /(^start\b.*\b(voice|audio)\b.*\b(call|chat)\b|^(voice|audio) (call|chat)\b|^start (a |an )?(group )?call\b|^call (group|chat|members)\b|অডিও কল|ভয়েস কল|ভয়েস কল|অডিও চ্যাট শুরু|কল করুন)/i;
        const vidRe = /\b(video|camera)\b/i;
        const badRe = /\b(end|leave|hang ?up|disconnect|mute|unmute|search|info|conversation|setting|settings|option|options|menu|more|close|back|minimize|profile|missed|decline|history|log|rename|nickname|photo|emoji|reply|forward|react|pin|delete|block|report|restrict|ignore|archive|unsend)\b/i;
        const mainRoot = document.querySelector('[role="main"]');
        const root = mainRoot || document;
        const cands = [];
        for (const el of root.querySelectorAll('[role="button"], button')) {
            if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
            const st = window.getComputedStyle(el);
            if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
            const r = el.getBoundingClientRect();
            if (r.width < 18 || r.height < 18 || r.top < 0 || r.top > 240) continue;
            if (!mainRoot && r.left < 240) continue;
            const al = (el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
            const ti = (el.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
            const lbl = al || ti;
            if (!lbl || lbl.length > 100 || vidRe.test(lbl)) continue;
            const core = lbl.replace(/\s+with\s+.*/i, '').trim();
            if (badRe.test(core)) continue;
            if (okRe.test(core) || okRe.test(lbl)) cands.push({el, label: lbl, right: r.right, x: r.left + r.width / 2, y: r.top + r.height / 2});
        }
        cands.sort((a, b) => b.right - a.right);
        if (!cands.length) return {found: false, label: ''};
        if (!dryRun) cands[0].el.setAttribute('data-ah-startcall', '1');
        return {found: true, label: cands[0].label, x: cands[0].x, y: cands[0].y};
    }"""
    try:
        info = pg.evaluate(js, bool(dry_run))
    except Exception as e:
        return {"clicked": False, "found": False, "error": str(e)}
    if not info or not info.get("found"):
        return {"clicked": False, "found": False, "label": ""}
    if dry_run:
        return {"clicked": False, "found": True, "label": info.get("label", ""), "x": info.get("x", 0), "y": info.get("y", 0)}
    return _ah_smart_click(pg, "data-ah-startcall", info.get("label", ""), info.get("x", 0), info.get("y", 0))

def _ah_click_dialog_confirm(pg) -> dict:
    js = r"""() => {
        document.querySelectorAll('[data-ah-dlg="1"]').forEach(el => el.removeAttribute('data-ah-dlg'));
        const dlgs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'));
        if (!dlgs.length) return {found: false};
        const okRe = /^(start( a| an)?( voice| audio| group)? (call|chat)|join( call| now| audio chat| voice chat| audio call)?|call|continue|allow|proceed|got it|ok|okay|confirm|শুরু করুন|কল করুন|যোগ দিন|চালিয়ে যান|চালিয়ে যান|অনুমতি দিন)$/i;
        const badRe = /\b(cancel|decline|close|dismiss|not now|block|video|camera|deny|never|no)\b|বাতিল|বন্ধ/i;
        for (const dlg of dlgs) {
            for (const b of dlg.querySelectorAll('[role="button"], button')) {
                if (b.disabled || b.getAttribute('aria-disabled') === 'true') continue;
                const st = window.getComputedStyle(b);
                if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                const r = b.getBoundingClientRect();
                if (r.width < 20 || r.height < 20) continue;
                const lbl = (b.getAttribute('aria-label') || b.innerText || b.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
                if (!lbl || lbl.length > 50 || badRe.test(lbl)) continue;
                if (okRe.test(lbl)) {
                    b.setAttribute('data-ah-dlg', '1');
                    return {found: true, label: lbl, x: r.left + r.width / 2, y: r.top + r.height / 2};
                }
            }
        }
        return {found: false};
    }"""
    try:
        info = pg.evaluate(js)
    except Exception:
        return {"clicked": False}
    if not info or not info.get("found"):
        return {"clicked": False}
    return _ah_smart_click(pg, "data-ah-dlg", info.get("label", ""), info.get("x", 0), info.get("y", 0))

def _ah_wait_main_ready(pg, max_sec: float = 12.0):
    dl = time.time() + max_sec
    while time.time() < dl:
        try:
            ready = pg.evaluate(r"""() => {
                const m = document.querySelector('[role="main"]');
                if (!m) return false;
                const bs = m.querySelectorAll('[role="button"], button');
                return bs.length >= 4;
            }""")
            if ready:
                _ah_wait_ms(pg, 1200)
                return True
        except Exception:
            pass
        _ah_wait_ms(pg, 700)
    return False

def _ah_find_thread_by_name(pg, query: str) -> dict:
    import re as _re
    raw_clean = _re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff\ufe0e\ufe0f]", "", str(query or "")).strip()
    q_raw = _ah_raw_norm(raw_clean)
    q_norm = _ah_norm_text(raw_clean)
    if not q_raw and not q_norm:
        return {"ok": False, "error": "empty_query"}
    q_tokens = [t for t in q_norm.split() if t]

    def _score(text: str) -> int:
        lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
        title = lines[0] if lines else str(text or "")
        tr = _ah_raw_norm(title)
        tn = _ah_norm_text(title)
        if q_raw and tr == q_raw:
            return 100
        if q_norm and tn == q_norm:
            return 95
        if q_raw and q_raw in tr:
            return 88
        if q_norm and len(q_norm) >= 3 and q_norm in tn:
            return 82
        if q_tokens and tn and all(tok in tn for tok in q_tokens):
            return 70
        hits = sum(1 for tok in q_tokens if tn and tok in tn)
        if q_tokens and len(q_tokens) >= 2 and hits >= max(2, (len(q_tokens) + 1) // 2):
            return 48 + hits * 5
        return 0

    def _scan_links():
        try:
            return pg.evaluate(r"""() => {
                const out = [], seen = new Set();
                for (const a of document.querySelectorAll('a[href*="/messages/t/"], a[href*="/messages/e2ee/t/"]')) {
                    const href = a.getAttribute('href') || '';
                    if (!href || seen.has(href)) continue;
                    const txt = (a.innerText || a.getAttribute('aria-label') || '').trim();
                    if (!txt) continue;
                    seen.add(href);
                    out.push({href: href.startsWith('http') ? href : ('https://www.facebook.com' + href), text: txt.slice(0, 180)});
                }
                return out;
            }""")
        except Exception:
            return []

    def _pick(min_score: int):
        best = None
        for row in _scan_links():
            sc = _score(row.get("text", ""))
            if sc >= min_score and (best is None or sc > best[0]):
                best = (sc, row["href"], row["text"].splitlines()[0].strip())
        if best:
            k, u = _ah_classify_url(best[1])
            if k == "thread":
                return {"ok": True, "thread_url": u, "tid": _ah_extract_tid(u), "matched": best[2], "score": best[0]}
        return None

    try:
        if "/messages" not in str(getattr(pg, "url", "")):
            pg.goto("https://www.facebook.com/messages/", wait_until="domcontentloaded", timeout=45000)
            _ah_wait_ms(pg, 3500)
    except Exception as e:
        return {"ok": False, "error": f"messages_goto_fail: {e}"}

    hit = _pick(70)
    if hit:
        return hit

    terms = [raw_clean]
    if q_norm and q_norm != q_raw and len(q_norm) >= 2:
        terms.append(q_norm)

    sel = 'input[aria-label*="Search Messenger" i], input[placeholder*="Search Messenger" i], input[aria-label*="Search" i][role="combobox"], input[type="search"]'
    for term in terms:
        try:
            inp = pg.locator(sel).first
            if inp.count() == 0:
                pg.goto("https://www.facebook.com/messages/", wait_until="domcontentloaded", timeout=45000)
                _ah_wait_ms(pg, 3200)
                inp = pg.locator(sel).first
            if inp.count() == 0:
                continue
            inp.click(timeout=3000)
            try:
                pg.keyboard.press("Control+A")
                pg.keyboard.press("Backspace")
            except Exception:
                pass
            inp.fill(term, timeout=3000)
            _ah_wait_ms(pg, 300)
            try:
                pg.keyboard.type(" ")
                pg.keyboard.press("Backspace")
            except Exception:
                pass
            _ah_wait_ms(pg, 3000)
            hit = _pick(48)
            if hit:
                return hit
            opts = pg.locator('[role="listbox"] [role="option"], [role="option"], [role="grid"] [role="row"]')
            opt_best = None
            for idx in range(min(opts.count(), 16)):
                try:
                    t = (opts.nth(idx).inner_text(timeout=800) or "").strip()
                except Exception:
                    continue
                tl = t.lower()
                if not t or "search messenger" in tl or "search messages for" in tl:
                    continue
                sc = _score(t)
                if sc >= 48 and (opt_best is None or sc > opt_best[0]):
                    opt_best = (sc, idx, t.splitlines()[0].strip())
            if opt_best:
                opts.nth(opt_best[1]).click(timeout=3000)
                _ah_wait_ms(pg, 3200)
                k, u = _ah_classify_url(getattr(pg, "url", ""))
                if k == "thread":
                    return {"ok": True, "thread_url": u, "tid": _ah_extract_tid(u), "matched": opt_best[2], "score": opt_best[0]}
        except Exception:
            continue
    return {"ok": False, "error": "gc_not_found"}

def _ah_find_only(ctx, query: str) -> dict:
    try:
        pages = [x for x in list(ctx.pages) if not x.is_closed()]
        pg = next((x for x in pages if not is_call_page(x)), None) or ctx.new_page()
        return _ah_find_thread_by_name(pg, query)
    except Exception as e:
        return {"ok": False, "error": str(e)}

def _ah_dump_dom(ctx, nav_url: str = "", wait_sec: float = 5.0) -> dict:
    try:
        if nav_url:
            pages = [x for x in list(ctx.pages) if not x.is_closed()]
            pg = next((x for x in pages if not is_call_page(x)), None) or (pages[0] if pages else ctx.new_page())
            pg.goto(nav_url, wait_until="domcontentloaded", timeout=45000)
            _ah_wait_ms(pg, int(float(wait_sec) * 1000))
        tabs = []
        for pg in [x for x in list(ctx.pages) if not x.is_closed()]:
            try:
                h = _ah_dom_hint(pg)
                ok, reason, _ = _ah_call_state(pg) if is_call_page(pg) else (False, "not_call_page", {})
                h["is_call"] = bool(is_call_page(pg))
                h["in_call"] = ok
                h["reason"] = reason
                tabs.append(h)
            except Exception as e:
                tabs.append({"url": str(getattr(pg, "url", "")), "error": str(e)})
        return {"ok": True, "id": AUTOHEAL_ID, "ipc_ver": AUTOHEAL_IPC_VER, "tabs": tabs}
    except Exception as e:
        return {"ok": False, "id": AUTOHEAL_ID, "ipc_ver": AUTOHEAL_IPC_VER, "error": str(e)}

def do_leave_call_strict(ctx) -> dict:
    try:
        res = {}
        try:
            res = do_hangup(ctx, force=True)
        except Exception as e:
            res = {"err": str(e)}
        return _ah_force_hangup_fallback(ctx, res)
    except Exception as e:
        return {"ok": False, "left": False, "error": str(e)}

def do_join_call(ctx, thread_url: str = "", call_url: str = "", search_name: str = "", target_tid: str = "", allow_start_call: bool = False, switch_call: bool = False) -> dict:
    try:
        saved = _ah_save_urls(ctx)
        t_url = (thread_url or "").strip()
        c_url = (call_url or "").strip()
        search_q = (search_name or "").strip()
        want_tid = (target_tid or _ah_extract_tid(t_url) or _ah_extract_tid(c_url)).strip()
        explicit_target = bool(t_url or c_url or search_q or want_tid)

        # Fallback to saved URL ONLY when NO explicit target was requested (!ds / auto_heal)
        if not explicit_target:
            t_url = (saved.get("thread_url") or "").strip()
            c_url = (saved.get("call_url") or "").strip()
            want_tid = _ah_extract_tid(t_url) or _ah_extract_tid(c_url)

        if not t_url and not c_url and want_tid:
            t_url = f"https://www.facebook.com/messages/t/{want_tid}/"

        pages = [x for x in list(ctx.pages) if not x.is_closed()]
        main_pg = next((x for x in pages if not is_call_page(x)), None) or ctx.new_page()

        # 1. Resolve search_name FIRST (while existing call stays untouched!)
        matched_name = ""
        if not t_url and not c_url and search_q:
            found = _ah_find_thread_by_name(main_pg, search_q)
            if not found.get("ok"):
                return {"ok": False, "joined": False, "ipc_ver": AUTOHEAL_IPC_VER, "searched": True, "stage": "gc_not_found", "query": search_q, "error": found.get("error", "gc_not_found")}
            t_url = found["thread_url"]
            want_tid = found.get("tid", "")
            matched_name = found.get("matched", "")

        if not t_url and not c_url:
            return {"ok": False, "joined": False, "ipc_ver": AUTOHEAL_IPC_VER, "stage": "no_url", "error": "No saved thread_url or call_url"}

        in_call, active_u, reason, info = _ah_is_in_call(ctx)
        if in_call:
            cur_tid = _ah_extract_tid(active_u)
            if want_tid and cur_tid and want_tid == cur_tid:
                return {"ok": True, "joined": True, "ipc_ver": AUTOHEAL_IPC_VER, "already_in_call": True, "searched": bool(search_q), "matched": matched_name, "want_tid": want_tid, "reason": reason, "thread_url": t_url, "active_call_url": active_u, "body": info.get("body", ""), "stage": "already_in_call"}

        def _confirm_call(pg):
            ok, rsn, inf = _ah_call_state(pg)
            if not ok:
                return False, rsn, inf
            _ah_wait_ms(pg, 2500)
            return _ah_call_state(pg)

        if t_url:
            # 2. Load target thread cleanly in main_pg (clear leftover search typeahead!)
            cur_u = str(getattr(main_pg, "url", ""))
            if not cur_u.rstrip("/").startswith(t_url.rstrip("/")):
                main_pg.goto(t_url, wait_until="domcontentloaded", timeout=45000)
            _ah_wait_main_ready(main_pg, 12.0)
            try:
                main_pg.keyboard.press("Escape")
                _ah_wait_ms(main_pg, 300)
                main_pg.keyboard.press("Escape")
            except Exception:
                pass
            _ah_wait_ms(main_pg, 800)

            if want_tid and "/messages/e2ee/t/" not in t_url:
                try:
                    bl = (main_pg.evaluate("() => (document.body ? document.body.innerText : '').toLowerCase().slice(0, 500)") or "")
                    if "this content isn't available" in bl or "page isn't available" in bl or "couldn't find this thread" in bl:
                        e2ee_u = f"https://www.facebook.com/messages/e2ee/t/{want_tid}/"
                        main_pg.goto(e2ee_u, wait_until="domcontentloaded", timeout=45000)
                        _ah_wait_main_ready(main_pg, 12.0)
                        t_url = e2ee_u
                except Exception:
                    pass

            # 3. Verify a Join or Start button actually exists BEFORE leaving old call!
            mode = ""
            probe = {"found": False}
            for _ in range(5):
                probe = _ah_click_join(main_pg, allow_start=False, dry_run=True)
                if probe.get("found"):
                    mode = "join"
                    break
                _ah_wait_ms(main_pg, 1200)
            if not mode and allow_start_call:
                probe = _ah_click_start_audio_call(main_pg, dry_run=True)
                if probe.get("found"):
                    mode = "start"
            if not mode:
                return {"ok": False, "joined": False, "ipc_ver": AUTOHEAL_IPC_VER, "searched": bool(search_q), "matched": matched_name, "stage": "thread_no_btn", "thread_url": t_url, "hint": _ah_dom_hint(main_pg)}

            # 4. Now safe to leave old call (if switching groups)
            if in_call and (switch_call or explicit_target):
                do_leave_call_strict(ctx)
                _ah_wait_ms(main_pg, 1500)

            # Close stale non-active call tabs so new call_pg detection is unambiguous
            for sp in [x for x in list(ctx.pages) if not x.is_closed()]:
                try:
                    if sp is not main_pg and is_call_page(sp):
                        sp.close()
                except Exception:
                    pass

            before_ids = set(id(x) for x in [x for x in list(ctx.pages) if not x.is_closed()])
            captured_pages = []
            def _on_pg(np):
                try:
                    captured_pages.append(np)
                except Exception:
                    pass
            has_on = False
            try:
                ctx.on("page", _on_pg)
                has_on = True
            except Exception:
                pass

            _ah_install_open_hook(main_pg)
            c1 = _ah_click_join(main_pg, allow_start=False) if mode == "join" else _ah_click_start_audio_call(main_pg)
            if not c1.get("clicked"):
                if has_on:
                    try: ctx.remove_listener("page", _on_pg)
                    except Exception: pass
                return {"ok": False, "joined": False, "ipc_ver": AUTOHEAL_IPC_VER, "searched": bool(search_q), "matched": matched_name, "stage": "thread_click_fail", "thread_url": t_url, "hint": _ah_dom_hint(main_pg)}

            call_pg = None
            dlg_clicked = []
            mouse_retried = False
            try:
                for step in range(44):
                    _ah_wait_ms(main_pg, 500)
                    # Check captured event page
                    live_cap = [x for x in captured_pages if not x.is_closed()]
                    if live_cap:
                        call_pg = live_cap[-1]
                        break
                    cur_pages = [x for x in list(ctx.pages) if not x.is_closed()]
                    new_pgs = [x for x in cur_pages if id(x) not in before_ids]
                    if new_pgs:
                        call_pg = new_pgs[-1]
                        break
                    found_cp = next((x for x in cur_pages if is_call_page(x)), None)
                    if found_cp is not None:
                        call_pg = found_cp
                        break
                    # Check in-page confirmation dialog
                    dc = _ah_click_dialog_confirm(main_pg)
                    if dc.get("clicked"):
                        dlg_clicked.append(dc.get("label", ""))
                    # Check window.open interceptor fallback (bypasses popup blockers!)
                    if step >= 10:
                        opened = _ah_get_opened_urls(main_pg)
                        call_u = next((u for u in reversed(opened) if "groupcall" in u.lower() or "call" in u.lower()), "")
                        if call_u:
                            call_pg = ctx.new_page()
                            call_pg.goto(call_u, wait_until="domcontentloaded", timeout=45000)
                            break
                    # Retry click with real mouse coords once if still nothing at step 8
                    if step == 8 and not mouse_retried and not dlg_clicked:
                        mouse_retried = True
                        mx, my = float(c1.get("x") or 0), float(c1.get("y") or 0)
                        if mx > 10 and my > 10:
                            try: main_pg.mouse.click(mx, my)
                            except Exception: pass
            finally:
                if has_on:
                    try: ctx.remove_listener("page", _on_pg)
                    except Exception: pass

            if call_pg is None:
                return {"ok": False, "joined": False, "ipc_ver": AUTOHEAL_IPC_VER, "searched": bool(search_q), "matched": matched_name, "stage": "thread_no_popup", "btn1": c1.get("label", ""), "dlg": dlg_clicked, "thread_url": t_url, "hint": _ah_dom_hint(main_pg)}

            _ah_wait_ms(call_pg, 2500)
            last_btn2 = ""
            for _ in range(12):
                ok, rsn, inf = _confirm_call(call_pg)
                if ok:
                    _ah_save_urls(ctx)
                    return {"ok": True, "joined": True, "ipc_ver": AUTOHEAL_IPC_VER, "searched": bool(search_q), "matched": matched_name, "want_tid": want_tid, "stage": "thread_popup_ok", "btn1": c1.get("label", ""), "btn2": last_btn2, "dlg": dlg_clicked, "reason": rsn, "thread_url": t_url, "active_call_url": str(getattr(call_pg, "url", "")), "body": inf.get("body", "")}
                c2 = _ah_click_join(call_pg, allow_start=True)
                if c2.get("clicked"):
                    last_btn2 = c2.get("label", "")
                    for _ in range(8):
                        _ah_wait_ms(call_pg, 1500)
                        ok, rsn, inf = _confirm_call(call_pg)
                        if ok:
                            _ah_save_urls(ctx)
                            return {"ok": True, "joined": True, "ipc_ver": AUTOHEAL_IPC_VER, "searched": bool(search_q), "matched": matched_name, "want_tid": want_tid, "stage": "thread_popup_ok", "btn1": c1.get("label", ""), "btn2": last_btn2, "dlg": dlg_clicked, "reason": rsn, "thread_url": t_url, "active_call_url": str(getattr(call_pg, "url", "")), "body": inf.get("body", "")}
                else:
                    _ah_click_dialog_confirm(call_pg)
                    _ah_wait_ms(call_pg, 1200)
            return {"ok": False, "joined": False, "ipc_ver": AUTOHEAL_IPC_VER, "searched": bool(search_q), "matched": matched_name, "stage": "thread_popup_no_confirm", "btn1": c1.get("label", ""), "btn2": last_btn2, "dlg": dlg_clicked, "thread_url": t_url, "hint": _ah_dom_hint(call_pg)}

        if in_call and (switch_call or explicit_target):
            do_leave_call_strict(ctx)
            _ah_wait_ms(main_pg, 1500)
        main_pg.goto(c_url, wait_until="domcontentloaded", timeout=45000)
        _ah_wait_ms(main_pg, 3500)
        for _ in range(6):
            c2 = _ah_click_join(main_pg, allow_start=True)
            if c2.get("clicked"):
                for _ in range(8):
                    _ah_wait_ms(main_pg, 1500)
                    ok, rsn, inf = _confirm_call(main_pg)
                    if ok:
                        _ah_save_urls(ctx)
                        return {"ok": True, "joined": True, "ipc_ver": AUTOHEAL_IPC_VER, "want_tid": want_tid, "stage": "call_url_ok", "btn1": "", "btn2": c2.get("label", ""), "reason": rsn, "active_call_url": str(getattr(main_pg, "url", "")), "body": inf.get("body", "")}
            _ah_wait_ms(main_pg, 1200)
        return {"ok": False, "joined": False, "ipc_ver": AUTOHEAL_IPC_VER, "stage": "call_url_no_confirm", "hint": _ah_dom_hint(main_pg)}
    except Exception as e:
        return {"ok": False, "joined": False, "ipc_ver": AUTOHEAL_IPC_VER, "stage": "exception", "error": str(e)}
# === [/AUTOHEAL-IPC] ===


# === [AH-CLI-HU-FB] ===
def _ah_cli_hangup_fallback(force=True):
    import json as _json, os as _os, subprocess as _sp, time as _time
    bid = 2
    prof_path = str(globals().get("PROFILE_DIR", "") or "")
    prof_name = _os.path.basename(prof_path.rstrip("/")) if prof_path else ""
    if not prof_name:
        return None
    try:
        ps_out = _sp.check_output(["ps", "-eo", "args"], text=True, stderr=_sp.DEVNULL, timeout=5)
    except Exception:
        return None
    alive = any((f"/{prof_name}" in ln and "--type=renderer" in ln) for ln in ps_out.splitlines())
    if not alive:
        return None
    cmd_f = str(globals().get("BROWSER_CMD_FILE", "") or "")
    res_f = str(globals().get("BROWSER_RES_FILE", "") or "")
    if not cmd_f or not res_f:
        return None
    def _aw(fp, obj):
        tmp = f"{fp}.tmp.{_os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            _json.dump(obj, f, ensure_ascii=True)
        _os.replace(tmp, fp)
    def _send(action, timeout_s=12.0):
        rid = f"hu_{bid}_{action}_{int(_time.time()*1000)}_{_os.getpid()}"
        payload = {"id": rid, "action": action, "force": bool(force), "ts": _time.time()}
        if bid in (2, 3, 4, 5):
            payload["target_id"] = bid
        try:
            _aw(cmd_f, payload)
        except Exception as e:
            return {"ok": False, "error": f"cmd_write_err: {e}"}
        dl = _time.time() + timeout_s
        while _time.time() < dl:
            _time.sleep(0.35)
            if _os.path.exists(res_f):
                try:
                    with open(res_f, "r", encoding="utf-8", errors="replace") as f:
                        r = _json.load(f)
                    if r.get("id") == rid:
                        return r
                except Exception:
                    pass
        return {"ok": False, "error": f"timeout_{action}"}
    r1 = _send("hangup", 11.0)
    if r1.get("ok") or r1.get("hung_up") or r1.get("left"):
        return {"ok": True, "hung_up": True, "audio_stopped": True, "via": "ipc_hangup", "detail": r1}
    if bid in (2, 3, 4, 5):
        r2 = _send("leave_call", 14.0)
        if r2.get("ok") or r2.get("left") or r2.get("hung_up"):
            return {"ok": True, "hung_up": True, "audio_stopped": True, "via": "ipc_leave_call", "detail": r2}
        return {"ok": False, "hung_up": False, "audio_stopped": True, "error": f"IPC hangup failed: {r1.get('error') or r1} / {r2.get('error') or r2}"}
    return {"ok": False, "hung_up": False, "audio_stopped": True, "error": f"IPC hangup failed: {r1.get('error') or r1}"}
# === [/AH-CLI-HU-FB] ===

def open_messenger_browser(display: str = ":101"):
    """Opens persistent Playwright Chromium bound to SiyamVirtualMic."""
    import sys as _cdp_sys
    _cdp_d = __import__('os').path.dirname(__import__('os').path.abspath(__file__))
    if _cdp_d not in _cdp_sys.path: _cdp_sys.path.insert(0, _cdp_d)
    from cdp_browser import make_playwright as _cdp_make_pw
    sync_playwright = _cdp_make_pw(cdp_port=9222)

    ensure_virtual_mic()
    os.makedirs(PROFILE_DIR, exist_ok=True)
    env = os.environ.copy()
    env["DISPLAY"] = display
    env["PULSE_SINK"] = "SiyamBrowserOut3"
    env["PULSE_SOURCE"] = SOURCE_NAME

    last_cmd_id = None
    if os.path.exists(BROWSER_CMD_FILE):
        try:
            with open(BROWSER_CMD_FILE, "r", encoding="utf-8") as f:
                old = json.load(f)
            last_cmd_id = old.get("id")
        except Exception:
            pass

    print(f"Launching Messenger Web Chromium on DISPLAY={display} with PULSE_SOURCE={SOURCE_NAME} ...", flush=True)
    with sync_playwright() as p:
        _shm_ok = False
        try:
            if os.path.isdir("/dev/shm") and hasattr(os, "statvfs"):
                _sv = os.statvfs("/dev/shm")
                _shm_ok = (_sv.f_blocks * _sv.f_frsize >= 1073741824) and (_sv.f_bavail * _sv.f_frsize >= 536870912)
        except Exception:
            _shm_ok = False
        _ign_args = ["--disable-dev-shm-usage"] if _shm_ok else []
        print(f"[SHM] use_dev_shm={_shm_ok} ignore_default_args={_ign_args}", flush=True)
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=PROFILE_DIR,
            headless=False,
            env=env,
            ignore_default_args=_ign_args,
            args=[
                "--mute-audio",
                "--no-sandbox",
        "--disable-popup-blocking",
                "--disable-setuid-sandbox",
                "--use-fake-ui-for-media-stream",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-features=WebRtcAllowInputVolumeAdjustment",
                "--disable-blink-features=AutomationControlled",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--disable-gpu",
                "--renderer-process-limit=1",
                "--js-flags=--max-old-space-size=1536",
                "--disable-gpu-compositing",
                "--disable-software-rasterizer",
                "--disable-extensions",
                "--disable-smooth-scrolling",
                "--disable-sync",
                "--disable-translate",
                "--no-first-run",
                "--window-size=1280,720",
            ],
            permissions=["microphone"],
        )
        ctx.add_init_script(NO_MEDIA_JS)
        ctx.add_init_script(RAW_AUDIO_INIT_JS)
        # BLOCK_REMOTE_VIDEO (audio/mic 100% intact)
        ctx.add_init_script("""(() => {
          const killVid = (v) => {
            try {
              if (v.srcObject && v.srcObject.getVideoTracks) {
                v.srcObject.getVideoTracks().forEach(tr => { tr.enabled = false; });
              }
              v.style.display = 'none';
              if (v.pause) v.pause();
            } catch (e) {}
          };
          const scan = () => document.querySelectorAll('video').forEach(killVid);
          setInterval(scan, 1500);
          document.addEventListener('DOMContentLoaded', scan);
        })();""")

        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(START_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"Initial navigation warning: {e}", flush=True)
        print(f"Messenger Web opened at {START_URL}! Connect via VNC (127.0.0.1:5902 via SSH tunnel).", flush=True)

        try:
            _cdp_t = __import__('time')
            _cdp_sess = None
            _mc_n = 0
            _next_mem_clean = _cdp_t.monotonic() + 3600
            while True:
                if _cdp_t.monotonic() >= _next_mem_clean:
                    _next_mem_clean = _cdp_t.monotonic() + 3600
                    try:
                        if _cdp_sess is None:
                            _cdp_sess = None  # [disabled-for-call-stability]
                        _mc_n = (_mc_n + 1) if '_mc_n' in locals() else 1
                        _mc_lvl = 'critical' if (_mc_n % 5 == 0) else 'moderate'
                        _mc_ok = 0
                        for _m, _pr in (
                            ('HeapProfiler.collectGarbage', None),
                            ('Memory.forciblyPurgeJavaScriptMemory', None),
                            ('Memory.simulatePressureNotification', {'level': _mc_lvl}),
                        ):
                            try:
                                pass  # [disabled-for-call-stability]
                                _mc_ok += 1
                            except Exception:
                                pass
                        pass  # [disabled-mem-clean-log]
                        pass  # [deduped] _cdp_sess.send("Memory.simulatePressureNotification", {"level": "critical"})
                        pass  # [deduped] _cdp_sess.send("HeapProfiler.collectGarbage")
                        pass  # [deduped] _cdp_sess.send("Network.clearBrowserCache")
                        pass  # [disabled-mem-clean-log]
                    except Exception as _ce:
                        _cdp_sess = None
                        pass  # [disabled-mem-clean-log]
                if '_ah_next_url' not in locals():
                    _ah_next_url = time.monotonic() + 5
                if time.monotonic() >= _ah_next_url:
                    _ah_next_url = time.monotonic() + 15
                    try:
                        _ah_save_urls(ctx)
                    except Exception:
                        pass
                if '_ah_hb_next' not in locals() or time.monotonic() >= _ah_hb_next:
                    _ah_hb_next = time.monotonic() + 5
                    try:
                        _hbt = '/tmp/prince_hb_1.json.tmp'
                        with open(_hbt, 'w', encoding='utf-8') as _hbf:
                            _hbf.write(json.dumps({'id': 2, 'ts': time.time(), 'pid': os.getpid(), 'pages': len([_x for _x in list(ctx.pages) if not _x.is_closed()])}))
                        os.replace(_hbt, '/tmp/prince_hb_1.json')
                    except Exception:
                        pass
                time.sleep(0.4)
                if not os.path.exists(BROWSER_CMD_FILE):
                    continue
                try:
                    with open(BROWSER_CMD_FILE, "r", encoding="utf-8") as f:
                        cmd = json.load(f)
                except Exception:
                    continue
                cid = cmd.get("id")
                if not cid or cid == last_cmd_id:
                    continue
                last_cmd_id = cid
                _ah_tid = cmd.get('target_id')
                if _ah_tid is not None and str(_ah_tid) != '1':
                    print(f'[IPC-BLOCK] expected=1 got={_ah_tid}', flush=True)
                    continue
                if cmd.get("action") == "hangup":
                    res = do_hangup(ctx, force=bool(cmd.get("force", False)))
                    res["id"] = cid
                    atomic_write_json(BROWSER_RES_FILE, res)
                    print(f"[browser_cmd] hangup -> {res}", flush=True)
                elif cmd.get("action") == "ui_mute":
                    res = _ui_mute_toggle(ctx, want=str(cmd.get("want", "status")))
                    res["id"] = cid
                    atomic_write_json(BROWSER_RES_FILE, res)
                    print(f"[browser_cmd] ui_mute -> {res}", flush=True)
                elif cmd.get("action") == "get_tabs":
                    res = _ah_get_tabs(ctx, fast=bool(cmd.get("fast", False)))
                    res["id"] = cid
                    atomic_write_json(BROWSER_RES_FILE, res)
                elif cmd.get("action") == "join_call":
                    res = do_join_call(ctx, thread_url=cmd.get("thread_url", ""), call_url=cmd.get("call_url", ""), search_name=cmd.get("search_name", ""), target_tid=str(cmd.get("target_tid", "")), allow_start_call=bool(cmd.get("allow_start_call", False)), switch_call=bool(cmd.get("switch_call", False)))
                    res["id"] = cid
                    atomic_write_json(BROWSER_RES_FILE, res)
                    print(f"[browser_cmd] join_call -> {res}", flush=True)
                elif cmd.get("action") == "leave_call":
                    res = do_leave_call_strict(ctx)
                    res["id"] = cid
                    atomic_write_json(BROWSER_RES_FILE, res)
                    print(f"[browser_cmd] leave_call -> {res}", flush=True)
                elif cmd.get("action") == "find_thread":
                    res = _ah_find_only(ctx, cmd.get("query", ""))
                    res["id"] = cid
                    atomic_write_json(BROWSER_RES_FILE, res)
                elif cmd.get("action") == "dump_dom":
                    res = _ah_dump_dom(ctx, nav_url=cmd.get("nav_url", ""), wait_sec=float(cmd.get("wait_sec", 5.0)))
                    res["id"] = cid
                    atomic_write_json(BROWSER_RES_FILE, res)
        except KeyboardInterrupt:
            pass
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def cli_hangup(force: bool = False) -> dict:
    if send_daemon({"cmd": "ping"}, timeout=28.0).get("ok"):
        send_daemon({"cmd": "stop"}, timeout=28.0)
    if not is_browser_running():
        # [AH-CLI-HU-FB-WIRED]
        _ah_fb = _ah_cli_hangup_fallback(force=True)
        if _ah_fb is not None:
            return _ah_fb
        return {"ok": False, "hung_up": False, "audio_stopped": True, "error": "Browser is not running"}

    req_id = f"hu_{int(time.time() * 1000)}_{os.getpid()}"
    atomic_write_json(
        BROWSER_CMD_FILE,
        {"id": req_id, "action": "hangup", "force": force, "ts": time.time()},
    )
    deadline = time.time() + 8.0
    while time.time() < deadline:
        time.sleep(0.2)
        if os.path.exists(BROWSER_RES_FILE):
            try:
                with open(BROWSER_RES_FILE, "r", encoding="utf-8") as f:
                    res = json.load(f)
                if res.get("id") == req_id:
                    res["audio_stopped"] = True
                    return res
            except Exception:
                pass
    return {
        "ok": False,
        "hung_up": False,
        "audio_stopped": True,
        "error": "Browser hangup timed out (button not detected)",
    }


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)

    action = sys.argv[1].lower()
    if action == "login":
        ensure_daemon()
        open_messenger_browser(os.environ.get("DISPLAY", ":101"))
        return

    if action == "daemon":
        run_daemon()
        return

    if action == "daemon-stop":
        print(json.dumps(send_daemon({"cmd": "shutdown"}, timeout=2.0)))
        return

    if action == "hangup":
        force = len(sys.argv) >= 3 and sys.argv[2].lower() in ("force", "hard", "-f")
        print(json.dumps(cli_hangup(force=force)))
        return

    if action == "status":
        res = send_daemon({"cmd": "status"}, timeout=1.0)
        if not res.get("ok"):
            st = load_state()
            res = {
                "ok": True,
                "running": False,
                "playing": False,
                "mainVol": st["mainVol"],
                "bgVol": st["bgVol"],
                "eco": st["eco"],
                "jam": st.get("jam", 1),
                "hasMain": os.path.exists(MAIN_RAW),
                "hasBg": os.path.exists(BG_RAW),
                "browserRunning": is_browser_running(),
                "engine": "stopped",
            }
        print(json.dumps(res))
        return

    if action == "stop":
        if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
            print(json.dumps(send_daemon({"cmd": "stop"}, timeout=2.0)))
        else:
            st = load_state()
            st["playing"] = False
            save_state(st)
            print(json.dumps({"ok": True, "playing": False, "running": False, **st}))
        return

    if action == "play":
        dres = ensure_daemon()
        if not dres.get("ok"):
            print(json.dumps(dres))
            sys.exit(1)
        if len(sys.argv) >= 3 and sys.argv[2] and not sys.argv[2].isdigit():
            src = os.path.abspath(sys.argv[2])
            if not os.path.exists(src):
                print(json.dumps({"ok": False, "error": f"File not found: {src}"}))
                sys.exit(1)
            if src != os.path.abspath(MAIN_RAW):
                if not convert_to_wav(src, MAIN_RAW):
                    print(json.dumps({"ok": False, "error": "ffmpeg failed to convert audio"}))
                    sys.exit(1)
                send_daemon({"cmd": "reload"}, timeout=3.0)
            if len(sys.argv) >= 4:
                try:
                    send_daemon({"cmd": "vol", "val": int(sys.argv[3])}, timeout=2.0)
                except ValueError:
                    pass
        elif len(sys.argv) >= 3 and sys.argv[2].isdigit():
            send_daemon({"cmd": "vol", "val": int(sys.argv[2])}, timeout=2.0)
        res = send_daemon({"cmd": "play"}, timeout=3.0)
        print(json.dumps(res))
        if not res.get("ok"):
            sys.exit(1)
        return

    if action in ("vol", "bgvol", "eco", "jam"):
        if len(sys.argv) < 3:
            print(json.dumps({"ok": False, "error": f"Missing value for {action}"}))
            sys.exit(1)
        try:
            val = int(sys.argv[2])
        except ValueError:
            print(json.dumps({"ok": False, "error": "Value must be a whole number"}))
            sys.exit(1)
        if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
            print(json.dumps(send_daemon({"cmd": action, "val": val}, timeout=2.0)))
        else:
            st = load_state()
            if action == "vol":
                st["mainVol"] = max(0, min(MAX_VOL, val))
            elif action == "bgvol":
                st["bgVol"] = max(0, min(MAX_VOL, val))
            else:
                if action == "jam":
                    st["jam"] = max(1, min(MAX_ECO, val))
                    if st["jam"] > 1:
                        st["eco"] = 1
                else:
                    st["eco"] = max(1, min(MAX_ECO, val))
                    if st["eco"] > 1:
                        st["jam"] = 1
            save_state(st)
            print(json.dumps({"ok": True, "running": False, **st}))
        return

    if action == "reload":
        if send_daemon({"cmd": "ping"}, timeout=0.5).get("ok"):
            print(json.dumps(send_daemon({"cmd": "reload"}, timeout=3.0)))
        else:
            print(json.dumps({"ok": True, "running": False, "reloaded": False}))
        return

    print(__doc__)


if __name__ == "__main__":
    main()
