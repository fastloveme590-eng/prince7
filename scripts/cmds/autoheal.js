"use strict";
const fs = require("fs");
const path = require("path");
const { execFile } = require("child_process");

const ROOT_DIR = fs.existsSync("/root/prince7/auto_heal.py") ? "/root/prince7" : path.resolve(__dirname, "..", "..");
const CFG_FILE = path.join(ROOT_DIR, "autoheal_config.json");
const PY_HEAL = path.join(ROOT_DIR, "auto_heal.py");

function atomicWriteJson(fp, obj) {
  const tmp = fp + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2) + "\n", "utf8");
  fs.renameSync(tmp, fp);
}

function readCfg() {
  const def = { enabled: false, protected_ids: [1], allowed_ids: [5], ram_mb_limit: 1536, total_anon_mb_limit: 1800, ram_pressure_bot_mb: 1100, mem_avail_floor_mb: 700, cpu_pct_limit: 95, cpu_streak_required: 4, min_uptime_sec: 600, cooldown_sec: 1800, global_gap_sec: 300, max_restarts_per_hour: 2 };
  try { if (fs.existsSync(CFG_FILE)) return { ...def, ...JSON.parse(fs.readFileSync(CFG_FILE, "utf8")) }; } catch (_) {}
  return def;
}

function setTimer(on) {
  return new Promise((resolve) => {
    execFile("systemctl", [on ? "enable" : "disable", "--now", "auto-heal.timer"], { timeout: 10000 }, (err, out, serr) => {
      resolve({ ok: !err, err: err ? String(serr || err.message).trim() : "" });
    });
  });
}

function runHeal(args, timeout = 25000) {
  return new Promise((resolve) => {
    execFile("python3", [PY_HEAL, ...args], { cwd: ROOT_DIR, timeout, maxBuffer: 2 * 1024 * 1024 }, (err, stdout, stderr) => {
      const out = String(stdout || "").trim();
      const lines = out ? out.split("\n") : [];
      try { resolve(JSON.parse(lines[lines.length - 1] || "")); }
      catch (_) { resolve({ ok: false, error: (err && err.message) || String(stderr || out || "unknown error") }); }
    });
  });
}

module.exports = {
  config: {
    name: "autoheal",
    aliases: ["ah", "aheal"],
    version: "2.1.0",
    author: "Siyamvirus",
    countDown: 2,
    role: 2,
    shortDescription: "Auto-heal ON/OFF & status (ID 1 permanently locked)",
    longDescription: "Control isolated rolling auto-restart + auto-rejoin for IDs 2-5 while keeping ID 1 locked.",
    category: "Admin",
    guide: "{pn} status | enable | disable | url <2-5> [link] | test <2-5> | ids <2,3,4,5>"
  },
  onStart: async function ({ args, message, event, api }) {
    const reply = (text) => message && typeof message.reply === "function" ? message.reply(text) : api.sendMessage(text, event.threadID, event.messageID);
    const sub = String(args[0] || "status").toLowerCase();

    if (["enable", "on", "start", "resume"].includes(sub)) {
      const cfg = readCfg();
      cfg.enabled = true;
      cfg.protected_ids = Array.from(new Set([...(cfg.protected_ids || []), 1]));
      atomicWriteJson(CFG_FILE, cfg);
      const t = await setTimer(true);
      return reply(`AUTO-HEAL ON (Timer: ${t.ok ? "ON" : "ERR"})\n• Allowed: [${(cfg.allowed_ids || []).join(", ")}]\n• ID 1: LOCKED\n• Limit: RAM ${cfg.ram_mb_limit}M (Sys<${cfg.mem_avail_floor_mb}M -> ${cfg.ram_pressure_bot_mb}M) | CPU ${cfg.cpu_pct_limit}% x${cfg.cpu_streak_required}`);
    }
    if (["disable", "off", "stop", "pause"].includes(sub)) {
      const cfg = readCfg();
      cfg.enabled = false;
      atomicWriteJson(CFG_FILE, cfg);
      const t = await setTimer(false);
      return reply(`AUTO-HEAL OFF (Timer: ${t.ok ? "OFF" : "ERR"})। কোনো আইডিই নিজে থেকে রিস্টার্ট নেবে না।`);
    }
    if (sub === "ids") {
      const raw = String(args[1] || "").split(",").map((x) => parseInt(x.trim(), 10)).filter((n) => [2, 3, 4, 5].includes(n));
      if (!raw.length) return reply("ব্যবহার: !autoheal ids 2,3,4,5 (ID 1 সবসময় লক থাকবে)");
      const cfg = readCfg();
      cfg.allowed_ids = Array.from(new Set(raw));
      cfg.protected_ids = [1];
      atomicWriteJson(CFG_FILE, cfg);
      return reply(`Allowed IDs আপডেট: [${cfg.allowed_ids.join(", ")}] (ID 1: LOCKED)`);
    }
    if (sub === "url") {
      const id = parseInt(args[1], 10);
      if (id === 1) return reply("ID 1 স্থায়ীভাবে লকড।");
      if (![2, 3, 4, 5].includes(id)) return reply("ব্যবহার: !autoheal url <2-5> [link]");
      if (!args[2]) {
        const res = await runHeal(["--url-show", String(id)], 10000);
        if (!res.ok) return reply(`❌ ${res.error}`);
        const s = res.saved || {};
        return reply(`ID ${id} URL:\n• Thread: ${s.thread_url || "নেই"}\n• Call: ${s.call_url || "নেই"}`);
      }
      const res = await runHeal(["--url-set", String(id), args.slice(2).join(" ")], 10000);
      return res.ok ? reply(`✅ ID ${id} গ্রুপ URL সেভ হয়েছে:\n${res.saved.thread_url || res.saved.call_url}`) : reply(`❌ ${res.error}`);
    }
    if (sub === "test") {
      const id = parseInt(args[1], 10);
      if (id === 1) return reply("⛔ ID 1 স্থায়ীভাবে লকড!");
      if (![2, 3, 4, 5].includes(id)) return reply("ব্যবহার: !autoheal test <2-5>");
      await reply(`⏳ ID ${id} টেস্ট চলছে (রিস্টার্ট -> জয়েন -> ২০ সেকেন্ড যাচাই)...`);
      const res = await runHeal(["--force-id", String(id)], 220000);
      if (res.ok) return reply(`✅ ID ${id} টেস্ট সফল!\n• btn1: ${res.btn1 || "-"} | btn2: ${res.btn2 || "-"}\n• 20s কলে স্থির: YES (${res.verify_reason})`);
      return reply(`⚠️ ID ${id} টেস্ট অসম্পূর্ণ:\n${JSON.stringify(res).slice(0, 500)}`);
    }

    const st = await runHeal(["--status"], 35000);
    if (!st.ok) return reply(`❌ স্ট্যাটাস এরর: ${st.error}`);
    const cfg = st.config;
    const lines = [`AUTO-HEAL: ${cfg.enabled ? "ON" : "OFF"} | ID 1: LOCKED | Free:${st.mem_avail_mb}M`, `Allowed: [${cfg.allowed_ids.join(", ")}] | Limit: ${cfg.ram_mb_limit}M / CPU ${cfg.cpu_pct_limit}% x${cfg.cpu_streak_required}`];
    for (const bid of st.configured_ids) {
      const b = st.bots[String(bid)];
      const upM = Math.floor((b.uptime_sec || 0) / 60);
      const hb = b.hb_age === null || b.hb_age === undefined ? "HB:-" : `HB:${b.hb_age}s`;
      const callT = b.ipc_ok ? (b.in_call ? "CALL:YES" : "CALL:NO") : "IPC:FAIL";
      lines.push(`• ID ${bid}: ${b.running ? `${b.rss_mb}M | ${b.cpu_pct}% | ${upM}m | ${hb} | ${callT}` : "STOPPED"} | URL:${b.has_thread_url ? "OK" : "MISSING"}`);
    }
    if (st.last_event) lines.push(`Last: ID ${st.last_event.id} stayed20s=${st.last_event.stayed_20s} (${st.last_event.verify_reason || ""})`);
    return reply(lines.join("\n"));
  }
};
