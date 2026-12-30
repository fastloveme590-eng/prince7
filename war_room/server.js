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
  prince: { name: "Prince7", dir: "/root/prince7", pm2: "p", ah: "/root/prince7/auto_heal.py", protected: [1] },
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

const server = http.createServer(async (req, res) => {
  const u = new URL(req.url, "http://localhost");
  if (u.pathname === "/" && req.method === "GET") {
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    return res.end(HTML);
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
