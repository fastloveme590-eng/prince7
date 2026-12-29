"use strict";
const fs = require("fs");
const path = require("path");
const { execFile } = require("child_process");

const ROOT_DIR = fs.existsSync("/root/prince7/auto_heal.py") ? "/root/prince7" : path.resolve(__dirname, "..", "..");
const PY_HEAL = path.join(ROOT_DIR, "auto_heal.py");
const ALIAS_FILE = path.join(ROOT_DIR, "gc_aliases.json");
const ERR_MSG = "Contract siyam virus fixed eroor : 01940984562";
const DEFAULT_ID = 5;

function readAliases() {
  try { if (fs.existsSync(ALIAS_FILE)) return JSON.parse(fs.readFileSync(ALIAS_FILE, "utf8")); } catch (_) {}
  return {};
}
function saveAliases(obj) {
  const tmp = ALIAS_FILE + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2) + "\n", "utf8");
  fs.renameSync(tmp, ALIAS_FILE);
}
function norm(s) {
  return String(s || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/^group\s+chat\s*:\s*/i, "")
    .replace(/[^\p{L}\p{M}\p{N}\s]/gu, " ")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase() || String(s || "").trim().toLowerCase();
}
function isAdmin(senderID) {
  try {
    const admins = (global.GoatBot && global.GoatBot.config && global.GoatBot.config.adminBot) || [];
    return admins.map(String).includes(String(senderID));
  } catch (_) { return false; }
}
function runHeal(args, timeout = 165000) {
  return new Promise((resolve) => {
    execFile("python3", [PY_HEAL, ...args], { cwd: ROOT_DIR, timeout, maxBuffer: 2 * 1024 * 1024 }, (err, stdout, stderr) => {
      const out = String(stdout || "").trim();
      const lines = out ? out.split("\n") : [];
      try { resolve(JSON.parse(lines[lines.length - 1] || "")); }
      catch (_) { resolve({ ok: false, error: (err && err.message) || String(stderr || out || "unknown error") }); }
    });
  });
}
function sendMsg(api, text, threadID, replyTo) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (info) => { if (!done) { done = true; resolve(info || null); } };
    try {
      const p = api.sendMessage(text, threadID, (err, info) => finish(err ? null : info), replyTo);
      if (p && typeof p.then === "function") p.then((info) => finish(info)).catch(() => finish(null));
    } catch (_) { finish(null); }
  });
}
function resolveExactGroupTID(api, query) {
  return new Promise((resolve) => {
    if (!api || typeof api.getThreadList !== "function") return resolve("");
    const timer = setTimeout(() => resolve(""), 5500);
    try {
      api.getThreadList(50, null, ["INBOX"], (err, list) => {
        clearTimeout(timer);
        if (err || !Array.isArray(list)) return resolve("");
        const nq = norm(query);
        for (const th of list) {
          if (!th || !th.threadID || !th.name || th.isGroup === false) continue;
          if (norm(th.name) === nq) return resolve(String(th.threadID));
        }
        resolve("");
      });
    } catch (_) { clearTimeout(timer); resolve(""); }
  });
}
function parseJoinArgs(rawTokens, currentTID) {
  const tokens = rawTokens.filter(Boolean);
  if (!tokens.length) return { ids: [DEFAULT_ID], target: String(currentTID || ""), locked: false };
  const first = tokens[0].toLowerCase();
  let ids = [DEFAULT_ID];
  let locked = false;
  let restIdx = 0;
  if (first === "all") {
    ids = [2, 3, 4, 5];
    restIdx = 1;
  } else if (/^[1-5](,[1-5])*$/.test(first)) {
    const parsed = [];
    for (const part of first.split(",")) {
      const n = parseInt(part, 10);
      if (n === 1) locked = true;
      else if ([2, 3, 4, 5].includes(n) && !parsed.includes(n)) parsed.push(n);
    }
    ids = parsed;
    restIdx = 1;
  }
  const target = tokens.slice(restIdx).join(" ").replace(/\s+/g, " ").trim() || String(currentTID || "");
  return { ids, target, locked };
}

async function handleJoin({ api, event, tokens }) {
  const sub = String(tokens[0] || "").toLowerCase();
  if (sub === "alias") {
    if (tokens.length < 3) return sendMsg(api, "Usage: !join alias <name> <tid>", event.threadID, event.messageID);
    const tid = tokens[tokens.length - 1];
    const name = tokens.slice(1, -1).join(" ").trim();
    if (!/^\d{8,}$/.test(tid) && !/^https?:\/\//.test(tid)) return sendMsg(api, "Invalid TID or link.", event.threadID, event.messageID);
    const al = readAliases(); al[name] = tid; saveAliases(al);
    return sendMsg(api, `Alias saved: ${name} -> ${tid}`, event.threadID, event.messageID);
  }
  if (sub === "tid" || sub === "find") {
    const { ids, target, locked } = parseJoinArgs(tokens.slice(1), "");
    if (!ids.length) return sendMsg(api, locked ? "ID 1 locked." : "Usage: !join tid <2-5> <gc name>", event.threadID, event.messageID);
    if (!target) return sendMsg(api, "Usage: !join tid <2-5> <gc name>", event.threadID, event.messageID);
    const res = await runHeal(["--find-id", String(ids[0]), "--target", target], 65000);
    if (res && res.ok && res.tid) {
      return sendMsg(api, `ID ${ids[0]} found:\nName: ${res.matched || target}\nTID: ${res.tid}\nURL: ${res.thread_url}`, event.threadID, event.messageID);
    }
    return sendMsg(api, ERR_MSG, event.threadID, event.messageID);
  }
  if (sub === "aliases") {
    const al = readAliases();
    const keys = Object.keys(al);
    return sendMsg(api, keys.length ? keys.map((k) => `${k} -> ${al[k]}`).join("\n") : "No alias saved.", event.threadID, event.messageID);
  }

  const { ids, target, locked } = parseJoinArgs(tokens, event.threadID);
  if (!ids.length) return sendMsg(api, locked ? "ID 1 locked." : "Invalid id (2-5 / all).", event.threadID, event.messageID);
  if (!target) return sendMsg(api, "Usage: join [2-5|all] <name|tid>", event.threadID, event.messageID);

  let resolved = target;
  if (!/^\d{8,}$/.test(target) && !/^https?:\/\//.test(target)) {
    const al = readAliases();
    const nt = norm(target);
    const hitKey = Object.keys(al).find((k) => norm(k) === nt);
    if (hitKey) resolved = String(al[hitKey]);
    else {
      const apiTid = await resolveExactGroupTID(api, target);
      if (apiTid) resolved = apiTid;
    }
  }

  const summary = [];
  for (let i = 0; i < ids.length; i++) {
    const id = ids[i];
    const res = await runHeal(["--join-id", String(id), "--target", resolved], 165000);
    if (res && res.ok && res.joined) summary.push({ id, ok: true });
    else summary.push({ id, ok: false });
    if (i + 1 < ids.length) await new Promise((r) => setTimeout(r, 1500));
  }

  if (summary.length === 1) {
    const s = summary[0];
    return sendMsg(api, s.ok ? "Join successful........☠️💥" : ERR_MSG, event.threadID, event.messageID);
  }
  const lines = [];
  if (locked) lines.push("ID 1 locked.");
  let anyFail = false;
  for (const s of summary) {
    if (s.ok) lines.push(`• ID ${s.id}: Join successful........☠️💥`);
    else { anyFail = true; lines.push(`• ID ${s.id}: FAIL`); }
  }
  if (anyFail) lines.push(`\n${ERR_MSG}`);
  return sendMsg(api, lines.join("\n"), event.threadID, event.messageID);
}

module.exports = {
  config: {
    name: "join",
    aliases: ["gcjoin", "calljoin"],
    version: "2.3.0",
    author: "Siyamvirus",
    countDown: 2,
    role: 2,
    shortDescription: "Join GC call by name or TID",
    longDescription: "Join or start audio call in any GC by name or TID.",
    category: "Admin",
    guide: "{pn} [2-5|2,3,4,5|all] <name|tid> | {pn} tid <2-5> <name>"
  },
  onStart: async function ({ args, event, api }) {
    return handleJoin({ api, event, tokens: args });
  },
  onChat: async function ({ event, api }) {
    if (!event || !event.body || !isAdmin(event.senderID)) return;
    if (api.getCurrentUserID && String(event.senderID) === String(api.getCurrentUserID())) return;
    const m = String(event.body).trim().match(/^join(?:\s+([\s\S]+))?$/i);
    if (!m) return;
    const tokens = m[1] ? m[1].replace(/\s+/g, " ").trim().split(/\s+/) : [];
    return handleJoin({ api, event, tokens });
  }
};
