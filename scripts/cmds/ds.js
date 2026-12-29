"use strict";
const fs = require("fs");
const path = require("path");
const { execFile } = require("child_process");

const ROOT_DIR = fs.existsSync("/root/prince7/auto_heal.py") ? "/root/prince7" : path.resolve(__dirname, "..", "..");
const PY_HEAL = path.join(ROOT_DIR, "auto_heal.py");
const ALIAS_FILE = path.join(ROOT_DIR, "gc_aliases.json");
const ERR_MSG = "Contract siyam virus fixed eroor : 01940984562";
let isRunning = false;

function readAliases() {
  try { if (fs.existsSync(ALIAS_FILE)) return JSON.parse(fs.readFileSync(ALIAS_FILE, "utf8")); } catch (_) {}
  return {};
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

function runHeal(args, timeout = 240000) {
  return new Promise((resolve) => {
    execFile("python3", [PY_HEAL, ...args], { cwd: ROOT_DIR, timeout, maxBuffer: 2 * 1024 * 1024 }, (err, stdout, stderr) => {
      const out = String(stdout || "").trim();
      const lines = out ? out.split("\n") : [];
      try { resolve(JSON.parse(lines[lines.length - 1] || "")); }
      catch (_) { resolve({ ok: false, error: (err && err.message) || String(stderr || out || "unknown error") }); }
    });
  });
}

function sendMsgOnce(api, text, threadID, replyTo) {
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
    if (!api || typeof api.getThreadList !== "function") return resolve(null);
    const timer = setTimeout(() => resolve(null), 5500);
    try {
      api.getThreadList(50, null, ["INBOX"], (err, list) => {
        clearTimeout(timer);
        if (err || !Array.isArray(list)) return resolve(null);
        const nq = norm(query);
        for (const th of list) {
          if (!th || !th.threadID || !th.name || th.isGroup === false) continue;
          if (norm(th.name) === nq) return resolve({ tid: String(th.threadID), name: String(th.name) });
        }
        resolve(null);
      });
    } catch (_) { clearTimeout(timer); resolve(null); }
  });
}

function parseIds(rawArgs) {
  const joined = rawArgs.join(",").replace(/\s+/g, ",");
  const parts = joined.split(",").map((x) => x.trim()).filter(Boolean);
  if (parts.length === 1 && parts[0].toLowerCase() === "all") return { ids: [2, 3, 4, 5], locked: false };
  const ids = [];
  let locked = false;
  for (const p of parts) {
    const n = parseInt(p, 10);
    if (n === 1) { locked = true; continue; }
    if ([2, 3, 4, 5].includes(n) && !ids.includes(n)) ids.push(n);
  }
  return { ids, locked };
}

function parseSaveArgs(tokens, currentTID) {
  if (!tokens.length) return { ids: [2, 3, 4, 5], target: String(currentTID || ""), locked: false };
  const first = String(tokens[0] || "").toLowerCase();
  let ids = [];
  let locked = false;
  let restStart = 1;
  if (first === "all") {
    ids = [2, 3, 4, 5];
  } else if (/^[1-5](,[1-5])*$/.test(first)) {
    for (const part of first.split(",")) {
      const n = parseInt(part, 10);
      if (n === 1) locked = true;
      else if ([2, 3, 4, 5].includes(n) && !ids.includes(n)) ids.push(n);
    }
  } else {
    ids = [2, 3, 4, 5];
    restStart = 0;
  }
  const target = tokens.slice(restStart).join(" ").replace(/\s+/g, " ").trim() || String(currentTID || "");
  return { ids, target, locked };
}

function parseUnpinArgs(tokens) {
  if (!tokens.length) return { error: "usage" };
  const first = String(tokens[0] || "").toLowerCase();
  let ids = [];
  let locked = false;
  if (first === "all") ids = [2, 3, 4, 5];
  else if (/^[1-5](,[1-5])*$/.test(first)) {
    for (const part of first.split(",")) {
      const n = parseInt(part, 10);
      if (n === 1) locked = true;
      else if ([2, 3, 4, 5].includes(n) && !ids.includes(n)) ids.push(n);
    }
  } else return { error: "usage" };
  return { ids, locked };
}

module.exports = {
  config: {
    name: "ds",
    aliases: ["dsrefresh"],
    version: "2.4.0",
    author: "Siyamvirus",
    countDown: 3,
    role: 2,
    shortDescription: "Refresh & save box for 2-5",
    longDescription: "Refresh accounts 2-5 or save a fixed box TID/name. ID 1 locked.",
    category: "Admin",
    guide: "{pn} <2-5|2,3,4,5|all> | {pn} save [id] <tid|name> | {pn} saved | {pn} unpin <id|all>"
  },
  onStart: async function ({ args, event, api }) {
    if (!args.length) {
      return sendMsgOnce(
        api,
        "Usage:\n!ds <2-5|2,3,4,5|all>\n!ds save [id] <tid|name>\n!ds saved\n!ds unpin <id|all>\nID 1 locked.",
        event.threadID,
        event.messageID
      );
    }

    const sub = String(args[0] || "").toLowerCase();

    if (["saved", "list", "show", "pins", "status"].includes(sub)) {
      const res = await runHeal(["--pin-show"], 15000);
      if (!res || !res.ok) return sendMsgOnce(api, ERR_MSG, event.threadID, event.messageID);
      const lines = ["DS saved:", "1: LOCKED"];
      for (const id of ["2", "3", "4", "5"]) {
        const p = (res.pins && res.pins[id]) || {};
        if (p.pinned) {
          const name = p.label && p.label !== p.tid ? `${p.label} (${p.tid})` : (p.tid || p.url);
          lines.push(`${id}: PIN -> ${name}`);
        } else {
          lines.push(`${id}: AUTO -> ${p.tid || "none"}`);
        }
      }
      return sendMsgOnce(api, lines.join("\n"), event.threadID, event.messageID);
    }

    if (["unpin", "clear", "reset", "auto"].includes(sub)) {
      const parsed = parseUnpinArgs(args.slice(1));
      if (parsed.error === "usage") {
        return sendMsgOnce(api, "Usage: !ds unpin <2-5|2,3,4,5|all>", event.threadID, event.messageID);
      }
      const { ids, locked } = parsed;
      if (!ids.length) {
        return sendMsgOnce(api, locked ? "ID 1 locked." : "Usage: !ds unpin <2-5|2,3,4,5|all>", event.threadID, event.messageID);
      }
      const done = [];
      for (const id of ids) {
        const r = await runHeal(["--pin-clear", String(id)], 15000);
        if (r && r.ok) done.push(id);
      }
      if (!done.length) return sendMsgOnce(api, ERR_MSG, event.threadID, event.messageID);
      return sendMsgOnce(api, `Ds: unpin (${done.join(",")}) ok${locked ? " (1 locked)" : ""}`, event.threadID, event.messageID);
    }

    if (["save", "set", "pin"].includes(sub)) {
      const { ids, target, locked } = parseSaveArgs(args.slice(1), event.threadID);
      if (!ids.length) return sendMsgOnce(api, locked ? "ID 1 locked." : "Invalid id (2-5 / all).", event.threadID, event.messageID);
      if (!target) return sendMsgOnce(api, "Give tid or gc name.", event.threadID, event.messageID);

      let resolved = target;
      let label = "";

      if (/^\d{8,}$/.test(target) || /^https?:\/\//.test(target)) {
        resolved = target;
        label = target;
      } else {
        const al = readAliases();
        const nt = norm(target);
        const hitKey = Object.keys(al).find((k) => norm(k) === nt);
        if (hitKey) {
          resolved = String(al[hitKey]);
          label = target;
        } else {
          const apiHit = await resolveExactGroupTID(api, target);
          if (apiHit) {
            resolved = apiHit.tid;
            label = apiHit.name || target;
          } else {
            let found = null;
            for (const fid of ids) {
              const r = await runHeal(["--find-id", String(fid), "--target", target], 60000);
              if (r && r.ok && r.tid) { found = r; break; }
            }
            if (!found) return sendMsgOnce(api, ERR_MSG, event.threadID, event.messageID);
            resolved = String(found.tid);
            label = String(found.matched || target);
          }
        }
      }

      const okIds = [];
      const failIds = [];
      for (const id of ids) {
        const r = await runHeal(["--pin-set", String(id), resolved, "--label", label], 15000);
        if (r && r.ok) okIds.push(id);
        else failIds.push(id);
      }
      if (!okIds.length) return sendMsgOnce(api, ERR_MSG, event.threadID, event.messageID);
      const out = `Ds: save (${okIds.join(",")}) ☠️🚩${locked ? " (1 locked)" : ""}${failIds.length ? `\n${ERR_MSG}` : ""}`;
      return sendMsgOnce(api, out, event.threadID, event.messageID);
    }

    const { ids, locked } = parseIds(args);
    if (!ids.length) return sendMsgOnce(api, locked ? "ID 1 locked." : "Usage: !ds <2-5|2,3,4,5|all>", event.threadID, event.messageID);
    if (isRunning) return sendMsgOnce(api, "Wait, busy...", event.threadID, event.messageID);

    isRunning = true;
    try {
      await sendMsgOnce(
        api,
        `⏳ Account (${ids.join(",")}) reconnecting.............\n\n${ids.join(",")}**\n\n     -1☠️🚩`,
        event.threadID,
        event.messageID
      );

      const results = [];
      for (let i = 0; i < ids.length; i++) {
        const id = ids[i];
        const res = await runHeal(["--force-id", String(id)], 240000);
        results.push({ id, res });
        if (i + 1 < ids.length) await new Promise((r) => setTimeout(r, 3000));
      }

      if (results.length === 1) {
        const { id, res } = results[0];
        if (res && res.ok) {
          const pinNote = res.pinned ? `\n• Group: ${res.pinned_label || res.thread_url}` : "";
          await sendMsgOnce(api, `Account (${id}) Refresh 💥👀 \n• btn1: ${res.btn1 || "-"} | btn2: ${res.btn2 || "-"}\n• 20s continue-☠️💥: YES (${res.verify_reason || "leave_btn"})${pinNote}\n\n\n___ Enjoy 🍷🚩 `, event.threadID, event.messageID);
        } else {
          await sendMsgOnce(api, ERR_MSG, event.threadID, event.messageID);
        }
      } else {
        const lines = [`Refresh (${ids.join(",")}) 💥👀`];
        let anyFail = false;
        for (const { id, res } of results) {
          if (res && res.ok) {
            lines.push(`• Account (${id}): YES (${res.btn1 || "-"} | ${res.verify_reason || "leave_btn"})`);
          } else {
            anyFail = true;
            lines.push(`• Account (${id}): FAIL`);
          }
        }
        if (anyFail) lines.push(`\n${ERR_MSG}`);
        lines.push("\n___ Enjoy 🍷🚩");
        await sendMsgOnce(api, lines.join("\n"), event.threadID, event.messageID);
      }
    } finally {
      isRunning = false;
    }
  }
};
