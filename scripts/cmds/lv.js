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
function norm(s) {
  return String(s || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-zA-Z0-9\s]/g, " ").replace(/\s+/g, " ").trim().toLowerCase() || String(s || "").trim().toLowerCase();
}
function isAdmin(senderID) {
  try {
    const admins = (global.GoatBot && global.GoatBot.config && global.GoatBot.config.adminBot) || [];
    return admins.map(String).includes(String(senderID));
  } catch (_) { return false; }
}
function runHeal(args, timeout = 45000) {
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
function parseLvArgs(rawTokens) {
  const tokens = rawTokens.filter(Boolean);
  if (!tokens.length) return { ids: [DEFAULT_ID], match: "", locked: false };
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
  return { ids, match: tokens.slice(restIdx).join(" ").replace(/\s+/g, " ").trim(), locked };
}

async function handleLv({ api, event, tokens }) {
  const { ids, match, locked } = parseLvArgs(tokens);
  if (!ids.length) return sendMsg(api, locked ? "ID 1 locked." : "Invalid id (2-5 / all).", event.threadID, event.messageID);

  let matchResolved = match;
  if (match && !/^\d{8,}$/.test(match) && !/^https?:\/\//.test(match)) {
    const al = readAliases();
    const nt = norm(match);
    const hitKey = Object.keys(al).find((k) => norm(k) === nt);
    if (hitKey) matchResolved = String(al[hitKey]);
  }

  const summary = [];
  for (const id of ids) {
    const args = ["--leave-id", String(id)];
    if (matchResolved) args.push("--match", matchResolved);
    const res = await runHeal(args, 45000);
    if (res && res.ok && res.left) summary.push({ id, ok: true, already: Boolean(res.already_out) });
    else summary.push({ id, ok: false });
  }

  if (summary.length === 1) {
    const s = summary[0];
    if (s.ok) return sendMsg(api, s.already ? "Call end .....☠️🚩 (already off)" : "Call end .....☠️🚩", event.threadID, event.messageID);
    return sendMsg(api, ERR_MSG, event.threadID, event.messageID);
  }
  const lines = [];
  if (locked) lines.push("ID 1 locked.");
  let anyFail = false;
  for (const s of summary) {
    if (s.ok) lines.push(`• ID ${s.id}: Call end .....☠️🚩${s.already ? " (already off)" : ""}`);
    else { anyFail = true; lines.push(`• ID ${s.id}: FAIL`); }
  }
  if (anyFail) lines.push(`\n${ERR_MSG}`);
  return sendMsg(api, lines.join("\n"), event.threadID, event.messageID);
}

module.exports = {
  config: {
    name: "lv",
    aliases: ["gclv", "callend"],
    version: "2.2.0",
    author: "Siyamvirus",
    countDown: 2,
    role: 2,
    shortDescription: "End call for 2-5",
    longDescription: "Leave active call for accounts 2-5. ID 1 locked.",
    category: "Admin",
    guide: "{pn} [2-5|2,3,4,5|all] [name|tid]"
  },
  onStart: async function ({ args, event, api }) {
    return handleLv({ api, event, tokens: args });
  },
  onChat: async function ({ event, api }) {
    if (!event || !event.body || !isAdmin(event.senderID)) return;
    if (api.getCurrentUserID && String(event.senderID) === String(api.getCurrentUserID())) return;
    const m = String(event.body).trim().match(/^lv(?:\s+([\s\S]+))?$/i);
    if (!m) return;
    const tokens = m[1] ? m[1].replace(/\s+/g, " ").trim().split(/\s+/) : [];
    return handleLv({ api, event, tokens });
  }
};
