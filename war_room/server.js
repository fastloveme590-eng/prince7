const http = require("http");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { execFile } = require("child_process");

const PORT = Number(process.env.PORT || 8787);
const PIN_FILE = path.join(__dirname, "pin.txt");
const LABELS_FILE = path.join(__dirname, "labels.json");
const HTML = fs.readFileSync(path.join(__dirname, "index.html"), "utf8");

let PIN = process.env.PIN || "";
if (!PIN && fs.existsSync(PIN_FILE)) PIN = fs.readFileSync(PIN_FILE, "utf8").trim();
if (!PIN) {
  PIN = String(Math.floor(100000 + Math.random() * 900000));
  fs.writeFileSync(PIN_FILE, PIN + "\n", "utf8");
}

const BOTS = {
  prince: { name: "Prince7", dir: "/root/prince7", pm2: "p", ah: "/root/prince7/auto_heal.py", protected: [] },
  siyam:  { name: "Siyam7",  dir: "/root/Siyam7",  pm2: "s", ah: "/root/Siyam7/auto_heal.py",  protected: [] },
};

function loadLabels() {
  try {
    if (fs.existsSync(LABELS_FILE)) return JSON.parse(fs.readFileSync(LABELS_FILE, "utf8"));
  } catch {}
  return { prince: {}, siyam: {} };
}
function saveLabels(obj) {
  fs.writeFileSync(LABELS_FILE, JSON.stringify(obj, null, 2) + "\n", "utf8");
}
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
  for (const c of cpus) {
    for (const k in c.times) total += c.times[k];
    idle += c.times.idle;
  }
  let pct = 0;
  if (prevCpu) {
    const dTotal = total - prevCpu.total;
    const dIdle = idle - prevCpu.idle;
    if (dTotal > 0) pct = Math.round(((dTotal - dIdle) / dTotal) * 1000) / 10;
  }
  prevCpu = { idle, total };
  return pct;
}
function getMemInfo() {
  const raw = fs.readFileSync("/proc/meminfo", "utf8");
  const get = (k) => {
    const m = raw.match(new RegExp(`^${k}:\\s+(\\d+)`, "m"));
    return m ? Math.round((Number(m[1]) / 1024)) : 0;
  };
  const total = get("MemTotal");
  const avail = get("MemAvailable");
  const used = Math.max(0, total - avail);
  const swapTotal = get("SwapTotal");
  const swapFree = get("SwapFree");
  return { total, used, avail, swapTotal, swapUsed: Math.max(0, swapTotal - swapFree) };
}
function getId1Log() {
  try {
    const p = "/var/log/id1_mem.log";
    if (!fs.existsSync(p)) return "";
    const lines = fs.readFileSync(p, "utf8").trim().split("\n");
    return lines[lines.length - 1] || "";
  } catch { return ""; }
}
function getHealLog() {
  try {
    const p = "/var/log/auto_heal.log";
    if (!fs.existsSync(p)) return [];
    return fs.readFileSync(p, "utf8").trim().split("\n").slice(-10).reverse();
  } catch { return []; }
}
async function getPm2Status() {
  const r = await runFile("pm2", ["jlist"], 5000);
  const res = {
    prince: { online: false, status: "offline", uptime: 0, memMb: 0 },
    siyam:  { online: false, status: "offline", uptime: 0, memMb: 0 },
  };
  if (!r.ok || !r.out) return res;
  try {
    const list = JSON.parse(r.out);
    for (const key of Object.keys(BOTS)) {
      const hit = list.find((x) => x.name === BOTS[key].pm2);
      if (hit) {
        const st = hit.pm2_env?.status || "unknown";
        res[key] = {
          online: st === "online",
          status: st,
          uptime: hit.pm2_env?.pm_uptime ? Math.max(0, Math.floor((Date.now() - hit.pm2_env.pm_uptime) / 1000)) : 0,
          memMb: hit.monit?.memory ? Math.round(hit.monit.memory / 1048576) : 0,
        };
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
    out[i] = {
      id: i,
      label: (labels[botKey] && labels[botKey][i]) || `Account ${i}`,
      protected: cfg.protected.includes(i),
      running: false,
      in_call: false,
      rss_mb: 0,
      cpu_pct: 0,
      uptime_sec: 0,
      ipc_ok: false,
    };
  }
  if (fs.existsSync(cfg.ah)) {
    const r = await runFile("python3", [cfg.ah, "--status"], 9000);
    if (r.ok && r.out) {
      try {
        const j = JSON.parse(r.out);
        if (j && j.bots) {
          for (const [k, v] of Object.entries(j.bots)) {
            const id = Number(k);
            if (out[id]) {
              Object.assign(out[id], {
                running: !!v.running,
                in_call: !!v.in_call,
                rss_mb: v.rss_mb || 0,
                cpu_pct: v.cpu_pct || 0,
                uptime_sec: v.uptime_sec || 0,
                ipc_ok: !!v.ipc_ok,
              });
            }
          }
        }
      } catch {}
    }
  }
  return Object.values(out);
}

function sendJson(res, code, data) {
  res.writeHead(code, { "Content-Type": "application/json; charset=utf-8" });
  res.end(JSON.stringify(data));
}
function readBody(req) {
  return new Promise((resolve) => {
    let d = "";
    req.on("data", (c) => { d += c; if (d.length > 10000) req.destroy(); });
    req.on("end", () => { try { resolve(JSON.parse(d || "{}")); } catch { resolve({}); } });
  });
}

const _cache = { pm2: { prince: { status: "loading" }, siyam: { status: "loading" } }, ids: { prince: [], siyam: [] }, ts: { pm2: 0, prince: 0, siyam: 0 } };
const _busy = { pm2: false, prince: false, siyam: false };
async function _refreshPm2() {
  if (_busy.pm2) return;
  _busy.pm2 = true;
  try { _cache.pm2 = await getPm2Status(); _cache.ts.pm2 = Date.now(); } catch {}
  _busy.pm2 = false;
}
async function _refreshIds(k) {
  if (_busy[k]) return;
  _busy[k] = true;
  try { _cache.ids[k] = await getBotIds(k); _cache.ts[k] = Date.now(); } catch {}
  _busy[k] = false;
}
_refreshPm2();
_refreshIds("prince");
_refreshIds("siyam");
setInterval(_refreshPm2, 5000);
setInterval(() => _refreshIds("prince"), 12000);
setInterval(() => _refreshIds("siyam"), 15000);


const CHAT_DIR = "/root/war_room";
const UPLOAD_DIR = "/root/war_room/uploads";
const CHAT_FILE = CHAT_DIR + "/chat_history.json";
const DEL_PASS = "duble?";
const RESET_ANS = "?";
const SINK_MAP = {
  prince: { 1: "SiyamSink3", 2: "SiyamSink4", 3: "PrinceSink3", 4: "PrinceSink4", 5: "PrinceSink5" },
  siyam:  { 1: "SiyamSink",  2: "SiyamSink2", 3: "SiyamSink3",  4: "SiyamSink4",  5: "SiyamSink5" },
};
try { fs.mkdirSync(UPLOAD_DIR, { recursive: true }); } catch {}
let _bgmProc = null, _bgmSink = null, _bgmFile = null;
function loadChat() {
  try {
    const j = JSON.parse(fs.readFileSync(CHAT_FILE, "utf8"));
    return { prince: Array.isArray(j.prince) ? j.prince : [], siyam: Array.isArray(j.siyam) ? j.siyam : [] };
  } catch { return { prince: [], siyam: [] }; }
}
function saveChat(c) { try { fs.writeFileSync(CHAT_FILE, JSON.stringify(c)); } catch {} }
function addChatMsg(botKey, msg) {
  const c = loadChat();
  const entry = Object.assign({ id: "m" + Date.now() + Math.random().toString(16).slice(2, 6), ts: Date.now() }, msg);
  c[botKey].push(entry);
  if (c[botKey].length > 300) c[botKey] = c[botKey].slice(-300);
  saveChat(c);
  return entry;
}
function stopBgm() {
  if (_bgmProc) { try { _bgmProc.kill("SIGTERM"); } catch {} _bgmProc = null; }
  _bgmSink = null; _bgmFile = null;
}
function playBgmToSink(filePath, sink) {
  stopBgm();
  const { spawn } = require("child_process");
  const env = Object.assign({}, process.env, { PULSE_SINK: sink });
  _bgmProc = spawn("ffmpeg", ["-hide_banner", "-loglevel", "error", "-re", "-i", filePath, "-vn", "-f", "pulse", "-device", sink, "WarRoomBGM"], { env, stdio: "ignore" });
  _bgmSink = sink; _bgmFile = filePath;
  _bgmProc.on("exit", () => { _bgmProc = null; });
}
function saveChatUpload(req, dest, maxBytes, cb) {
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
async function runChatCommand(botKey, rawText, replyTo) {
  const cfg = BOTS[botKey];
  const txt = String(rawText || "").trim();
  const low = txt.toLowerCase();
  const { spawn } = require("child_process");
  if (!txt) return null;
  const SIYAM_REPLIES = [
    "╭•┄┅════❁🌺❁════┅┄•╮\n\n✢━━━━━━━━━━━━━━━✢\n●───༆ কেউ সিয়াম বসের বউকে দেখছো নি সিয়াম বস তার বউকে খুজে পাচ্ছে না 👻😩😑\n\n╰•┄┅════❁🌺❁════┅┄•╯\n✢━━━━━━━━━━━━━━━✢",
    "╭•┄┅════❁🌺❁════┅┄•╮\n\n✢━━━━━━━━━━━━━━━✢\n⸙//ফেসবুকে একটা বিন নাই এজন্য সিয়াম বস ফেসবুকে নাগিনদের ধরতে পারছে না 🐸🐷🐍\n\n╰•┄┅════❁🌺❁════┅┄•╯\n✢━━━━━━━━━━━━━━━✢",
    "╭•┄┅════❁🌺❁════┅┄•╮\n\n✢━━━━━━━━━━━━━━━✢\n⸙//সিয়াম বসের নেতৃত্বে আমি আজ ও সিঙ্গেল___🐸😑🐍🐷\n\n╰•┄┅════❁🌺❁════┅┄•╯\n✢━━━━━━━━━━━━━━━✢",
    "😎😁😁😁বাংলা চটি হিসাব অনুযায়ী ২০০৭ নাম্বার পৃষ্ঠায় লেখা হয়েছিল... সেটা দেখতে চোখ রাখুন সিয়াম ভাইয়ের বাংলা হিসাব ৬১ নং কবিতার লাইনে 😌✨",
    "- সিয়াম বস তার হবু বউকে নিয়ে ঘুরতে গেছে - 😎😐🥹\n\nবসের ৭টা না ১০ টা না ১ টাই বউ তাও আবার শুধুমাত্র চটি গল্পে বাস্তবে আর না 😝🥺🌝",
    "- সিয়াম boss তার future বউকে নিয়ে market এ🫠\nবউ বলে, আমার কি লাগে? সিয়াম বস বললো কি চাও তুমি তোমাকে তাই দিবো 🥺\nবসের বউ বললো আমার পুরা মার্কেট চাই সিয়াম বস তার বন্ধু আলীকে কল দিয়ে বলে বন্ধু এটা কি মেয়ে ঠিক করেছিস 😭😭",
    "বস সিয়াম এবং আলী - বের হয়েছে বন্ধু রকির জিএফ খুঁজতে বন্ধু রকির ফিউচার জিএফ এখনো পাওয়া যায়নি কেউ হলে লাইন দিয়ে বসে থাক 😎😁😝",
  ];
  if (txt === "👍") {
    return botKey === "siyam" ? SIYAM_REPLIES[Math.floor(Math.random() * SIYAM_REPLIES.length)] : "😚";
  }
  if (/^(baby|bby|bot|jan|babu|janu)(\s|$)/i.test(low)) {
    const rest = txt.replace(/^\S+\s*/, "").trim();
    if (!rest && botKey === "siyam") {
      return SIYAM_REPLIES[Math.floor(Math.random() * SIYAM_REPLIES.length)];
    }
    if (!rest) {
      const ran = ["😚", "Yes 😀, I am here", "What's up?", "Bolo jaan ki korte panmr jonno"];
      return ran[Math.floor(Math.random() * ran.length)];
    }
    try {
      const https = require("https");
      const url = `https://noobs-api.top/dipto/baby?text=${encodeURIComponent(rest)}&senderID=warroom&font=1`;
      const ans = await new Promise((resolve) => {
        const req = https.get(url, { timeout: 6000 }, (resp) => {
          let d = "";
          resp.on("data", (c) => (d += c));
          resp.on("end", () => { try { resolve(JSON.parse(d).reply || ""); } catch { resolve(""); } });
        });
        req.on("error", () => resolve(""));
        req.on("timeout", () => { req.destroy(); resolve(""); });
      });
      if (ans) return ans;
    } catch {}
    const ran = ["😚", "Yes 😀, I am here", "What's up?", "Bolo jaan ki korte panmr jonno"];
    return ran[Math.floor(Math.random() * ran.length)];
  }
  if (!txt.startsWith("!") && !txt.startsWith("/")) return null;
  const parts = txt.slice(1).trim().split(/\s+/);
  const cmd = (parts[0] || "").toLowerCase();
  const arg = parts.slice(1).join(" ").trim();
  const parseIds = (aStr, defAll) => {
    if (String(aStr).toLowerCase() === "all") return defAll;
    return String(aStr).split(/[\s,]+/).map((x) => parseInt(x.trim(), 10)).filter((n) => n >= 1 && n <= 5);
  };
  if (cmd === "help") {
    return [
      `📋 ${cfg.name} Commands:`,
      "!ds <1-5|2,3,4,5|all>",
      "!mute <1-5|2,5|all>",
      "!unmute <1-5|2,5|all>",
      "!join <1-5> <name|tid>",
      "!lv <1-5|2,5|all>",
      "!set 5 | !bg 5 | !play 5 (reply video/audio)",
      "!stopbg | !vol <0-150>",
      "!status | !ck | !upt",
      "!start | !stop | !restart",
    ].join("\n");
  }
  if (cmd === "ck" || cmd === "os") {
    const m = getMemInfo();
    const ld = os.loadavg().map((n) => Math.round(n * 100) / 100).join(" / ");
    return `CPU: ${getCpuPct()}% (${os.cpus().length} Core) | Load: ${ld}\nRAM: ${m.used_mb}MB / ${m.total_mb}MB (Free: ${m.avail_mb}MB)`;
  }
  if (cmd === "upt" || cmd === "uptime") {
    const sec = Math.floor(os.uptime());
    return `Uptime: ${Math.floor(sec/86400)}d ${Math.floor((sec%86400)/3600)}h ${Math.floor((sec%3600)/60)}m`;
  }
  if (cmd === "status" || cmd === "autoheal" || cmd === "botstatus") {
    const ids = _cache.ids[botKey] || [];
    if (!ids.length) return "Wait, busy...";
    return ids.map((x) => `ID ${x.id} (${x.label}): ${x.in_call ? "IN CALL" : (x.running ? "IDLE" : "OFF")} | ${x.rss_mb||0}MB | ${x.cpu_pct||0}%`).join("\n");
  }
  if (cmd === "ds" || cmd === "refresh") {
    const ids = parseIds(arg, [2,3,4,5]);
    if (!ids.length) return "Usage: !ds <2-5|2,3,4,5|all>";
    (async () => {
      for (const id of ids) {
        const r = await runFile("python3", [cfg.ah, "--force-id", String(id)], 120000);
        let msg = "Error! Try again.";
        try {
          const j = JSON.parse((r.out || "").trim().split("\n").pop());
          if (j && j.ok) {
            msg = `Account (${id}) Refresh 💥👀 \n• btn1: ${j.btn1 || "-"} | btn2: ${j.btn2 || "-"}\n• 20s continue-☠️💥: ${j.stayed_20s ? "YES" : "NO"} (${j.verify_reason || "leave_btn"})\n\n\n___ Enjoy 🍷🚩 `;
          } else if (j && j.error) { msg = j.error; }
        } catch { if (r.err) msg = r.err; }
        addChatMsg(botKey, { role: "bot", text: msg });
      }
    })();
    return `Wait, refreshing ID ${ids.join(", ")}...`;
  }
  if (cmd === "mute" || cmd === "unmute") {
    const ids = parseIds(arg, [1,2,3,4,5]);
    if (!ids.length) return `Usage: !${cmd} <1-5|2,5|all>`;
    const outs = [];
    for (const id of ids) {
      const r = await runFile("python3", ["/usr/local/bin/ui_mute.py", botKey, cmd, String(id)], 15000);
      outs.push(r.ok ? (r.out || "Done").trim() : ("Error: " + (r.err || r.out || "failed").trim()));
    }
    return outs.join("\n");
  }
  if (cmd === "lv" || cmd === "leave") {
    const ids = parseIds(arg, [2,3,4,5]);
    if (!ids.length) return "Invalid id (1-5 / all).";
    const outs = [];
    for (const id of ids) {
      const r = await runFile("python3", [cfg.ah, "--leave-id", String(id)], 20000);
      let msg = "Error! Try again.";
      try {
        const j = JSON.parse((r.out || "").trim().split("\n").pop());
        if (j && j.ok) msg = j.already_out ? "Call end .....☠️🚩 (already off)" : "Call end .....☠️🚩";
      } catch { if (r.ok) msg = "Call end .....☠️🚩"; }
      outs.push(outs.length || ids.length > 1 ? `ID ${id}: ${msg}` : msg);
    }
    return outs.join("\n");
  }
  if (cmd === "join") {
    const m = arg.match(/^([1-5])\s+(.+)$/);
    if (!m) return "Usage: join [1-5|all] <name|tid>";
    const id = parseInt(m[1], 10), target = m[2].trim();
    (async () => {
      const r = await runFile("python3", [cfg.ah, "--join-id", String(id), "--target", target], 120000);
      let msg = "Error! Try again.";
      try {
        const j = JSON.parse((r.out || "").trim().split("\n").pop());
        msg = (j && j.ok) ? "Join successful........☠️💥" : (j && j.error ? `Failed: ${j.error}` : msg);
      } catch { if (r.err) msg = r.err; }
      addChatMsg(botKey, { role: "bot", text: msg });
    })();
    return `Wait, joining ID ${id} -> ${target}...`;
  }
  if (cmd === "set" || cmd === "bg" || cmd === "play") {
    const id = parseInt(arg, 10) || 5;
    if (!(id >= 1 && id <= 5)) return "Usage: !set 5 (reply to video/audio)";
    let mediaUrl = replyTo && replyTo.media && replyTo.media.url;
    if (!mediaUrl) {
      const hist = loadChat()[botKey] || [];
      for (let k = hist.length - 1; k >= 0; k--) {
        if (hist[k].media && (hist[k].media.kind === "video" || hist[k].media.kind === "audio")) { mediaUrl = hist[k].media.url; break; }
      }
    }
    if (!mediaUrl) return "Reply to a video/audio or upload one first!";
    const fp = UPLOAD_DIR + "/" + mediaUrl.split("/").pop();
    if (!fs.existsSync(fp)) return "Media file not found on VPS.";
    const sink = (SINK_MAP[botKey] && SINK_MAP[botKey][id]) || "PrinceSink5";
    playBgmToSink(fp, sink);
    return `Playing on ID ${id} (${sink})!\nUse !vol 80 or !stopbg`;
  }
  if (cmd === "stopbg" || cmd === "stopcall") { stopBgm(); return "BGM stopped."; }
  if (cmd === "vol") {
    const v = Math.max(0, Math.min(150, parseInt(arg, 10)));
    if (isNaN(v)) return "Usage: !vol 80 (0-150)";
    const sink = _bgmSink || "PrinceSink5";
    await runFile("pactl", ["set-sink-volume", sink, v + "%"], 5000);
    return `Volume set to ${v}% on ${sink}`;
  }
  if (cmd === "start" || cmd === "stop" || cmd === "restart") {
    const r = await runFile("pm2", [cmd, cfg.pm2], 15000);
    return r.ok ? `PM2 ${cmd} ${cfg.pm2} OK` : (r.err || "PM2 error");
  }
  return null;
}

const server = http.createServer(async (req, res) => {
  const u = new URL(req.url, "http://localhost");
  if (u.pathname === "/" && req.method === "GET") {
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    return res.end(HTML);
  }
  if (u.pathname.startsWith("/uploads/") && req.method === "GET") {
    const fn = require("path").basename(decodeURIComponent(u.pathname.slice(9)));
    const fp = UPLOAD_DIR + "/" + fn;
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
  if (u.pathname === "/api/reset-pin" && req.method === "POST") {
    const body = await readBody(req);
    if (String(body.answer || "").trim() !== RESET_ANS) return sendJson(res, 403, { ok: false, error: "Wrong answer!" });
    const np = String(body.new_pin || "").trim();
    if (np.length < 3) return sendJson(res, 400, { ok: false, error: "Password too short" });
    fs.writeFileSync("/root/war_room/pin.txt", np);
    PIN = np;
    return sendJson(res, 200, { ok: true });
  }
  if (u.pathname.startsWith("/api/")) {
    const pin = req.headers["x-pin"] || u.searchParams.get("pin") || "";
    if (String(pin).trim() !== PIN) return sendJson(res, 403, { ok: false, error: "Invalid PIN" });

    if (u.pathname === "/api/status" && req.method === "GET") {
      const botKey = u.searchParams.get("bot") === "siyam" ? "siyam" : "prince";
      const labels = loadLabels();
      const ids = (_cache.ids[botKey] || []).map((x) => ({
        ...x,
        label: (labels[botKey] && labels[botKey][x.id]) || x.label,
      }));
      return sendJson(res, 200, {
        ok: true,
        vps: {
          cpu_pct: getCpuPct(),
          load: os.loadavg().map((n) => Math.round(n * 100) / 100),
          cores: os.cpus().length,
          uptime_sec: Math.floor(os.uptime()),
          mem: getMemInfo(),
          id1_log: getId1Log(),
        },
        pm2: _cache.pm2,
        bot: botKey,
        ids,
        heal_log: getHealLog(),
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

      if (action === "bot_start") {
        const r = await runFile("pm2", ["start", cfg.pm2], 15000);
        return sendJson(res, 200, { ok: r.ok, msg: r.ok ? `${cfg.name} Started` : (r.err || r.out) });
      }
      if (action === "bot_restart") {
        const r = await runFile("pm2", ["restart", cfg.pm2], 15000);
        return sendJson(res, 200, { ok: r.ok, msg: r.ok ? `${cfg.name} Restarted` : (r.err || r.out) });
      }
      if (action === "bot_stop") {
        const r = await runFile("pm2", ["stop", cfg.pm2], 15000);
        return sendJson(res, 200, { ok: r.ok, msg: r.ok ? `${cfg.name} Stopped` : (r.err || r.out) });
      }

      if (![1,2,3,4,5].includes(id)) return sendJson(res, 400, { ok: false, error: "Invalid ID" });

      if (action === "mute" || action === "unmute") {
        const r = await runFile("python3", ["/usr/local/bin/ui_mute.py", botKey, action, String(id)], 15000);
        return sendJson(res, 200, { ok: r.ok, msg: r.out || r.err || "Done" });
      }
      if (action === "refresh") {
        if (cfg.protected.includes(id)) return sendJson(res, 403, { ok: false, error: `ID ${id} is PROTECTED!` });
        if (!fs.existsSync(cfg.ah)) return sendJson(res, 400, { ok: false, error: "auto_heal.py not found" });
        const { spawn } = require("child_process");
        const ch = spawn("python3", [cfg.ah, "--force-id", String(id)], { detached: true, stdio: "ignore" });
        ch.unref();
        return sendJson(res, 200, { ok: true, msg: `ID ${id} refreshing in background (~45s)...` });
      }
      if (action === "leave") {
        if (cfg.protected.includes(id)) return sendJson(res, 403, { ok: false, error: `ID ${id} is PROTECTED!` });
        if (!fs.existsSync(cfg.ah)) return sendJson(res, 400, { ok: false, error: "auto_heal.py not found" });
        const r = await runFile("python3", [cfg.ah, "--leave-id", String(id)], 25000);
        return sendJson(res, 200, { ok: r.ok, msg: r.out || r.err || "Leave sent" });
      }
      if (action === "join") {
        const target = String(body.target || "").trim();
        if (!target) return sendJson(res, 400, { ok: false, error: "Enter GC name or TID" });
        if (!fs.existsSync(cfg.ah)) return sendJson(res, 400, { ok: false, error: "auto_heal.py not found" });
        const { spawn } = require("child_process");
        const ch = spawn("python3", [cfg.ah, "--join-id", String(id), "--target", target], { detached: true, stdio: "ignore" });
        ch.unref();
        return sendJson(res, 200, { ok: true, msg: `ID ${id} joining "${target}"...` });
      }
      return sendJson(res, 400, { ok: false, error: "Unknown action" });
    }
    if (u.pathname === "/api/chat/list" && req.method === "GET") {
      const bk = u.searchParams.get("bot") === "siyam" ? "siyam" : "prince";
      return sendJson(res, 200, { ok: true, bot: bk, messages: loadChat()[bk] });
    }
    if (u.pathname === "/api/chat/send" && req.method === "POST") {
      const body = await readBody(req);
      const bk = body.bot === "siyam" ? "siyam" : "prince";
      const text = String(body.text || "").trim();
      const media = body.media && body.media.url ? body.media : null;
      const replyTo = body.replyTo || null;
      if (!text && !media) return sendJson(res, 400, { ok: false, error: "Empty message" });
      const userMsg = addChatMsg(bk, { role: "user", text, media, replyTo });
      let botMsg = null;
      const rep = await runChatCommand(bk, text, replyTo);
      if (rep) botMsg = addChatMsg(bk, { role: "bot", text: rep });
      return sendJson(res, 200, { ok: true, userMsg, botMsg });
    }
    if (u.pathname === "/api/chat/upload" && req.method === "POST") {
      const bk = u.searchParams.get("bot") === "siyam" ? "siyam" : "prince";
      const orig = String(u.searchParams.get("name") || "file.mp4");
      const ext = (orig.match(/\.[a-zA-Z0-9]{1,5}$/) || [".bin"])[0].toLowerCase();
      const fn = "u" + Date.now() + Math.random().toString(16).slice(2, 6) + ext;
      const fp = UPLOAD_DIR + "/" + fn;
      return saveChatUpload(req, fp, 150 * 1024 * 1024, (err, sz) => {
        if (err) return sendJson(res, 400, { ok: false, error: err.message });
        const kind = /mp4|webm|mov|mkv/.test(ext) ? "video" : (/mp3|m4a|ogg|wav/.test(ext) ? "audio" : "image");
        const media = { url: "/uploads/" + fn, name: orig.slice(0, 60), kind, sizeKB: Math.round(sz / 1024) };
        const msg = addChatMsg(bk, { role: "user", text: "", media });
        return sendJson(res, 200, { ok: true, msg, media });
      });
    }
    if (u.pathname === "/api/chat/clear" && req.method === "POST") {
      const body = await readBody(req);
      if (String(body.del_pass || "").trim() !== DEL_PASS) return sendJson(res, 403, { ok: false, error: "Wrong delete password!" });
      const bk = body.bot === "siyam" ? "siyam" : "prince";
      const c = loadChat(); c[bk] = []; saveChat(c);
      return sendJson(res, 200, { ok: true });
    }
    return sendJson(res, 404, { ok: false, error: "Not found" });
  }
  res.writeHead(404);
  res.end("Not found");
});

server.listen(PORT, "0.0.0.0", () => {
  console.log("====================================");
  console.log(`War Room Ready -> http://127.0.0.1:${PORT}`);
  console.log(`PIN: ${PIN}`);
  console.log("====================================");
});
