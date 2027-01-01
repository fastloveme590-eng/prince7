const http = require("http");
const fs = require("fs");
const os = require("os");
const path = require("path");
const crypto = require("crypto");
const readline = require("readline");
const { execFile, spawn } = require("child_process");
const { attachWebSocket } = require("./ws_lite");

const PORT = Number(process.env.PORT || 8787);
const BASE_DIR = __dirname;
const PIN_FILE = path.join(BASE_DIR, "pin.txt");
const LABELS_FILE = path.join(BASE_DIR, "labels.json");
const UPLOAD_DIR = path.join(BASE_DIR, "uploads");
const LEGACY_CHAT_FILE = path.join(BASE_DIR, "chat_history.json");
const ADMIN_PROFILE_FILE = path.join(BASE_DIR, "admin_profile.json");
function loadAdminProfile() {
  try { return JSON.parse(fs.readFileSync(ADMIN_PROFILE_FILE, "utf8")); } catch { return { name: ADMIN_NAME, avatar: "" }; }
}
function saveAdminProfile(p) {
  try { fs.writeFileSync(ADMIN_PROFILE_FILE, JSON.stringify(p, null, 2), "utf8"); } catch {}
}
const REQS_FILE = path.join(BASE_DIR, "chat_requests.json");
let chatRequests = [];
try { chatRequests = JSON.parse(fs.readFileSync(REQS_FILE, "utf8")); } catch { chatRequests = []; }
function saveReqs() { try { fs.writeFileSync(REQS_FILE, JSON.stringify(chatRequests.slice(-100), null, 2), "utf8"); } catch {} }
function getReqLink() {
  const pub = loadPub();
  if (!pub.request_token) { pub.request_token = makeToken(6); savePub(pub); }
  return pub.request_token;
}
function reqPageHtml(tok) {
  return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1"><title>Live Chat Request</title>
<style>*{box-sizing:border-box}body{margin:0;min-height:100dvh;display:flex;align-items:center;justify-content:center;padding:18px;background:radial-gradient(circle at top,#1c2b45 0%,#080c14 68%);color:#e5e7eb;font-family:system-ui,-apple-system,sans-serif}
.card{width:100%;max-width:380px;background:#111827;border:1px solid rgba(148,163,184,.2);border-radius:20px;padding:24px;box-shadow:0 20px 55px rgba(0,0,0,.6)}
h2{margin:0 0 6px;font-size:20px;text-align:center;color:#fff}p{margin:0 0 16px;font-size:13px;color:#94a3b8;text-align:center;line-height:1.45}
input,textarea{width:100%;padding:12px 14px;margin-bottom:10px;border-radius:12px;border:1px solid #334155;background:#0b1120;color:#fff;font-size:14.5px;outline:none;font-family:inherit}
textarea{min-height:88px;resize:vertical}
button{width:100%;padding:12px;border:0;border-radius:12px;background:linear-gradient(135deg,#e2136e,#c2185b);color:#fff;font-weight:700;font-size:15px;cursor:pointer}
.wait{display:none;text-align:center}.pulse{width:64px;height:64px;border-radius:50%;background:rgba(226,19,110,.2);border:2px solid #e2136e;margin:0 auto 14px;display:flex;align-items:center;justify-content:center;font-size:26px;animation:pl 1.4s infinite}
@keyframes pl{0%,100%{transform:scale(1)}50%{transform:scale(1.1)}}
#err{color:#f87171;font-size:12px;margin-top:8px;text-align:center}</style></head><body>
<div class="card" id="formBox"><h2>Live Support Request</h2><p>Enter your real name & describe your issue to request a live chat with <b>IBNA SIYAM SIR -</b></p>
<input id="rName" placeholder="Your Real Name" maxlength="28">
<textarea id="rIssue" placeholder="Describe your problem / issue..." maxlength="300"></textarea>
<button onclick="sendReq()">Request Live Chat</button><div id="err"></div></div>
<div class="card wait" id="waitBox"><div class="pulse">⏳</div><h2 id="wTitle">Request Sent!</h2><p id="wSub">Waiting for admin approval... Please keep this page open.</p></div>
<script>
const TOK = ${JSON.stringify(tok)};
let pollI = null;
async function sendReq(){
  const name = document.getElementById('rName').value.trim();
  const issue = document.getElementById('rIssue').value.trim();
  const err = document.getElementById('err');
  if (name.length < 3) { err.textContent='Please enter your real name.'; return; }
  if (issue.length < 3) { err.textContent='Please describe your issue.'; return; }
  err.textContent='';
  const r = await fetch('/api/request/'+TOK+'/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,issue})});
  const d = await r.json();
  if (!d.ok) { err.textContent=d.error||'Failed'; return; }
  document.getElementById('formBox').style.display='none';
  document.getElementById('waitBox').style.display='block';
  pollI = setInterval(async()=>{
    try {
      const pr = await fetch('/api/request/'+TOK+'/status?id='+encodeURIComponent(d.id));
      const pd = await pr.json();
      if (pd.status==='approved' && pd.path) { clearInterval(pollI); localStorage.setItem('wr_g_prefill', JSON.stringify({name})); location.href = pd.path; }
      if (pd.status==='rejected') { clearInterval(pollI); document.getElementById('wTitle').textContent='Request Closed'; document.getElementById('wSub').textContent='Admin declined or closed this request. Please try again later.'; }
    } catch {}
  }, 1500);
}
</script></body></html>`;
}
const ROOMS_FILE = path.join(BASE_DIR, "rooms.json");
const MSGS_FILE = path.join(BASE_DIR, "room_messages.json");
const PUB_FILE = path.join(BASE_DIR, "public_links.json");
const WORKER_SCRIPT = path.join(BASE_DIR, "bot_worker.js");

const HTML = fs.readFileSync(path.join(BASE_DIR, "index.html"), "utf8");
const GUEST_HTML = fs.existsSync(path.join(BASE_DIR, "guest.html"))
  ? fs.readFileSync(path.join(BASE_DIR, "guest.html"), "utf8")
  : "<h3>Guest chat unavailable</h3>";

try { fs.mkdirSync(UPLOAD_DIR, { recursive: true }); } catch {}

let PIN = process.env.PIN || "";
if (!PIN && fs.existsSync(PIN_FILE)) PIN = fs.readFileSync(PIN_FILE, "utf8").trim();
if (!PIN) {
  PIN = String(Math.floor(100000 + Math.random() * 900000));
  fs.writeFileSync(PIN_FILE, PIN + "\n", "utf8");
}

const DEL_PASS = "duble?";
const RESET_ANS = "?";
const ADMIN_NAME = "IBNA SIYAM SIR - ";
const SIYAM_PASS_FILE = path.join(BASE_DIR, "siyam_pass.txt");
let SIYAM_PASS = process.env.SIYAM_PASS || "";
if (!SIYAM_PASS && fs.existsSync(SIYAM_PASS_FILE)) SIYAM_PASS = fs.readFileSync(SIYAM_PASS_FILE, "utf8").trim();
if (!SIYAM_PASS) {
  SIYAM_PASS = "duble?";
  fs.writeFileSync(SIYAM_PASS_FILE, SIYAM_PASS + "\n", "utf8");
}

// Per-user reaction toggle (1 reaction per user per message, stores name + email/ID)
function toggleReaction(m, userKey, emoji, userName, userEmail, userId) {
  if (!m.reactions || typeof m.reactions !== "object" || Array.isArray(m.reactions)) m.reactions = {};
  // Migrate any old { "❤️": 12 } numeric format cleanly
  for (const k of Object.keys(m.reactions)) {
    if (typeof m.reactions[k] === "number") delete m.reactions[k];
  }
  const existing = m.reactions[userKey];
  if (existing && existing.emoji === emoji) {
    delete m.reactions[userKey]; // clicking same emoji removes it
  } else {
    m.reactions[userKey] = { emoji, name: userName || "User", email: userEmail || "", id: userId || userKey };
  }
  return m.reactions;
}

// Real name validator (rejects fake/placeholder names)
const FAKE_NAMES = new Set(["test","testing","asdf","qwerty","abc","abcd","aaa","bbb","xxx","fake","guest","user","admin","bot","null","none","na","n/a","ok","hi","hello","name","demo","lol","idk","xyz","123","1234","12345","someone","anonymous","anon","no name","noname","hahaha"]);
function isValidRealName(name) {
  const n = String(name || "").trim();
  if (n.length < 3 || n.length > 32) return false;
  if (FAKE_NAMES.has(n.toLowerCase())) return false;
  if (/^\d+$/.test(n)) return false;
  if (/(.){3,}/i.test(n)) return false; // aaaa, xxxx
  const letters = (n.match(/[A-Za-zঀ-৿]/g) || []).length;
  if (letters < 3) return false;
  return true;
}
const MAX_MSGS_PER_ROOM = 300;
const GUEST_RATE = new Map();
const GUEST_BLOCKED_CMDS = new Set([
  "ds","dsrefresh","lv","gclv","callend","leave","join","gcjoin","calljoin",
  "mute","unmute","start","stop","restart","offbot","update","cmd","set",
  "autoheal","ah","aheal","rm","loadconfig","admin","adminonly","setrole",
  "wl","wlt","whitelistthread","whitelists","ban","kick","adduser",
  "getfbstate","backupdata","jsontosqlite","jsontomongodb","sendnoti",
  "callad","filteruser","spamkick"
]);

const BOTS = {
  prince: {
    name: "Prince7",
    dir: process.env.PRINCE_DIR || "/root/prince7",
    pm2: "p",
    ah: (process.env.PRINCE_DIR || "/root/prince7") + "/auto_heal.py",
    protected: [],
  },
  siyam: {
    name: "Siyam7",
    dir: process.env.SIYAM_DIR || "/root/Siyam7",
    pm2: "s",
    ah: (process.env.SIYAM_DIR || "/root/Siyam7") + "/auto_heal.py",
    protected: [],
  },
};

function makeToken(bytes = 6) { return crypto.randomBytes(bytes).toString("hex"); }
function readJson(fp, fallback) {
  try { if (fs.existsSync(fp)) return JSON.parse(fs.readFileSync(fp, "utf8")); } catch {}
  return fallback;
}
function writeJson(fp, obj) {
  try { fs.writeFileSync(fp, JSON.stringify(obj)); } catch {}
}

// Persistent labels, public bot links, rooms, and messages
function loadLabels() { return readJson(LABELS_FILE, { prince: {}, siyam: {} }); }
function saveLabels(obj) { writeJson(LABELS_FILE, obj); }

function loadPub() {
  const j = readJson(PUB_FILE, null);
  if (j && j.prince && j.siyam) return j;
  const init = {
    prince: { enabled: false, token: (j && j.prince && j.prince.token) || makeToken(), blockedIps: [], blockedIds: [] },
    siyam:  { enabled: false, token: (j && j.siyam  && j.siyam.token)  || makeToken(), blockedIps: [], blockedIds: [] },
  };
  writeJson(PUB_FILE, init);
  return init;
}
function savePub(p) { writeJson(PUB_FILE, p); }

let roomsStore = readJson(ROOMS_FILE, null);
if (!roomsStore || typeof roomsStore !== "object") {
  roomsStore = {
    main_prince: { id: "main_prince", type: "main", botKey: "prince", name: "Prince7 Main", open: true, createdAt: Date.now() },
    main_siyam:  { id: "main_siyam",  type: "main", botKey: "siyam",  name: "Siyam7 Main",  open: true, createdAt: Date.now() },
  };
  writeJson(ROOMS_FILE, roomsStore);
}
if (!roomsStore.main_prince) roomsStore.main_prince = { id: "main_prince", type: "main", botKey: "prince", name: "Prince7 Main", open: true, createdAt: Date.now() };
if (!roomsStore.main_siyam)  roomsStore.main_siyam  = { id: "main_siyam",  type: "main", botKey: "siyam",  name: "Siyam7 Main",  open: true, createdAt: Date.now() };

let msgsStore = readJson(MSGS_FILE, null);
if (!msgsStore || typeof msgsStore !== "object") {
  msgsStore = { main_prince: [], main_siyam: [] };
  // One-time migration from legacy chat_history.json so old admin messages stay intact!
  const legacy = readJson(LEGACY_CHAT_FILE, null);
  if (legacy) {
    if (Array.isArray(legacy.prince)) msgsStore.main_prince = legacy.prince;
    if (Array.isArray(legacy.siyam))  msgsStore.main_siyam  = legacy.siyam;
  }
  writeJson(MSGS_FILE, msgsStore);
}
function saveRooms() { writeJson(ROOMS_FILE, roomsStore); }
function saveMsgs() { writeJson(MSGS_FILE, msgsStore); }

function getRoomMsgs(roomId) {
  if (!Array.isArray(msgsStore[roomId])) msgsStore[roomId] = [];
  return msgsStore[roomId];
}
function addMsg(roomId, msg) {
  const list = getRoomMsgs(roomId);
  const entry = Object.assign({
    id: "m" + Date.now() + Math.random().toString(16).slice(2, 6),
    roomId,
    ts: Date.now(),
    reactions: {},
    pinned: false,
    seenByAdmin: msg.role === "admin" || msg.role === "bot",
    seenByGuest: msg.role === "user",
  }, msg);
  list.push(entry);
  if (list.length > MAX_MSGS_PER_ROOM) {
    // Keep pinned messages when trimming old ones
    const pinned = list.filter((x) => x.pinned);
    const unpinned = list.filter((x) => !x.pinned).slice(-(MAX_MSGS_PER_ROOM - pinned.length));
    msgsStore[roomId] = pinned.concat(unpinned).sort((a, b) => (a.ts || 0) - (b.ts || 0));
  }
  saveMsgs();
  broadcastRoom(roomId, { type: "msg", roomId, msg: entry });
  broadcastAdmin({ type: "room_activity", roomId, msg: entry });
  return entry;
}

// Auto-clean uploads older than 7 days (runs every 6 hours)
function cleanOldUploads() {
  try {
    const cutoff = Date.now() - 7 * 24 * 60 * 60 * 1000;
    const pinnedFiles = new Set();
    for (const arr of Object.values(msgsStore)) {
      for (const m of (arr || [])) {
        if (!m.pinned) continue;
        if (m.media && m.media.url) pinnedFiles.add(path.basename(m.media.url));
        if (Array.isArray(m.mediaList)) m.mediaList.forEach((it) => it && it.url && pinnedFiles.add(path.basename(it.url)));
      }
    }
    let removed = 0;
    for (const fn of fs.readdirSync(UPLOAD_DIR)) {
      if (pinnedFiles.has(fn)) continue;
      const fp = path.join(UPLOAD_DIR, fn);
      const st = fs.statSync(fp);
      if (st.isFile() && st.mtimeMs < cutoff) {
        fs.unlinkSync(fp);
        removed++;
      }
    }
    if (removed) console.log(`[WarRoom] Auto-cleaned ${removed} old upload(s)`);
  } catch {}
}
setTimeout(cleanOldUploads, 15000);
setInterval(cleanOldUploads, 6 * 60 * 60 * 1000).unref();

// VPS status helpers (unchanged from v1)
function runFile(cmd, args, timeout = 10000) {
  return new Promise((resolve) => {
    execFile(cmd, args, { timeout, maxBuffer: 2 * 1024 * 1024 }, (err, stdout, stderr) => {
      resolve({ ok: !err, out: (stdout || "").trim(), err: (stderr || (err && err.message) || "").trim() });
    });
  });
}
let prevCpu = null;
function getCpuPct() {
  const cpus = os.cpus();
  let idle = 0, total = 0;
  for (const c of cpus) { for (const k in c.times) total += c.times[k]; idle += c.times.idle; }
  let pct = 0;
  if (prevCpu) {
    const dt = total - prevCpu.total, di = idle - prevCpu.idle;
    if (dt > 0) pct = Math.round(((dt - di) / dt) * 1000) / 10;
  }
  prevCpu = { idle, total };
  return pct;
}
function getMemInfo() {
  try {
    const raw = fs.readFileSync("/proc/meminfo", "utf8");
    const get = (k) => { const m = raw.match(new RegExp(`^${k}:\\s+(\\d+)`, "m")); return m ? Math.round(Number(m[1]) / 1024) : 0; };
    const total = get("MemTotal"), avail = get("MemAvailable");
    const swapTotal = get("SwapTotal"), swapFree = get("SwapFree");
    return { total, used: Math.max(0, total - avail), avail, swapTotal, swapUsed: Math.max(0, swapTotal - swapFree) };
  } catch { return { total: 0, used: 0, avail: 0, swapTotal: 0, swapUsed: 0 }; }
}
function getId1Log() {
  try { const p = "/var/log/id1_mem.log"; if (!fs.existsSync(p)) return ""; const l = fs.readFileSync(p, "utf8").trim().split("\n"); return l[l.length - 1] || ""; } catch { return ""; }
}
function getHealLog() {
  try { const p = "/var/log/auto_heal.log"; if (!fs.existsSync(p)) return []; return fs.readFileSync(p, "utf8").trim().split("\n").slice(-10).reverse(); } catch { return []; }
}
async function getPm2Status() {
  const r = await runFile("pm2", ["jlist"], 5000);
  const res = { prince: { online: false, status: "offline", uptime: 0, memMb: 0 }, siyam: { online: false, status: "offline", uptime: 0, memMb: 0 } };
  if (!r.ok || !r.out) return res;
  try {
    const list = JSON.parse(r.out);
    for (const key of Object.keys(BOTS)) {
      const hit = list.find((x) => x.name === BOTS[key].pm2);
      if (hit) {
        const st = hit.pm2_env?.status || "unknown";
        res[key] = { online: st === "online", status: st, uptime: hit.pm2_env?.pm_uptime ? Math.max(0, Math.floor((Date.now() - hit.pm2_env.pm_uptime) / 1000)) : 0, memMb: hit.monit?.memory ? Math.round(hit.monit.memory / 1048576) : 0 };
      }
    }
  } catch {}
  return res;
}
async function getBotIds(botKey) {
  const cfg = BOTS[botKey];
  const labels = loadLabels();
  const out = {};
  for (let i = 1; i <= 5; i++) {
    out[i] = { id: i, label: (labels[botKey] && labels[botKey][i]) || `Account ${i}`, protected: cfg.protected.includes(i), running: false, in_call: false, rss_mb: 0, cpu_pct: 0, uptime_sec: 0, ipc_ok: false };
  }
  if (fs.existsSync(cfg.ah)) {
    const r = await runFile("python3", [cfg.ah, "--status"], 9000);
    if (r.ok && r.out) {
      try {
        const j = JSON.parse(r.out);
        if (j && j.bots) {
          for (const [k, v] of Object.entries(j.bots)) {
            const id = Number(k);
            if (out[id]) Object.assign(out[id], { running: !!v.running, in_call: !!v.in_call, rss_mb: v.rss_mb || 0, cpu_pct: v.cpu_pct || 0, uptime_sec: v.uptime_sec || 0, ipc_ok: !!v.ipc_ok });
          }
        }
      } catch {}
    }
  }
  return Object.values(out);
}

const _cache = { pm2: { prince: { status: "loading" }, siyam: { status: "loading" } }, ids: { prince: [], siyam: [] }, ts: { pm2: 0, prince: 0, siyam: 0 } };
const _busy = { pm2: false, prince: false, siyam: false };
async function _refreshPm2() { if (_busy.pm2) return; _busy.pm2 = true; try { _cache.pm2 = await getPm2Status(); _cache.ts.pm2 = Date.now(); } catch {} _busy.pm2 = false; }
async function _refreshIds(k) { if (_busy[k]) return; _busy[k] = true; try { _cache.ids[k] = await getBotIds(k); _cache.ts[k] = Date.now(); } catch {} _busy[k] = false; }
_refreshPm2(); _refreshIds("prince"); _refreshIds("siyam");
setInterval(_refreshPm2, 5000).unref();
setInterval(() => _refreshIds("prince"), 12000).unref();
setInterval(() => _refreshIds("siyam"), 15000).unref();

// Isolated GoatBot V2 workers
const _workers = {};
const _pending = new Map();
const _workerMeta = {
  prince: { ready: false, loaded: 0, aliases: 0, onChat: 0, errorCount: 0, errors: [] },
  siyam:  { ready: false, loaded: 0, aliases: 0, onChat: 0, errorCount: 0, errors: [] },
};
function startWorker(botKey) {
  if (_workers[botKey] && !_workers[botKey].killed) return _workers[botKey];
  const cfg = BOTS[botKey];
  const dbFile = path.join(BASE_DIR, `bot_db_${botKey}.json`);
  const ch = spawn(process.execPath, [WORKER_SCRIPT, botKey, cfg.dir, UPLOAD_DIR, dbFile], { stdio: ["pipe", "pipe", "pipe"] });
  _workers[botKey] = ch;
  _workerMeta[botKey].ready = false;

  const rl = readline.createInterface({ input: ch.stdout, crlfDelay: Infinity });
  rl.on("line", (line) => {
    const s = line.trim();
    if (!s) return;
    let ev;
    try { ev = JSON.parse(s); } catch { return; }
    if (ev.type === "ready") {
      _workerMeta[botKey] = { ready: true, loaded: ev.loaded || 0, aliases: ev.aliases || 0, onChat: ev.onChat || 0, errorCount: ev.errorCount || 0, errors: ev.errors || [] };
      console.log(`[WarRoom] ${botKey} worker ready: ${ev.loaded} cmds, ${ev.aliases} aliases (${ev.errorCount || 0} skipped)`);
      return;
    }
    if (ev.type === "bot_message") {
      if (!(ev.text && String(ev.text).trim()) && !ev.media && !(Array.isArray(ev.mediaList) && ev.mediaList.length)) return;
      const p = ev.reqId ? _pending.get(ev.reqId) : null;
      const targetRoom = (p && p.roomId) || ("main_" + botKey);
      const entry = addMsg(targetRoom, {
        id: ev.msgID || ("bm" + Date.now() + Math.random().toString(16).slice(2, 6)),
        role: "bot",
        text: ev.text || "",
        media: ev.media || null,
        mediaList: Array.isArray(ev.mediaList) && ev.mediaList.length > 1 ? ev.mediaList : undefined,
      });
      if (p) p.messages.push(entry);
      return;
    }
    if (ev.type === "bot_edit") {
      for (const [rid, arr] of Object.entries(msgsStore)) {
        const hit = arr.find((m) => m.id === ev.msgID);
        if (hit) { hit.text = ev.text || ""; hit.edited = true; saveMsgs(); broadcastRoom(rid, { type: "edit", roomId: rid, msgID: ev.msgID, text: hit.text }); break; }
      }
      return;
    }
    if (ev.type === "bot_unsend") {
      for (const [rid, arr] of Object.entries(msgsStore)) {
        const next = arr.filter((m) => m.id !== ev.msgID);
        if (next.length !== arr.length) { msgsStore[rid] = next; saveMsgs(); broadcastRoom(rid, { type: "del", roomId: rid, msgID: ev.msgID }); break; }
      }
      return;
    }
    if (ev.type === "bot_react") {
      for (const [rid, arr] of Object.entries(msgsStore)) {
        const hit = arr.find((m) => m.id === ev.msgID);
        if (hit) {
          const em = String(ev.emoji || "").trim();
          if (em) toggleReaction(hit, "bot:" + botKey, em, BOTS[botKey].name + " Bot", "", "BOT");
          saveMsgs();
          broadcastRoom(rid, { type: "react", roomId: rid, msgID: ev.msgID, reactions: hit.reactions });
          break;
        }
      }
      return;
    }
    if ((ev.type === "list_res" || ev.type === "done") && ev.reqId && _pending.has(ev.reqId)) {
      const p = _pending.get(ev.reqId);
      _pending.delete(ev.reqId);
      clearTimeout(p.timer);
      p.resolve(ev.type === "list_res" ? ev : { ok: true, sent: ev.sent || 0, messages: p.messages });
    }
  });
  ch.stderr.on("data", (d) => { const t = String(d).trim(); if (t) console.error(t); });
  ch.on("exit", (code) => {
    console.error(`[WarRoom] ${botKey} worker exited (${code}), restarting in 3s...`);
    _workers[botKey] = null;
    _workerMeta[botKey].ready = false;
    setTimeout(() => startWorker(botKey), 3000);
  });
  return ch;
}
function sendToWorker(botKey, payload, roomId, timeoutMs = 25000) {
  return new Promise((resolve) => {
    const ch = startWorker(botKey);
    if (!ch || !ch.stdin.writable) return resolve({ ok: false, error: "Worker unavailable", messages: [] });
    const reqId = "req" + Date.now() + Math.random().toString(16).slice(2, 6);
    const rec = { roomId, messages: [], resolve, timer: null };
    rec.timer = setTimeout(() => { if (_pending.has(reqId)) { _pending.delete(reqId); resolve({ ok: true, timeout: true, messages: rec.messages }); } }, timeoutMs);
    _pending.set(reqId, rec);
    try { ch.stdin.write(JSON.stringify(Object.assign({ reqId }, payload)) + "\n"); }
    catch (e) { _pending.delete(reqId); clearTimeout(rec.timer); resolve({ ok: false, error: e.message, messages: [] }); }
  });
}
startWorker("prince");
startWorker("siyam");

// WebSocket hub
let wsClients = new Set();
function getOnlineForRoom(roomId) {
  const seen = new Map();
  for (const c of wsClients) {
    if (c.meta && c.meta.roomId === roomId && !c.meta.ghost) {
      const k = c.meta.role === "admin" ? "admin" : (c.meta.guestId || c.meta.name || "guest");
      seen.set(k, { name: c.meta.name || (c.meta.role === "admin" ? ADMIN_NAME : "Guest"), role: c.meta.role, email: c.meta.email || "" });
    }
  }
  return Array.from(seen.values());
}
function broadcastRoom(roomId, payload) {
  for (const c of wsClients) {
    if (c.meta && c.meta.roomId === roomId) c.send(payload);
  }
}
function broadcastAdmin(payload) {
  for (const c of wsClients) {
    if (c.meta && c.meta.role === "admin") c.send(payload);
  }
}
function broadcastOnline(roomId) {
  broadcastRoom(roomId, { type: "online", roomId, users: getOnlineForRoom(roomId) });
  broadcastAdmin({ type: "online_summary", roomId, count: getOnlineForRoom(roomId).length });
}
function kickGuestFromWs(roomId, guestId) {
  for (const c of wsClients) {
    if (c.meta && c.meta.role === "guest" && (c.meta.roomId === roomId || (guestId && c.meta.guestId === guestId))) {
      c.send({ type: "kicked", msg: "You were removed by the owner." });
      c.close();
    }
  }
}
function closeRoomWs(roomId) {
  for (const c of wsClients) {
    if (c.meta && c.meta.role === "guest" && c.meta.roomId === roomId) {
      c.send({ type: "room_closed" });
      c.close();
    }
  }
}

// Helpers
function sendJson(res, code, data) {
  res.writeHead(code, { "Content-Type": "application/json; charset=utf-8" });
  res.end(JSON.stringify(data));
}
function readBody(req) {
  return new Promise((resolve) => {
    let d = "";
    req.on("data", (c) => { d += c; if (d.length > 100000) req.destroy(); });
    req.on("end", () => { try { resolve(JSON.parse(d || "{}")); } catch { resolve({}); } });
  });
}
function saveUploadStream(req, dest, maxBytes, cb) {
  const exp = parseInt(req.headers["content-length"] || "0", 10) || 0;
  if (exp > maxBytes) return cb(new Error("File too large (max 150MB)"));
  const ws = fs.createWriteStream(dest);
  let total = 0, done = false;
  const fail = (m) => { if (done) return; done = true; try { ws.destroy(); } catch {} try { fs.unlinkSync(dest); } catch {} cb(new Error(m)); };
  req.on("data", (d) => { if (done) return; total += d.length; if (total > maxBytes) { fail("File too large"); req.destroy(); return; } if (!ws.write(d)) req.pause(); });
  ws.on("drain", () => { if (!done) req.resume(); });
  ws.on("error", () => fail("Write error"));
  req.on("aborted", () => fail("Upload aborted"));
  req.on("error", () => fail("Upload error"));
  req.on("end", () => {
    if (done) return; done = true;
    ws.end(() => {
      if (total < 100) { try { fs.unlinkSync(dest); } catch {} return cb(new Error("Empty file")); }
      if (exp > 0 && total < exp) { try { fs.unlinkSync(dest); } catch {} return cb(new Error("Incomplete upload")); }
      cb(null, total);
    });
  });
}
function getIp(req) {
  return String(req.headers["x-forwarded-for"] || req.socket.remoteAddress || "anon").split(",")[0].trim();
}
function findPublicTarget(tok) {
  const pub = loadPub();
  for (const bk of ["prince", "siyam"]) {
    if (pub[bk].token === tok) return { kind: "bot", botKey: bk, cfg: pub[bk] };
  }
  for (const r of Object.values(roomsStore)) {
    if (r.type === "support" && r.token === tok) return { kind: "support", room: r };
  }
  return null;
}
function isGuestBlockedCmd(text) {
  const t = String(text || "").trim();
  if (!t.startsWith("!") && !t.startsWith("/")) return false;
  return GUEST_BLOCKED_CMDS.has((t.slice(1).trim().split(/\s+/)[0] || "").toLowerCase());
}
function isGuestBanned(room, ip, guestId) {
  if (room && room.type === "support") {
    if (Array.isArray(room.blockedIps) && room.blockedIps.includes(ip)) return true;
    if (guestId && Array.isArray(room.blockedIds) && room.blockedIds.includes(guestId)) return true;
    return false;
  }
  if (room && room.type === "guest") {
    if (room.blocked) return true;
    const pub = loadPub();
    const cfg = pub[room.botKey];
    if (cfg && Array.isArray(cfg.blockedIps) && cfg.blockedIps.includes(ip)) return true;
    if (guestId && cfg && Array.isArray(cfg.blockedIds) && cfg.blockedIds.includes(guestId)) return true;
  }
  return false;
}
function closedPageHtml(msg = "This link has been closed by the owner.") {
  return `<!DOCTYPE html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head><body style="margin:0;background:#090d14;color:#e5e7eb;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;text-align:center;padding:20px"><div style="background:#111726;border:1px solid #263044;border-radius:16px;padding:24px;max-width:320px"><h2 style="margin:0 0 8px">Chat Closed</h2><p style="margin:0;color:#94a3b8;font-size:13px">${msg}</p></div></body></html>`;
}
function escHtml(t) {
  return String(t || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function buildPdfTranscriptHtml(room, msgs) {
  const rows = (msgs || []).map((m) => {
    const dt = new Date(m.ts || Date.now()).toLocaleString();
    const isRight = (m.role === "admin");
    const who = m.role === "admin" ? ADMIN_NAME : (m.role === "bot" ? "Bot" : (m.sender || "Guest"));
    const em = m.email ? ` <span class="em">(${escHtml(m.email)})</span>` : "";
    const mediaHtml = m.media
      ? (m.media.kind === "image"
          ? `<img class="img" src="${escHtml(m.media.url)}">`
          : `<div class="med">[${escHtml(m.media.kind || "file")}: ${escHtml(m.media.name || m.media.url)}]</div>`)
      : "";
    let rcHtml = "";
    if (m.reactions && typeof m.reactions === "object" && !Array.isArray(m.reactions)) {
      const entries = Object.values(m.reactions).filter((x) => x && typeof x === "object" && x.emoji);
      if (entries.length) {
        rcHtml = `<div class="rc">` + entries.map((x) => `${escHtml(x.emoji)} ${escHtml(x.name)}`).join(" • ") + `</div>`;
      }
    }
    const rp = m.replyTo ? `<div class="rp">↩ ${escHtml(m.replyTo.text || "Media")}</div>` : "";
    return `<div class="row ${isRight ? "right" : "left"}">
      <div class="who">${escHtml(who)}${em}</div>
      <div class="bub ${m.role}">${rp}${m.text ? escHtml(m.text) : ""}${mediaHtml}</div>
      ${rcHtml}
      <div class="tm">${escHtml(dt)}</div>
    </div>`;
  }).join("\n");
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><title>${escHtml(room.name)} - Chat PDF</title>
<style>
  *{-webkit-print-color-adjust:exact!important;print-color-adjust:exact!important;box-sizing:border-box}
  body{margin:0;background:#090d14;color:#e5e7eb;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:20px}
  .wrap{max-width:740px;margin:0 auto;background:#0d111a;border:1px solid #263044;border-radius:16px;overflow:hidden}
  .top{display:flex;justify-content:space-between;align-items:center;padding:16px 20px;background:linear-gradient(90deg,#181f30,#121826);border-bottom:1px solid #263044}
  .top h1{margin:0;font-size:18px;color:#fff}.top p{margin:4px 0 0;color:#93c5fd;font-size:11px}
  .pbtn{background:#2563eb;color:#fff;border:0;border-radius:8px;padding:8px 16px;font-size:13px;font-weight:700;cursor:pointer}
  .chat{padding:16px;display:flex;flex-direction:column;gap:10px}
  .row{display:flex;flex-direction:column;max-width:82%;page-break-inside:avoid}
  .row.right{align-self:flex-end;align-items:flex-end}.row.left{align-self:flex-start;align-items:flex-start}
  .who{font-size:10px;color:#93c5fd;margin:0 4px 2px;font-weight:700}.em{color:#64748b;font-weight:400}
  .bub{padding:9px 13px;border-radius:16px;font-size:13px;line-height:1.45;white-space:pre-wrap;word-break:break-word}
  .bub.admin{background:linear-gradient(135deg,#0f766e,#0284c7);color:#fff;border-bottom-right-radius:4px}
  .bub.user{background:#1e293b;color:#f1f5f9;border:1px solid #334155;border-bottom-left-radius:4px}
  .bub.bot{background:#1f2937;color:#e5e7eb;border-bottom-left-radius:4px}
  .rp{font-size:10px;color:#cbd5e1;background:rgba(255,255,255,.1);padding:3px 7px;border-left:2px solid #60a5fa;border-radius:4px;margin-bottom:4px}
  .img{max-width:220px;border-radius:10px;display:block;margin-top:6px}
  .med{font-size:11px;color:#93c5fd;margin-top:4px}.rc{font-size:10px;color:#fde68a;margin-top:3px}.tm{font-size:9px;color:#64748b;margin-top:2px}
  @media print{.pbtn{display:none}body{padding:0}.wrap{border:0;border-radius:0;max-width:100%}}
</style></head><body>
<div class="wrap">
  <div class="top"><div><h1>${escHtml(room.name)}</h1><p>Exported by ${escHtml(ADMIN_NAME)} • ${escHtml(new Date().toLocaleString())} • ${(msgs || []).length} messages</p></div><button class="pbtn" onclick="window.print()">Save PDF</button></div>
  <div class="chat">${rows || "<p style='color:#64748b'>No messages.</p>"}</div>
</div>
<script>setTimeout(()=>window.print(),450);</script>
</body></html>`;
}

// HTTP Server
const server = http.createServer(async (req, res) => {
  const u = new URL(req.url, "http://localhost");
  const ip = getIp(req);

  if (u.pathname === "/" && req.method === "GET") {
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    return res.end(HTML);
  }
  if (u.pathname.startsWith("/uploads/") && req.method === "GET") {
    const fn = path.basename(decodeURIComponent(u.pathname.slice(9)));
    const fp = path.join(UPLOAD_DIR, fn);
    if (!fs.existsSync(fp)) { res.writeHead(404); return res.end("Not found"); }
    const ext = fn.split(".").pop().toLowerCase();
    const types = { mp4:"video/mp4", webm:"video/webm", mov:"video/quicktime", mkv:"video/x-matroska", mp3:"audio/mpeg", m4a:"audio/mp4", ogg:"audio/ogg", wav:"audio/wav", jpg:"image/jpeg", jpeg:"image/jpeg", png:"image/png", gif:"image/gif", webp:"image/webp" };
    const ct = types[ext] || "application/octet-stream";
    const total = fs.statSync(fp).size;
    const range = req.headers.range;
    if (range) {
      const m = range.match(/bytes=(\d*)-(\d*)/);
      const start = m && m[1] ? parseInt(m[1], 10) : 0;
      const end = m && m[2] ? Math.min(parseInt(m[2], 10), total - 1) : total - 1;
      res.writeHead(206, { "Content-Range": `bytes ${start}-${end}/${total}`, "Accept-Ranges": "bytes", "Content-Length": end - start + 1, "Content-Type": ct });
      return fs.createReadStream(fp, { start, end }).pipe(res);
    }
    res.writeHead(200, { "Content-Length": total, "Accept-Ranges": "bytes", "Content-Type": ct });
    return fs.createReadStream(fp).pipe(res);
  }

  // bKash-style Permanent Live Chat Request Link
  if (u.pathname.startsWith("/request/") && req.method === "GET") {
    const tok = u.pathname.split("/").filter(Boolean)[1] || "";
    if (tok !== getReqLink()) { res.writeHead(403, { "Content-Type": "text/html; charset=utf-8" }); return res.end(closedPageHtml("This request link has been reset or is invalid.")); }
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    return res.end(reqPageHtml(tok));
  }
  if (u.pathname.startsWith("/api/request/")) {
    const parts = u.pathname.slice(13).split("/");
    const tok = (parts[0] || "").trim();
    const sub = parts[1] || "";
    if (tok !== getReqLink()) return sendJson(res, 403, { ok: false, error: "Invalid link" });
    if (sub === "submit" && req.method === "POST") {
      const body = await readBody(req);
      const name = String(body.name || "").trim().slice(0, 28);
      const issue = String(body.issue || "").trim().slice(0, 300);
      if (!isValidRealName(name)) return sendJson(res, 400, { ok: false, error: "Please enter your real full name." });
      if (issue.length < 3) return sendJson(res, 400, { ok: false, error: "Please describe your issue." });
      const rec = { id: "rq_" + makeToken(4), name, issue, ip, status: "pending", ts: Date.now(), path: "" };
      chatRequests.push(rec); saveReqs();
        try {
          const ncPath = path.join(BASE_DIR, "notify_config.json");
          if (fs.existsSync(ncPath)) {
            const nc = JSON.parse(fs.readFileSync(ncPath, "utf8"));
            const msgTxt = `New Live Chat Request\nName: ${rec.name}\nIssue: ${rec.issue}`;
            if (nc.callmebot_phone && nc.callmebot_apikey) {
              const https = require("https");
              const u2 = `https://api.callmebot.com/whatsapp.php?phone=${encodeURIComponent(nc.callmebot_phone)}&text=${encodeURIComponent(msgTxt)}&apikey=${encodeURIComponent(nc.callmebot_apikey)}`;
              https.get(u2, r => r.resume()).on("error", () => {});
            }
            if (nc.webhook_url) {
              const mod = nc.webhook_url.startsWith("https") ? require("https") : require("http");
              const pl = JSON.stringify({ content: msgTxt, text: msgTxt, name: rec.name, issue: rec.issue });
              const rq = mod.request(nc.webhook_url, { method: "POST", headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(pl) } }, r => r.resume());
              rq.on("error", () => {}); rq.write(pl); rq.end();
            }
          }
        } catch {}
      broadcastAdmin({ type: "requests_changed", req: rec });
      return sendJson(res, 200, { ok: true, id: rec.id });
    }
    if (sub === "status" && req.method === "GET") {
      const id = String(u.searchParams.get("id") || "");
      const rec = chatRequests.find(x => x.id === id);
      if (!rec) return sendJson(res, 404, { ok: false, status: "rejected" });
      return sendJson(res, 200, { ok: true, status: rec.status, path: rec.path || "" });
    }
    return sendJson(res, 404, { ok: false });
  }
  // Public Guest / Support entry page
  if ((u.pathname.startsWith("/guest/") || u.pathname.startsWith("/support/")) && req.method === "GET") {
    const tok = u.pathname.split("/").filter(Boolean)[1] || "";
    const hit = findPublicTarget(tok);
    if (!hit) { res.writeHead(403, { "Content-Type": "text/html; charset=utf-8" }); return res.end(closedPageHtml()); }
    if (hit.kind === "bot" && !hit.cfg.enabled) { res.writeHead(403, { "Content-Type": "text/html; charset=utf-8" }); return res.end(closedPageHtml("This public link is currently OFF.")); }
    if (hit.kind === "support" && !hit.room.open) { res.writeHead(403, { "Content-Type": "text/html; charset=utf-8" }); return res.end(closedPageHtml("This support room is currently closed.")); }
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    return res.end(GUEST_HTML);
  }

  // Public Guest API
  if (u.pathname.startsWith("/api/guest/")) {
    const parts = u.pathname.slice(11).split("/");
    const tok = (parts[0] || "").trim();
    const sub = parts[1] || "";
    const hit = findPublicTarget(tok);
    if (!hit) return sendJson(res, 403, { ok: false, closed: true, error: "Link closed" });
    if (hit.kind === "bot" && !hit.cfg.enabled) return sendJson(res, 403, { ok: false, closed: true, error: "Public link is OFF" });
    if (hit.kind === "support" && !hit.room.open) return sendJson(res, 403, { ok: false, closed: true, error: "Support room is closed" });

    if (sub === "avatar" && req.method === "POST") {
      const gid = String(u.searchParams.get("guestId") || "").trim();
      const orig = String(u.searchParams.get("file") || "av.jpg");
      const ext = (orig.match(/\.(png|jpe?g|webp|gif)$/i) || [".jpg"])[0].toLowerCase();
      const fn = "av_" + Date.now() + makeToken(3) + ext;
      const fp = path.join(UPLOAD_DIR, fn);
      const chunks = []; let total = 0;
      req.on("data", (c) => { total += c.length; if (total <= 5 * 1024 * 1024) chunks.push(c); });
      req.on("end", () => {
        if (!chunks.length) return sendJson(res, 400, { ok: false, error: "Empty image" });
        fs.writeFileSync(fp, Buffer.concat(chunks));
        const url = "/uploads/" + fn;
        for (const rm of Object.values(roomsStore)) {
          if (rm.guestId === gid || (hit.room && rm.id === hit.room.id)) {
            rm.guestAvatars = rm.guestAvatars || {};
            rm.guestAvatars[gid] = url;
            if (rm.guestId === gid) rm.avatar = url;
          }
        }
        saveRooms();
        broadcastAdmin({ type: "rooms_changed" });
        return sendJson(res, 200, { ok: true, url });
      });
      return;
    }
    if (sub === "join" && req.method === "POST") {
      const body = await readBody(req);
      const name = String(body.name || "").trim().slice(0, 28);
      const email = String(body.email || "").trim().slice(0, 80);
      const prevGuestId = String(body.guestId || "").trim();
      if (!isValidRealName(name)) return sendJson(res, 400, { ok: false, error: "Please enter your real full name (no fake/short names)." });
      const guestId = prevGuestId && /^[a-z0-9_]{6,32}$/i.test(prevGuestId) ? prevGuestId : ("g_" + makeToken(5));

      if (hit.kind === "bot") {
        if ((hit.cfg.blockedIps || []).includes(ip) || (hit.cfg.blockedIds || []).includes(guestId)) {
          return sendJson(res, 403, { ok: false, blocked: true, error: "You are blocked from this chat." });
        }
        const roomId = `guest_${hit.botKey}_${guestId}`;
        if (!roomsStore[roomId]) {
          roomsStore[roomId] = {
            id: roomId,
            type: "guest",
            botKey: hit.botKey,
            guestId,
            guestIp: ip,
            name,
            email,
            open: true,
            blocked: false,
            sessionEpoch: 1,
            createdAt: Date.now(),
          };
        } else {
          roomsStore[roomId].name = name;
          roomsStore[roomId].email = email;
          roomsStore[roomId].guestIp = ip;
          roomsStore[roomId].open = true;
        }
        saveRooms();
        broadcastAdmin({ type: "rooms_changed" });
        return sendJson(res, 200, {
          ok: true,
          kind: "bot",
          botKey: hit.botKey,
          roomId,
          roomName: BOTS[hit.botKey].name + " Chat",
          guestId,
          sessionEpoch: roomsStore[roomId].sessionEpoch || 1,
          messages: getRoomMsgs(roomId),
          online: getOnlineForRoom(roomId),
          adminAvatar: loadAdminProfile().avatar || "",
          guestAvatars: (roomsStore[roomId] && roomsStore[roomId].guestAvatars) || {},
        });
      } else {
        const room = hit.room;
        if (isGuestBanned(room, ip, guestId)) {
          return sendJson(res, 403, { ok: false, blocked: true, error: "You are blocked from this room." });
        }
        return sendJson(res, 200, {
          ok: true,
          kind: "support",
          roomId: room.id,
          roomName: room.name,
          guestId,
          sessionEpoch: room.sessionEpoch || 1,
          messages: getRoomMsgs(room.id),
          online: getOnlineForRoom(room.id),
          adminAvatar: loadAdminProfile().avatar || "",
          guestAvatars: room.guestAvatars || {},
        });
      }
    }

    if (sub === "upload" && req.method === "POST") {
      const roomId = String(u.searchParams.get("roomId") || "");
      const guestId = String(u.searchParams.get("guestId") || "");
      const name = String(u.searchParams.get("name") || "Guest").slice(0, 28);
      const email = String(u.searchParams.get("email") || "").slice(0, 80);
      const room = roomsStore[roomId];
      if (!room || !room.open) return sendJson(res, 403, { ok: false, error: "Room closed" });
      if (isGuestBanned(room, ip, guestId)) return sendJson(res, 403, { ok: false, error: "Blocked" });
      const orig = String(u.searchParams.get("file") || "voice.webm");
      const ext = (orig.match(/\.[a-zA-Z0-9]{1,5}$/) || [".webm"])[0].toLowerCase();
      const fn = "gv" + Date.now() + makeToken(3) + ext;
      const fp = path.join(UPLOAD_DIR, fn);
      return saveUploadStream(req, fp, 50 * 1024 * 1024, (err, sz) => {
        if (err) return sendJson(res, 400, { ok: false, error: err.message });
        const kind = /png|jpg|jpeg|gif|webp/i.test(ext) ? "image" : (/mp4|mov|mkv/i.test(ext) && !/voice/i.test(orig) ? "video" : "audio");
        const media = { url: "/uploads/" + fn, name: orig.slice(0, 60), kind, sizeKB: Math.round(sz / 1024) };
        const msg = addMsg(roomId, { role: "user", sender: name, email, avatar: String((room.guestAvatars && room.guestAvatars[guestId]) || "").slice(0, 200), guestId, text: "", media });
        return sendJson(res, 200, { ok: true, msg, media });
      });
    }

    if (sub === "send" && req.method === "POST") {
      const rateKey = ip;
      const now = Date.now();
      if (GUEST_RATE.has(rateKey) && now - GUEST_RATE.get(rateKey) < 1500) {
        return sendJson(res, 429, { ok: false, error: "Slow down a bit!" });
      }
      GUEST_RATE.set(rateKey, now);
      const body = await readBody(req);
      const roomId = String(body.roomId || "");
      const guestId = String(body.guestId || "");
      const name = String(body.name || "").trim().slice(0, 28);
      const email = String(body.email || "").trim().slice(0, 80);
      const text = String(body.text || "").trim().slice(0, 800);
      const replyTo = body.replyTo || null;
      const room = roomsStore[roomId];
      if (!room || !room.open) return sendJson(res, 403, { ok: false, closed: true, error: "Room closed" });
      if (hit.kind === "bot" && (room.type !== "guest" || room.botKey !== hit.botKey || room.guestId !== guestId)) {
        return sendJson(res, 403, { ok: false, error: "Access denied" });
      }
      if (hit.kind === "support" && room.id !== hit.room.id) {
        return sendJson(res, 403, { ok: false, error: "Access denied" });
      }
      if (isGuestBanned(room, ip, guestId)) return sendJson(res, 403, { ok: false, blocked: true, error: "Blocked" });
      if (!name || !text) return sendJson(res, 400, { ok: false, error: "Name and message required" });

      const userMsg = addMsg(roomId, { role: "user", sender: name, email, guestId, text, replyTo });
      if (hit.kind === "bot") {
        if (isGuestBlockedCmd(text)) {
          addMsg(roomId, { role: "bot", text: "⛔ Control command blocked in Public Chat." });
        } else {
          sendToWorker(hit.botKey, { type: "cmd", text, media: null, replyTo, userMsgId: userMsg.id }, roomId, 25000);
        }
      }
      return sendJson(res, 200, { ok: true, msg: userMsg });
    }

    if (sub === "react" && req.method === "POST") {
      const body = await readBody(req);
      const roomId = String(body.roomId || "");
      const msgID = String(body.msgID || "");
      const emoji = String(body.emoji || "").slice(0, 12);
      const guestId = String(body.guestId || ip);
      const gName = String(body.name || "Guest").slice(0, 28);
      const gEmail = String(body.email || "").slice(0, 80);
      const list = getRoomMsgs(roomId);
      const m = list.find((x) => x.id === msgID);
      if (!m || !emoji) return sendJson(res, 404, { ok: false });
      toggleReaction(m, "guest:" + guestId, emoji, gName, gEmail, guestId);
      saveMsgs();
      broadcastRoom(roomId, { type: "react", roomId, msgID, reactions: m.reactions });
      return sendJson(res, 200, { ok: true, reactions: m.reactions });
    }
    return sendJson(res, 404, { ok: false, error: "Not found" });
  }

  // Forgot PIN reset
  if (u.pathname === "/api/reset-pin" && req.method === "POST") {
    const body = await readBody(req);
    if (String(body.answer || "").trim() !== RESET_ANS) return sendJson(res, 403, { ok: false, error: "Wrong answer!" });
    const np = String(body.new_pin || "").trim();
    if (np.length < 3) return sendJson(res, 400, { ok: false, error: "Password too short" });
    fs.writeFileSync(PIN_FILE, np);
    PIN = np;
    return sendJson(res, 200, { ok: true });
  }

  // Admin PIN-protected API
  if (u.pathname.startsWith("/api/")) {
    const pin = req.headers["x-pin"] || u.searchParams.get("pin") || "";
    if (String(pin).trim() !== PIN) return sendJson(res, 403, { ok: false, error: "Invalid PIN" });

    if (u.pathname === "/api/status" && req.method === "GET") {
      const botKey = u.searchParams.get("bot") === "siyam" ? "siyam" : "prince";
      const labels = loadLabels();
      const ids = (_cache.ids[botKey] || []).map((x) => ({ ...x, label: (labels[botKey] && labels[botKey][x.id]) || x.label }));
      return sendJson(res, 200, {
        ok: true,
        vps: { cpu_pct: getCpuPct(), load: os.loadavg().map((n) => Math.round(n * 100) / 100), cores: os.cpus().length, uptime_sec: Math.floor(os.uptime()), mem: getMemInfo(), id1_log: getId1Log() },
        pm2: _cache.pm2,
        bot: botKey,
        ids,
        heal_log: getHealLog(),
        runner: _workerMeta,
      });
    }

    if (u.pathname === "/api/label" && req.method === "POST") {
      const body = await readBody(req);
      const botKey = body.bot === "siyam" ? "siyam" : "prince";
      const id = String(Number(body.id));
      const label = String(body.label || "").trim().slice(0, 32);
      if (!["1","2","3","4","5"].includes(id)) return sendJson(res, 400, { ok: false, error: "Bad ID" });
      const labels = loadLabels();
      if (!labels[botKey]) labels[botKey] = {};
      labels[botKey][id] = label || `Account ${id}`;
      saveLabels(labels);
      return sendJson(res, 200, { ok: true, label: labels[botKey][id] });
    }

    if (u.pathname === "/api/action" && req.method === "POST") {
      const body = await readBody(req);
      const botKey = body.bot === "siyam" ? "siyam" : "prince";
      const cfg = BOTS[botKey];
      const action = String(body.action || "");
      const id = Number(body.id);
      if (action === "bot_start") { const r = await runFile("pm2", ["start", cfg.pm2], 15000); return sendJson(res, 200, { ok: r.ok, msg: r.ok ? `${cfg.name} Started` : (r.err || r.out) }); }
      if (action === "bot_restart") { const r = await runFile("pm2", ["restart", cfg.pm2], 15000); return sendJson(res, 200, { ok: r.ok, msg: r.ok ? `${cfg.name} Restarted` : (r.err || r.out) }); }
      if (action === "bot_stop") { const r = await runFile("pm2", ["stop", cfg.pm2], 15000); return sendJson(res, 200, { ok: r.ok, msg: r.ok ? `${cfg.name} Stopped` : (r.err || r.out) }); }
      if (![1,2,3,4,5].includes(id)) return sendJson(res, 400, { ok: false, error: "Invalid ID" });
      if (action === "mute" || action === "unmute") { const r = await runFile("python3", ["/usr/local/bin/ui_mute.py", botKey, action, String(id)], 15000); return sendJson(res, 200, { ok: r.ok, msg: r.out || r.err || "Done" }); }
      if (action === "refresh") {
        if (!fs.existsSync(cfg.ah)) return sendJson(res, 400, { ok: false, error: "auto_heal.py not found" });
        const ch = spawn("python3", [cfg.ah, "--force-id", String(id)], { detached: true, stdio: "ignore" }); ch.unref();
        return sendJson(res, 200, { ok: true, msg: `ID ${id} refreshing in background (~45s)...` });
      }
      if (action === "leave") {
        if (!fs.existsSync(cfg.ah)) return sendJson(res, 400, { ok: false, error: "auto_heal.py not found" });
        const r = await runFile("python3", [cfg.ah, "--leave-id", String(id)], 25000);
        return sendJson(res, 200, { ok: r.ok, msg: r.out || r.err || "Leave sent" });
      }
      if (action === "join") {
        const target = String(body.target || "").trim();
        if (!target) return sendJson(res, 400, { ok: false, error: "Enter GC name or TID" });
        if (!fs.existsSync(cfg.ah)) return sendJson(res, 400, { ok: false, error: "auto_heal.py not found" });
        const ch = spawn("python3", [cfg.ah, "--join-id", String(id), "--target", target], { detached: true, stdio: "ignore" }); ch.unref();
        return sendJson(res, 200, { ok: true, msg: `ID ${id} joining "${target}"...` });
      }
      return sendJson(res, 400, { ok: false, error: "Unknown action" });
    }

    // Rooms management
    if (u.pathname === "/api/rooms/list" && req.method === "GET") {
      const list = Object.values(roomsStore).map((r) => {
        const msgs = getRoomMsgs(r.id);
        const last = msgs.length ? msgs[msgs.length - 1] : null;
        return Object.assign({}, r, {
          count: msgs.length,
          unread: msgs.filter((m) => m.role === "user" && !m.seenByAdmin).length,
          online: getOnlineForRoom(r.id).length,
          lastText: last ? (last.text || (last.media ? `[${last.media.kind}]` : "")) : "",
          lastTs: last ? last.ts : r.createdAt || 0,
        });
      }).sort((a, b) => (a.type === "main" ? -1 : 0) - (b.type === "main" ? -1 : 0) || (b.lastTs - a.lastTs));
      return sendJson(res, 200, { ok: true, rooms: list, publicLinks: loadPub(), meta: _workerMeta });
    }
    if (u.pathname === "/api/rooms/create" && req.method === "POST") {
      const body = await readBody(req);
      const name = String(body.name || "").trim().slice(0, 40) || "Live Support";
      const id = "sup_" + makeToken(4);
      const token = makeToken(6);
      roomsStore[id] = { id, type: "support", name, token, open: true, sessionEpoch: 1, blockedIps: [], blockedIds: [], createdAt: Date.now() };
      msgsStore[id] = [];
      saveRooms(); saveMsgs();
      broadcastAdmin({ type: "rooms_changed" });
      return sendJson(res, 200, { ok: true, room: roomsStore[id], path: "/support/" + token });
    }
    if (u.pathname === "/api/rooms/toggle" && req.method === "POST") {
      const body = await readBody(req);
      const r = roomsStore[String(body.roomId || "")];
      if (!r || r.type === "main") return sendJson(res, 404, { ok: false, error: "Room not found" });
      r.open = !!body.open;
      if (!r.open) {
        r.sessionEpoch = (r.sessionEpoch || 1) + 1; // force re-enter name when reopened!
        closeRoomWs(r.id);
      }
      saveRooms();
      broadcastAdmin({ type: "rooms_changed" });
      return sendJson(res, 200, { ok: true, room: r });
    }
    if (u.pathname === "/api/rooms/delete" && req.method === "POST") {
      const body = await readBody(req);
      const rid = String(body.roomId || "");
      const r = roomsStore[rid];
      if (!r || r.type === "main") return sendJson(res, 400, { ok: false, error: "Cannot delete main room" });
      closeRoomWs(rid);
      delete roomsStore[rid];
      delete msgsStore[rid];
      saveRooms(); saveMsgs();
      broadcastAdmin({ type: "rooms_changed" });
      return sendJson(res, 200, { ok: true });
    }
    if (u.pathname === "/api/rooms/kick" && req.method === "POST") {
      const body = await readBody(req);
      const rid = String(body.roomId || "");
      const r = roomsStore[rid];
      if (!r || r.type === "main") return sendJson(res, 400, { ok: false });
      const guestId = String(body.guestId || "");
      const blockIp = String(body.ip || "");
      if (r.type === "guest") {
        r.blocked = true;
        r.open = false;
        const pub = loadPub();
        if (pub[r.botKey]) {
          if (r.guestIp && !pub[r.botKey].blockedIps.includes(r.guestIp)) pub[r.botKey].blockedIps.push(r.guestIp);
          if (r.guestId && !pub[r.botKey].blockedIds.includes(r.guestId)) pub[r.botKey].blockedIds.push(r.guestId);
          savePub(pub);
        }
        saveRooms();
        kickGuestFromWs(rid, r.guestId);
      } else {
        if (!Array.isArray(r.blockedIps)) r.blockedIps = [];
        if (!Array.isArray(r.blockedIds)) r.blockedIds = [];
        if (blockIp && !r.blockedIps.includes(blockIp)) r.blockedIps.push(blockIp);
        if (guestId && !r.blockedIds.includes(guestId)) r.blockedIds.push(guestId);
        saveRooms();
        kickGuestFromWs(rid, guestId);
      }
      broadcastAdmin({ type: "rooms_changed" });
      return sendJson(res, 200, { ok: true });
    }
    if (u.pathname === "/api/rooms/messages" && req.method === "GET") {
      const rid = String(u.searchParams.get("roomId") || "main_prince");
      const ghost = u.searchParams.get("ghost") === "1";
      const msgs = getRoomMsgs(rid);
      if (!ghost) {
        let changed = false;
        for (const m of msgs) {
          if (m.role === "user" && !m.seenByAdmin) { m.seenByAdmin = true; changed = true; }
        }
        if (changed) { saveMsgs(); broadcastRoom(rid, { type: "seen", roomId: rid, by: "admin" }); }
      }
      return sendJson(res, 200, { ok: true, room: roomsStore[rid] || null, messages: msgs, online: getOnlineForRoom(rid) });
    }
    if (u.pathname === "/api/rooms/pdf" && req.method === "GET") {
      const rid = String(u.searchParams.get("roomId") || "main_prince");
      const room = roomsStore[rid] || { id: rid, name: rid };
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
      return res.end(buildPdfTranscriptHtml(room, getRoomMsgs(rid)));
    }

    // Message actions (send, delete single, pin, react, upload)
    if (u.pathname === "/api/chat/list" && req.method === "GET") {
      const bk = u.searchParams.get("bot") === "siyam" ? "siyam" : "prince";
      const rid = u.searchParams.get("roomId") || ("main_" + bk);
      return sendJson(res, 200, { ok: true, bot: bk, roomId: rid, messages: getRoomMsgs(rid), meta: _workerMeta[bk] });
    }
    if (u.pathname === "/api/chat/send" && req.method === "POST") {
      const body = await readBody(req);
      const bk = body.bot === "siyam" ? "siyam" : "prince";
      const rid = String(body.roomId || ("main_" + bk));
      const room = roomsStore[rid];
      const text = String(body.text || "").trim();
      const media = body.media && body.media.url ? body.media : null;
      const replyTo = body.replyTo || null;
      if (!text && !media) return sendJson(res, 400, { ok: false, error: "Empty message" });

      // Mark guest messages as seen when admin actually replies (even in Ghost Mode)
      if (room && room.type !== "main") {
        let changed = false;
        for (const m of getRoomMsgs(rid)) { if (m.role === "user" && !m.seenByAdmin) { m.seenByAdmin = true; changed = true; } }
        if (changed) { saveMsgs(); broadcastRoom(rid, { type: "seen", roomId: rid, by: "admin" }); }
      }

      const role = room && room.type !== "main" ? "admin" : "user";
      const sender = role === "admin" ? "Admin" : "";
      const userMsg = addMsg(rid, { role, sender, text, media, replyTo });

      // Only execute bot commands automatically in Main rooms (or if admin explicitly sends command in guest room starting with !)
      if (!room || room.type === "main") {
        sendToWorker(bk, { type: "cmd", text, media, replyTo, userMsgId: userMsg.id }, rid, 25000);
      }
      return sendJson(res, 200, { ok: true, userMsg });
    }
    if (u.pathname === "/api/chat/delete" && req.method === "POST") {
      const body = await readBody(req);
      const rid = String(body.roomId || "main_prince");
      const msgID = String(body.msgID || "");
      const arr = getRoomMsgs(rid);
      const next = arr.filter((m) => m.id !== msgID);
      if (next.length !== arr.length) {
        msgsStore[rid] = next;
        saveMsgs();
        broadcastRoom(rid, { type: "del", roomId: rid, msgID });
      }
      return sendJson(res, 200, { ok: true });
    }
    if (u.pathname === "/api/chat/pin" && req.method === "POST") {
      const body = await readBody(req);
      const rid = String(body.roomId || "main_prince");
      const msgID = String(body.msgID || "");
      const hit = getRoomMsgs(rid).find((m) => m.id === msgID);
      if (!hit) return sendJson(res, 404, { ok: false });
      hit.pinned = !hit.pinned;
      saveMsgs();
      broadcastRoom(rid, { type: "pin", roomId: rid, msgID, pinned: hit.pinned });
      return sendJson(res, 200, { ok: true, pinned: hit.pinned });
    }
    if (u.pathname === "/api/chat/react" && req.method === "POST") {
      const body = await readBody(req);
      const rid = String(body.roomId || "main_prince");
      const msgID = String(body.msgID || "");
      const emoji = String(body.emoji || "").slice(0, 12);
      const hit = getRoomMsgs(rid).find((m) => m.id === msgID);
      if (!hit || !emoji) return sendJson(res, 404, { ok: false });
      toggleReaction(hit, "admin", emoji, ADMIN_NAME, "", "OWNER");
      saveMsgs();
      broadcastRoom(rid, { type: "react", roomId: rid, msgID, reactions: hit.reactions });
      return sendJson(res, 200, { ok: true, reactions: hit.reactions });
    }
    if (u.pathname === "/api/admin/profile" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, profile: loadAdminProfile() });
    }
    if (u.pathname === "/api/admin/avatar" && req.method === "POST") {
      const orig = String(u.searchParams.get("file") || "admin.jpg");
      const ext = (orig.match(/\.(png|jpe?g|webp|gif)$/i) || [".jpg"])[0].toLowerCase();
      const fn = "adm_" + Date.now() + makeToken(3) + ext;
      const fp = path.join(UPLOAD_DIR, fn);
      const chunks = []; let total = 0;
      req.on("data", (c) => { total += c.length; if (total <= 5 * 1024 * 1024) chunks.push(c); });
      req.on("end", () => {
        if (!chunks.length) return sendJson(res, 400, { ok: false, error: "Empty image" });
        fs.writeFileSync(fp, Buffer.concat(chunks));
        const prof = loadAdminProfile();
        prof.avatar = "/uploads/" + fn;
        saveAdminProfile(prof);
        broadcastAdmin({ type: "admin_avatar", url: prof.avatar });
        return sendJson(res, 200, { ok: true, url: prof.avatar });
      });
      return;
    }
    if (u.pathname === "/api/requests/list" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, path: "/request/" + getReqLink(), requests: chatRequests.filter(x => x.status === "pending").reverse() });
    }
    if (u.pathname === "/api/requests/reset-link" && req.method === "POST") {
      const pub = loadPub(); pub.request_token = makeToken(6); savePub(pub);
      broadcastAdmin({ type: "requests_changed" });
      return sendJson(res, 200, { ok: true, path: "/request/" + pub.request_token });
    }
    if (u.pathname === "/api/requests/approve" && req.method === "POST") {
      const body = await readBody(req);
      const rec = chatRequests.find(x => x.id === String(body.id || ""));
      if (!rec) return sendJson(res, 404, { ok: false, error: "Not found" });
      const roomId = "sup_" + makeToken(4);
      const token = makeToken(6);
      roomsStore[roomId] = { id: roomId, type: "support", name: rec.name, token, open: true, sessionEpoch: 1, blockedIps: [], blockedIds: [], createdAt: Date.now() };
      msgsStore[roomId] = [{ id: "m" + Date.now() + "sys", roomId, ts: Date.now(), role: "user", sender: rec.name, email: "", text: "Issue: " + rec.issue, reactions: {}, pinned: false, seenByAdmin: true, seenByGuest: true }];
      rec.status = "approved"; rec.path = "/support/" + token; rec.roomId = roomId;
      saveRooms(); saveMsgs(); saveReqs();
      broadcastAdmin({ type: "rooms_changed" });
      broadcastAdmin({ type: "requests_changed" });
      return sendJson(res, 200, { ok: true, room: roomsStore[roomId], path: rec.path });
    }
    if (u.pathname === "/api/requests/reject" && req.method === "POST") {
      const body = await readBody(req);
      const rec = chatRequests.find(x => x.id === String(body.id || ""));
      if (rec) { rec.status = "rejected"; saveReqs(); broadcastAdmin({ type: "requests_changed" }); }
      return sendJson(res, 200, { ok: true });
    }
    if (u.pathname === "/api/siyam-unlock" && req.method === "POST") {
      const body = await readBody(req);
      if (String(body.pass || "").trim() !== SIYAM_PASS) return sendJson(res, 403, { ok: false, error: "Wrong Siyam password!" });
      return sendJson(res, 200, { ok: true });
    }
    if (u.pathname === "/api/chat/upload" && req.method === "POST") {
      const bk = u.searchParams.get("bot") === "siyam" ? "siyam" : "prince";
      const rid = u.searchParams.get("roomId") || ("main_" + bk);
      const room = roomsStore[rid];
      const orig = String(u.searchParams.get("name") || "file.mp4");
      const ext = (orig.match(/\.[a-zA-Z0-9]{1,5}$/) || [".bin"])[0].toLowerCase();
      const fn = "u" + Date.now() + makeToken(3) + ext;
      const fp = path.join(UPLOAD_DIR, fn);
      return saveUploadStream(req, fp, 150 * 1024 * 1024, (err, sz) => {
        if (err) return sendJson(res, 400, { ok: false, error: err.message });
        const kind = /voice/i.test(orig) ? "audio" : (/mp4|webm|mov|mkv/.test(ext) ? "video" : (/mp3|m4a|ogg|wav/.test(ext) ? "audio" : "image"));
        const media = { url: "/uploads/" + fn, name: orig.slice(0, 60), kind, sizeKB: Math.round(sz / 1024) };
        const role = room && room.type !== "main" ? "admin" : "user";
        const msg = addMsg(rid, { role, sender: role === "admin" ? ADMIN_NAME : "", text: "", media });
        return sendJson(res, 200, { ok: true, msg, media });
      });
    }
    if (u.pathname === "/api/chat/clear" && req.method === "POST") {
      const body = await readBody(req);
      if (String(body.del_pass || "").trim() !== DEL_PASS) return sendJson(res, 403, { ok: false, error: "Wrong delete password!" });
      const bk = body.bot === "siyam" ? "siyam" : "prince";
      const rid = String(body.roomId || ("main_" + bk));
      msgsStore[rid] = [];
      saveMsgs();
      broadcastRoom(rid, { type: "clear", roomId: rid });
      return sendJson(res, 200, { ok: true });
    }

    // Public Bot Link Controls
    if (u.pathname === "/api/public/get" && req.method === "GET") {
      const bk = u.searchParams.get("bot") === "siyam" ? "siyam" : "prince";
      const pub = loadPub();
      return sendJson(res, 200, { ok: true, bot: bk, enabled: pub[bk].enabled, path: "/guest/" + pub[bk].token, token: pub[bk].token });
    }
    if (u.pathname === "/api/public/toggle" && req.method === "POST") {
      const body = await readBody(req);
      const bk = body.bot === "siyam" ? "siyam" : "prince";
      const pub = loadPub();
      pub[bk].enabled = !!body.enabled;
      savePub(pub);
      if (!pub[bk].enabled) {
        for (const r of Object.values(roomsStore)) {
          if (r.type === "guest" && r.botKey === bk) {
            r.open = false;
            r.sessionEpoch = (r.sessionEpoch || 1) + 1;
            closeRoomWs(r.id);
          }
        }
        saveRooms();
      }
      broadcastAdmin({ type: "rooms_changed" });
      return sendJson(res, 200, { ok: true, bot: bk, enabled: pub[bk].enabled, path: "/guest/" + pub[bk].token });
    }
    if (u.pathname === "/api/public/regen" && req.method === "POST") {
      const body = await readBody(req);
      const bk = body.bot === "siyam" ? "siyam" : "prince";
      const pub = loadPub();
      pub[bk].token = makeToken();
      savePub(pub);
      broadcastAdmin({ type: "rooms_changed" });
      return sendJson(res, 200, { ok: true, bot: bk, enabled: pub[bk].enabled, path: "/guest/" + pub[bk].token });
    }
    return sendJson(res, 404, { ok: false, error: "Not found" });
  }
  res.writeHead(404);
  res.end("Not found");
});

// Pending incoming call offers (kept 30s so admin receives ring even during tab switch/reconnect)
const pendingCalls = new Map();
function flushPendingCallsToAdmin(adminClient) {
  const now = Date.now();
  for (const [rid, pc] of pendingCalls.entries()) {
    if (now - pc.ts > 30000) { pendingCalls.delete(rid); continue; }
    adminClient.send(pc.payload);
  }
}

// Attach zero-dependency WebSocket server
const ws = attachWebSocket(server, (client) => {
  const q = client.url.searchParams;
  const role = q.get("role") === "admin" ? "admin" : "guest";
  if (role === "admin") {
    if (String(q.get("pin") || "").trim() !== PIN) { client.close(); return; }
    client.meta = {
      role: "admin",
      roomId: q.get("roomId") || "main_prince",
      name: ADMIN_NAME,
      ghost: q.get("ghost") === "1",
      callRoomId: "",
    };
    setTimeout(() => { try { flushPendingCallsToAdmin(client); } catch {} }, 80);
  } else {
    const tok = String(q.get("tok") || "");
    const roomId = String(q.get("roomId") || "");
    const hit = findPublicTarget(tok);
    const room = roomsStore[roomId];
    if (!hit || !room || !room.open) { client.send({ type: "room_closed" }); client.close(); return; }
    client.meta = {
      role: "guest",
      roomId,
      guestId: String(q.get("guestId") || ""),
      name: String(q.get("name") || "Guest").slice(0, 28),
      email: String(q.get("email") || "").slice(0, 80),
      ghost: false,
    };
  }
  broadcastOnline(client.meta.roomId);

  client.onMessage((raw) => {
    let m;
    try { m = JSON.parse(raw); } catch { return; }
    if (m.type === "switch" && client.meta.role === "admin") {
      const old = client.meta.roomId;
      client.meta.roomId = String(m.roomId || "main_prince");
      client.meta.ghost = !!m.ghost;
      broadcastOnline(old);
      broadcastOnline(client.meta.roomId);
    } else if (m.type === "ghost" && client.meta.role === "admin") {
      client.meta.ghost = !!m.ghost;
      broadcastOnline(client.meta.roomId);
    } else if (m.type === "typing") {
      if (client.meta.role === "admin" && client.meta.ghost) return;
      for (const c of wsClients) {
        if (c !== client && c.meta && c.meta.roomId === client.meta.roomId) {
          c.send({ type: "typing", roomId: client.meta.roomId, name: client.meta.name, role: client.meta.role, draft: (c.meta.role === "admin" && client.meta.role === "guest") ? String(m.draft || "").slice(0, 120) : "" });
        }
      }
    } else if (m.type === "seen") {
      if (client.meta.role === "admin" && client.meta.ghost) return;
      const list = getRoomMsgs(client.meta.roomId);
      let ch = false;
      for (const msg of list) {
        if (client.meta.role === "admin" && msg.role === "user" && !msg.seenByAdmin) { msg.seenByAdmin = true; ch = true; }
        if (client.meta.role === "guest" && (msg.role === "admin" || msg.role === "bot") && !msg.seenByGuest) { msg.seenByGuest = true; ch = true; }
      }
      if (ch) { saveMsgs(); broadcastRoom(client.meta.roomId, { type: "seen", roomId: client.meta.roomId, by: client.meta.role }); }
    } else if (m.type === "laser") {
      for (const c of wsClients) {
        if (c !== client && c.meta && c.meta.roomId === client.meta.roomId) {
          c.send({ type: "laser", roomId: client.meta.roomId, x: Number(m.x||0), y: Number(m.y||0), on: !!m.on });
        }
      }
    } else if (m.type === "ping") {
      client.send({ type: "pong", ts: Date.now() });
    } else if (["rtc_offer", "rtc_answer", "rtc_ice", "rtc_hangup"].includes(m.type)) {
      const targetRoom = (client.meta.role === "admin" && m.roomId) ? String(m.roomId) : client.meta.roomId;
      if (client.meta.role === "admin" && (m.type === "rtc_answer" || m.type === "rtc_offer")) client.meta.callRoomId = targetRoom;
      const payload = { ...m, roomId: targetRoom, fromName: client.meta.name, fromRole: client.meta.role };
      if (m.type === "rtc_offer" && client.meta.role === "guest" && !m.screen) {
        pendingCalls.set(targetRoom, { payload, ts: Date.now() });
      }
      if (m.type === "rtc_answer" || m.type === "rtc_hangup") {
        pendingCalls.delete(targetRoom);
      }
      for (const c of wsClients) {
        if (c === client || !c.meta) continue;
        const sameRoom = (c.meta.roomId === targetRoom) || (c.meta.callRoomId === targetRoom);
        const deliverToAnyAdmin = (c.meta.role === "admin" && client.meta.role === "guest" && (m.type === "rtc_offer" || m.type === "rtc_hangup" || m.type === "rtc_ice"));
        if (sameRoom || deliverToAnyAdmin) {
          c.send(payload);
        }
      }
      if (m.type === "rtc_hangup" && client.meta.role === "admin") client.meta.callRoomId = "";
    }
  });
  client.onClose(() => { if (client.meta && client.meta.roomId) broadcastOnline(client.meta.roomId); });
});
wsClients = ws.clients;

server.listen(PORT, "0.0.0.0", () => {
  console.log("====================================");
  console.log(`War Room v2 Ready -> http://127.0.0.1:${PORT}`);
  console.log(`PIN: ${PIN}`);
  console.log("====================================");
});
