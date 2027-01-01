// GoatBot V2-compatible isolated worker for War Room.
// Executes the REAL unmodified scripts/cmds/*.js files inside the bot's own cwd.
// Communicates with server.js via newline-delimited JSON on stdin/stdout.

const fs = require("fs");
const path = require("path");
const readline = require("readline");

const BOT_KEY = process.argv[2] === "siyam" ? "siyam" : "prince";
const BOT_DIR = process.argv[3] || (BOT_KEY === "siyam" ? "/root/Siyam7" : "/root/prince7");
const UPLOAD_DIR = process.argv[4] || "/root/war_room/uploads";
const DB_FILE = process.argv[5] || `/root/war_room/bot_db_${BOT_KEY}.json`;

try { fs.mkdirSync(UPLOAD_DIR, { recursive: true }); } catch {}

// Ensure Node resolves packages (axios, fs-extra, canvas, moment-timezone, etc.) from the bot's own node_modules
const botNodeModules = path.join(BOT_DIR, "node_modules");
if (!module.paths.includes(botNodeModules)) {
  module.paths.unshift(botNodeModules);
}

// Keep stdout clean for JSONL protocol; redirect console logs to stderr
const origStdoutWrite = process.stdout.write.bind(process.stdout);
function emit(obj) {
  try {
    origStdoutWrite(JSON.stringify(obj) + "\n");
  } catch (e) {
    process.stderr.write("[bot_worker emit err] " + e.message + "\n");
  }
}

// Change cwd to the actual bot folder so process.cwd() matches real pm2 execution
try { process.chdir(BOT_DIR); } catch (e) {
  emit({ type: "error", error: "Failed to chdir to " + BOT_DIR + ": " + e.message });
}
console.log = (...a) => process.stderr.write(`[${BOT_KEY}] ` + a.map(String).join(" ") + "\n");
console.info = console.log;
console.warn = (...a) => process.stderr.write(`[${BOT_KEY} WARN] ` + a.map(String).join(" ") + "\n");
console.error = (...a) => process.stderr.write(`[${BOT_KEY} ERR] ` + a.map(String).join(" ") + "\n");

// Load repo config.json safely
let config = { prefix: "!", nickNameBot: BOT_KEY === "siyam" ? "Siyam7" : "Prince7", adminBot: ["warroom_admin"], language: "en", timeZone: "Asia/Dhaka" };
const cfgPath = path.join(BOT_DIR, "config.json");
if (fs.existsSync(cfgPath)) {
  try {
    config = Object.assign(config, JSON.parse(fs.readFileSync(cfgPath, "utf8")));
  } catch (e) {
    console.error("Failed to read config.json:", e.message);
  }
}

const ADMIN_UID = String((Array.isArray(config.adminBot) && config.adminBot[0]) || "warroom_admin");
const THREAD_ID = "warroom_" + BOT_KEY;

// Lightweight persistent JSON DB for usersData / threadsData
function loadDb() {
  try {
    if (fs.existsSync(DB_FILE)) return JSON.parse(fs.readFileSync(DB_FILE, "utf8"));
  } catch {}
  return { users: {}, threads: {} };
}
function saveDb(dbObj) {
  try { fs.writeFileSync(DB_FILE, JSON.stringify(dbObj, null, 2)); } catch {}
}
const db = loadDb();

function ensureUser(uid) {
  uid = String(uid || ADMIN_UID);
  if (!db.users[uid]) {
    db.users[uid] = {
      userID: uid,
      name: BOT_KEY === "siyam" ? "Siyam" : "Prince",
      gender: 2,
      vanity: "",
      exp: 100,
      money: 1000,
      banned: { status: false },
      settings: {},
      data: {},
    };
  }
  return db.users[uid];
}
function ensureThread(tid) {
  tid = String(tid || THREAD_ID);
  if (!db.threads[tid]) {
    db.threads[tid] = {
      threadID: tid,
      threadName: (BOT_KEY === "siyam" ? "Siyam7" : "Prince7") + " War Room",
      adminIDs: [ADMIN_UID],
      members: [{ userID: ADMIN_UID, name: ensureUser(ADMIN_UID).name, inGroup: true, count: 0 }],
      data: { prefix: config.prefix || "!" },
      settings: {},
      banned: { status: false },
    };
  }
  return db.threads[tid];
}
ensureUser(ADMIN_UID);
ensureThread(THREAD_ID);

function getNested(obj, dotPath) {
  if (!dotPath) return obj;
  return String(dotPath).split(".").reduce((acc, k) => (acc && acc[k] !== undefined ? acc[k] : undefined), obj);
}
function setNested(obj, dotPath, val) {
  const parts = String(dotPath).split(".");
  let cur = obj;
  for (let i = 0; i < parts.length - 1; i++) {
    if (!cur[parts[i]] || typeof cur[parts[i]] !== "object") cur[parts[i]] = {};
    cur = cur[parts[i]];
  }
  cur[parts[parts.length - 1]] = val;
}

const usersData = {
  async get(uid, key) {
    const u = ensureUser(uid);
    return key ? getNested(u, key) : u;
  },
  async getName(uid) {
    return ensureUser(uid).name;
  },
  async getAll() {
    return Object.values(db.users);
  },
  async set(uid, data, pathKey) {
    const u = ensureUser(uid);
    if (pathKey) setNested(u, pathKey, data);
    else if (data && typeof data === "object") Object.assign(u, data);
    syncDbArrays();
    saveDb(db);
    return u;
  },
  async addMoney(uid, amount) {
    const u = ensureUser(uid);
    u.money = (Number(u.money) || 0) + Number(amount || 0);
    syncDbArrays();
    saveDb(db);
    return u.money;
  },
  async refreshInfo(uid) { return ensureUser(uid); },
  async create(uid, data) {
    const u = Object.assign(ensureUser(uid), data || {});
    syncDbArrays();
    saveDb(db);
    return u;
  },
};

const threadsData = {
  async get(tid, key) {
    const t = ensureThread(tid);
    const val = key ? getNested(t, key) : t;
    if (key === "data.shortcut" && !Array.isArray(val)) return [];
    return val;
  },
  async getAll() {
    return Object.values(db.threads);
  },
  async set(tid, data, pathKey) {
    const t = ensureThread(tid);
    if (pathKey) setNested(t, pathKey, data);
    else if (data && typeof data === "object") Object.assign(t, data);
    syncDbArrays();
    saveDb(db);
    return t;
  },
  async refreshInfo(tid) { return ensureThread(tid); },
  async create(tid, data) {
    const t = Object.assign(ensureThread(tid), data || {});
    syncDbArrays();
    saveDb(db);
    return t;
  },
};

// GoatBot globals
global.GoatBot = {
  config,
  configCommands: { envGlobal: {}, envCommands: {}, envEvents: {}, commandUnload: [], commandEventUnload: [] },
  commands: new Map(),
  aliases: new Map(),
  eventCommands: new Map(),
  onReply: new Map(),
  onReaction: new Map(),
  onChat: [],
  onFirstChat: [],
  onAnyEvent: [],
  envGlobal: {},
  envCommands: {},
  envEvents: {},
  Listening: null,
  startTime: Date.now(),
};

global.db = {
  allUserData: Object.values(db.users),
  allThreadData: Object.values(db.threads),
  usersData,
  threadsData,
};
function syncDbArrays() {
  global.db.allUserData = Object.values(db.users);
  global.db.allThreadData = Object.values(db.threads);
}

global.client = {
  dirConfig: cfgPath,
  dirConfigCommands: path.join(BOT_DIR, "configCommands.json"),
  countDown: {},
  cache: {},
  database: { usersData, threadsData },
};

global.temp = {
  createThreadData: [],
  createUserData: [],
  contentScripts: { cmds: {}, events: {} },
};

function getPrefix(tid) {
  const t = db.threads[String(tid || THREAD_ID)];
  const p = t && t.data && t.data.prefix;
  return p || config.prefix || "!";
}

async function getStreamFromURL(url, pathName) {
  let axios;
  try { axios = require("axios"); } catch { return null; }
  const res = await axios.get(url, { responseType: "stream", timeout: 30000 });
  if (pathName && res.data) res.data.path = pathName;
  return res.data;
}

global.utils = {
  getPrefix,
  getText(head, key, ...args) {
    let str = String(key || head || "");
    args.forEach((v, i) => { str = str.replace(new RegExp(`%${i + 1}`, "g"), String(v)); });
    return str;
  },
  getStreamFromURL,
  getStreamFromUrl: getStreamFromURL,
  randomString(len = 10) {
    const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
    let out = "";
    for (let i = 0; i < len; i++) out += chars[Math.floor(Math.random() * chars.length)];
    return out;
  },
  convertTime(ms) {
    const s = Math.floor(ms / 1000);
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    return `${d}d ${h}h ${m}m ${sec}s`;
  },
  removeHomeDir(p) { return String(p || "").replace(BOT_DIR, ""); },
  findUid: async (url) => {
    const m = String(url || "").match(/(\d{6,})/);
    return m ? m[1] : null;
  },
  getExtFromMimeType(mt) {
    const map = { "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp", "video/mp4": "mp4", "video/webm": "webm", "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/ogg": "ogg", "audio/wav": "wav" };
    return map[mt] || "bin";
  },
  log: {
    info: (...a) => console.log(...a),
    warn: (...a) => console.warn(...a),
    err: (...a) => console.error(...a),
    error: (...a) => console.error(...a),
    success: (...a) => console.log(...a),
    master: (...a) => console.log(...a),
  },
  message: () => ({}),
  loading: { info: () => {}, err: () => {}, warn: () => {} },
};

function extFromNameOrBuf(nameHint, buf) {
  const m = String(nameHint || "").match(/\.(mp4|webm|mov|mkv|mp3|m4a|ogg|wav|jpg|jpeg|png|gif|webp)$/i);
  if (m) return "." + m[1].toLowerCase();
  if (buf && buf.length >= 12) {
    if (buf[0] === 0xff && buf[1] === 0xd8) return ".jpg";
    if (buf[0] === 0x89 && buf[1] === 0x50 && buf[2] === 0x4e && buf[3] === 0x47) return ".png";
    if (buf.slice(0, 3).toString("ascii") === "GIF") return ".gif";
    if (buf.slice(0, 4).toString("ascii") === "RIFF" && buf.slice(8, 12).toString("ascii") === "WEBP") return ".webp";
    if (buf.slice(4, 8).toString("ascii") === "ftyp") return ".mp4";
    if (buf.slice(0, 3).toString("ascii") === "ID3" || (buf[0] === 0xff && (buf[1] & 0xe0) === 0xe0)) return ".mp3";
    if (buf.slice(0, 4).toString("ascii") === "OggS") return ".ogg";
    if (buf.slice(0, 4).toString("ascii") === "RIFF" && buf.slice(8, 12).toString("ascii") === "WAVE") return ".wav";
  }
  return ".bin";
}
function kindFromExt(ext) {
  if (/^\.(mp4|webm|mov|mkv)$/i.test(ext)) return "video";
  if (/^\.(mp3|m4a|ogg|wav)$/i.test(ext)) return "audio";
  if (/^\.(jpg|jpeg|png|gif|webp)$/i.test(ext)) return "image";
  return "file";
}

function persistOneAttachment(att) {
  return new Promise((resolve) => {
    if (!att) return resolve(null);
    const id = "b" + Date.now() + Math.random().toString(16).slice(2, 6);
    if (Buffer.isBuffer(att)) {
      const ext = extFromNameOrBuf("", att);
      const fn = id + ext;
      const fp = path.join(UPLOAD_DIR, fn);
      try {
        fs.writeFileSync(fp, att);
        return resolve({ url: "/uploads/" + fn, name: fn, kind: kindFromExt(ext), sizeKB: Math.round(att.length / 1024) });
      } catch { return resolve(null); }
    }
    if (typeof att === "string" && fs.existsSync(att)) {
      try {
        const ext = extFromNameOrBuf(att, null);
        const fn = id + ext;
        const fp = path.join(UPLOAD_DIR, fn);
        fs.copyFileSync(att, fp);
        const sz = fs.statSync(fp).size;
        return resolve({ url: "/uploads/" + fn, name: path.basename(att).slice(0, 60), kind: kindFromExt(ext), sizeKB: Math.round(sz / 1024) });
      } catch { return resolve(null); }
    }
    if (att && typeof att.pipe === "function") {
      const nameHint = att.path ? String(att.path) : "";
      const chunks = [];
      let total = 0;
      const maxBytes = 150 * 1024 * 1024;
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        if (!chunks.length) return resolve(null);
        const buf = Buffer.concat(chunks);
        const ext = extFromNameOrBuf(nameHint, buf);
        const fn = id + ext;
        const fp = path.join(UPLOAD_DIR, fn);
        try {
          fs.writeFileSync(fp, buf);
          return resolve({ url: "/uploads/" + fn, name: (nameHint ? path.basename(nameHint) : fn).slice(0, 60), kind: kindFromExt(ext), sizeKB: Math.round(buf.length / 1024) });
        } catch { return resolve(null); }
      };
      att.on("data", (c) => {
        if (done) return;
        const b = Buffer.isBuffer(c) ? c : Buffer.from(c);
        total += b.length;
        if (total <= maxBytes) chunks.push(b);
      });
      att.on("end", finish);
      att.on("close", finish);
      att.on("error", () => { if (!done) { done = true; resolve(null); } });
      return;
    }
    resolve(null);
  });
}

async function persistAttachments(attField) {
  if (!attField) return [];
  const arr = Array.isArray(attField) ? attField : [attField];
  const out = [];
  for (const item of arr) {
    const saved = await persistOneAttachment(item);
    if (saved) out.push(saved);
  }
  return out;
}

function makeLangHelper(cmd) {
  const lang = config.language || "en";
  return function getLang(key, ...args) {
    const dict = (cmd && cmd.langs && (cmd.langs[lang] || cmd.langs.en)) || {};
    let str = dict[key] !== undefined ? String(dict[key]) : String(key || "");
    args.forEach((v, i) => { str = str.replace(new RegExp(`%${i + 1}`, "g"), String(v)); });
    return str;
  };
}

function makeApi(activeReqId, sentTracker) {
  const sendMessage = async (msg, threadID, callbackOrReply, replyToMaybe) => {
    let cb = null;
    if (typeof callbackOrReply === "function") cb = callbackOrReply;
    else if (typeof replyToMaybe === "function") cb = replyToMaybe;

    const text = typeof msg === "string" ? msg : String((msg && msg.body) || "");
    const attField = msg && typeof msg === "object" ? msg.attachment : null;
    const mediaList = await persistAttachments(attField);
    const media = mediaList.length ? mediaList[0] : null;
    const msgID = "bm" + Date.now() + Math.random().toString(16).slice(2, 6);
    const info = { messageID: msgID, threadID: threadID || THREAD_ID, timestamp: Date.now() };
    sentTracker.count++;
    if (!text.trim() && !media && !mediaList.length) {
      if (cb) { try { cb(null, info); } catch {} }
      return info;
    }
    emit({ type: "bot_message", reqId: activeReqId, msgID, text, media, mediaList });
    if (cb) {
      try { cb(null, info); } catch {}
    }
    return info;
  };

  const api = {
    sendMessage,
    editMessage: (body, messageID, cb) => {
      const text = typeof body === "string" ? body : String((body && body.body) || "");
      emit({ type: "bot_edit", reqId: activeReqId, msgID: messageID, text });
      if (typeof cb === "function") cb(null, { messageID });
      return Promise.resolve({ messageID });
    },
    unsendMessage: (messageID, cb) => {
      emit({ type: "bot_unsend", reqId: activeReqId, msgID: messageID });
      if (typeof cb === "function") cb(null);
      return Promise.resolve();
    },
    setMessageReaction: (emoji, messageID, cb) => {
      emit({ type: "bot_react", reqId: activeReqId, msgID: messageID, emoji: String(emoji || "") });
      if (typeof cb === "function") cb(null);
      return Promise.resolve();
    },
    getCurrentUserID: () => ADMIN_UID,
    getUserInfo: async (ids, cb) => {
      const list = Array.isArray(ids) ? ids : [ids];
      const res = {};
      for (const id of list) {
        const u = ensureUser(id);
        res[String(id)] = { name: u.name, firstName: u.name, vanity: u.vanity || "", thumbSrc: "", profileUrl: "", gender: u.gender || 2 };
      }
      if (typeof cb === "function") cb(null, res);
      return res;
    },
    getThreadInfo: async (tid, cb) => {
      const t = ensureThread(tid);
      const info = {
        threadID: t.threadID,
        threadName: t.threadName,
        adminIDs: (t.adminIDs || [ADMIN_UID]).map((id) => ({ id })),
        participantIDs: [ADMIN_UID],
        userInfo: [{ id: ADMIN_UID, name: ensureUser(ADMIN_UID).name, gender: "MALE" }],
        messageCount: 1,
        isGroup: true,
        emoji: "🖤",
      };
      if (typeof cb === "function") cb(null, info);
      return info;
    },
    getThreadList: async (limit, ts, tags, cb) => {
      const info = [await api.getThreadInfo(THREAD_ID)];
      if (typeof cb === "function") cb(null, info);
      return info;
    },
    markAsRead: () => {},
    sendTypingIndicator: () => {},
    changeNickname: (nick, tid, uid, cb) => { if (typeof cb === "function") cb(null); },
    removeUserFromGroup: async () => { throw new Error("Facebook Group Admin API required (browser-only mode)"); },
    addUserToGroup: async () => { throw new Error("Facebook Group Admin API required (browser-only mode)"); },
    changeThreadImage: async () => { throw new Error("Facebook Group Admin API required (browser-only mode)"); },
    setTitle: async () => { throw new Error("Facebook Group Admin API required (browser-only mode)"); },
    changeGroupImage: async () => { throw new Error("Facebook Group Admin API required (browser-only mode)"); },
  };
  return api;
}

const CMDS_DIR = path.join(BOT_DIR, "scripts", "cmds");
const loadErrors = [];

function loadAllCommands() {
  if (!fs.existsSync(CMDS_DIR)) {
    emit({ type: "ready", loaded: 0, aliases: 0, errors: ["cmds dir missing: " + CMDS_DIR] });
    return;
  }
  const files = fs.readdirSync(CMDS_DIR).filter((f) => f.endsWith(".js") && !f.endsWith(".eg.js")).sort();
  for (const file of files) {
    const full = path.join(CMDS_DIR, file);
    try {
      const mod = require(full);
      if (!mod || !mod.config || !mod.config.name) continue;
      const name = String(mod.config.name).toLowerCase();
      global.GoatBot.commands.set(name, mod);
      if (Array.isArray(mod.config.aliases)) {
        for (const al of mod.config.aliases) {
          if (al) global.GoatBot.aliases.set(String(al).toLowerCase(), name);
        }
      }
      if (typeof mod.onChat === "function") global.GoatBot.onChat.push(name);
    } catch (e) {
      loadErrors.push(`${file}: ${e && e.message ? e.message.split("\n")[0] : String(e)}`);
    }
  }
  emit({
    type: "ready",
    bot: BOT_KEY,
    loaded: global.GoatBot.commands.size,
    aliases: global.GoatBot.aliases.size,
    onChat: global.GoatBot.onChat.length,
    errorCount: loadErrors.length,
    errors: loadErrors.slice(0, 20),
  });
}

function buildAttachmentsFromMedia(media) {
  if (!media || !media.url) return [];
  const fn = path.basename(decodeURIComponent(String(media.url)));
  const fp = path.join(UPLOAD_DIR, fn);
  const type = media.kind === "video" ? "video" : (media.kind === "audio" ? "audio" : "photo");
  return [{
    type,
    url: fs.existsSync(fp) ? ("file://" + fp) : media.url,
    path: fs.existsSync(fp) ? fp : null,
    filename: media.name || fn,
    previewUrl: media.url,
    largePreviewUrl: media.url,
  }];
}

function isEmptyFn(fn) {
  if (typeof fn !== "function") return true;
  const s = fn.toString().replace(/\s+/g, "");
  return /^async\s*function\s*\([^)]*\)\s*\{\s*\}$/.test(s) || /^async\s*\([^)]*\)\s*=>\s*\{\s*\}$/.test(s) || /^function\s*\([^)]*\)\s*\{\s*\}$/.test(s) || /^\([^)]*\)\s*=>\s*\{\s*\}$/.test(s);
}


const SIYAM_BOSS_REPLIES = [
  "╭•┄┅════❁🌺❁════┅┄•╮\n\n✢━━━━━━━━━━━━━━━✢\n●───༆ কেউ সিয়াম বসের  বউকে দেখছো নি সিয়াম বস তার বউকে খুজে পাচ্ছে না 👻😩😑\n\n╰•┄┅════❁🌺❁════┅┄•╯\n✢━━━━━━━━━━━━━━━✢",
  "╭•┄┅════❁🌺❁════┅┄•╮\n\n✢━━━━━━━━━━━━━━━✢\n⸙//ফেসবুকে একটা বিন নাই এজন্য সিয়াম বস ফেসবুকে নাগিনদের ধরতে পারছে না 🐸🐷🐍\n\n\n╰•┄┅════❁🌺❁════┅┄•╯\n✢━━━━━━━━━━━━━━━✢",
  "╭•┄┅════❁🌺❁════┅┄•╮\n\n✢━━━━━━━━━━━━━━━✢\n⸙//সিয়াম বসের নেতৃত্বে আমি আজ ও সিঙ্গেল___🐸😑🐍🐷\n\n\n╰•┄┅════❁🌺❁════┅┄•╯\n\n✢━━━━━━━━━━━━━━━✢",
  "😎😁😁😁বাংলা চটি হিসাব অনুযায়ী ২০০৭ নাম্বার পৃষ্ঠায় লেখা হয়েছিল কি লেখা হয়েছিল এটা এখনো জানা যায়নি কেন জানা যায়নি এটার কারণও দেওয়া হয়নি বাংলা চটি হিসাবে কিন্তু বাংলা চটি হিসেবে এটা কেন পাওয়া যায়নি এটা নিয়ে অনেক বক্তব্য শুরু হয়েছিল কি কারণে শুরু হয়েছিল এটা 2003 নাম্বার পৃষ্ঠায় লিখতে গিয়ে ২০০১ পৃষ্ঠায় লেখা হয়ে যায় কি কারনেই ভুলটা হয়েছিল সেটা দেখতে চোখ রাখুন সিয়াম ভাইয়ের বাংলা হিসাব ৬১ নং কবিতার লাইনে 😌✨",
  "\\- সিয়াম বস তার হবু বউকে নিয়ে ঘুরতে গেছে - 😎😐🥹\n\nবসের ৭টা না ১০ টা না‌ ১ টাই বউ তাও আবার শুধুমাত্র চটি গল্পে বাস্তবে আর না 😝🥺🌝",
  "- সিয়াম boss  তার future বউকে নিয়ে market এ🫠\nবউ বলে, আমার কি লাগে? সিয়াম বস বললো কি চাও তুমি তোমাকে তাই দিবো 🥺\n বসের বউ বললো আমার পুরা মার্কেট চাই সিয়াম বস তার বন্ধু আলীকে কল দিয়ে বলে বন্ধু এটা কি মেয়ে ঠিক করেছিস 😭😭",
  "বস সিয়াম এবং আলী - বের হয়েছে বন্ধু রকির জিএফ খুঁজতে বন্ধু রকির ফিউচার জিএফ এখনো পাওয়া যায়নি কেউ হলে লাইন‌্ দিয়ে বসে‌ থাক 😎😁😝"
];
let siyamReplyIdx = 0;

async function handleIncoming(msg) {
  const { reqId, text, media, replyTo, userMsgId } = msg;
  const body = String(text || "");
  const trimmed = body.trim();
  const sentTracker = { count: 0 };
  const api = makeApi(reqId, sentTracker);
  const prefix = getPrefix(THREAD_ID);

  const event = {
    type: replyTo ? "message_reply" : "message",
    senderID: ADMIN_UID,
    threadID: THREAD_ID,
    messageID: userMsgId || ("um" + Date.now()),
    body,
    args: trimmed ? trimmed.split(/\s+/) : [],
    mentions: {},
    attachments: buildAttachmentsFromMedia(media),
    messageReply: replyTo ? {
      messageID: replyTo.id || "rm0",
      body: String(replyTo.text || ""),
      senderID: ADMIN_UID,
      attachments: buildAttachmentsFromMedia(replyTo.media),
    } : undefined,
    isGroup: true,
    timestamp: Date.now(),
  };

  const message = {
    reply: (b, cb) => api.sendMessage(b, event.threadID, cb, event.messageID),
    send: (b, cb) => api.sendMessage(b, event.threadID, cb),
    reaction: (emoji, mid, cb) => api.setMessageReaction(emoji, mid || event.messageID, cb),
    unsend: (mid, cb) => api.unsendMessage(mid || event.messageID, cb),
    SyntaxError: async () => api.sendMessage("Invalid syntax. Check command guide.", event.threadID, event.messageID),
  };

  const baseCtx = {
    api,
    event,
    message,
    role: 2,
    usersData,
    threadsData,
    userModel: null,
    threadModel: null,
    envCommands: global.GoatBot.envCommands,
    envGlobal: global.GoatBot.envGlobal,
    envEvents: global.GoatBot.envEvents,
    getPrefix,
    globalData: null,
    dashBoardData: null,
  };

  try {
    // 1. onReply handler when replying to a bot prompt
    if (replyTo && replyTo.id && global.GoatBot.onReply.has(replyTo.id)) {
      const repData = global.GoatBot.onReply.get(replyTo.id);
      const repCmd = global.GoatBot.commands.get(String(repData.commandName || "").toLowerCase());
      if (repCmd && typeof repCmd.onReply === "function") {
        await repCmd.onReply(Object.assign({}, baseCtx, {
          args: trimmed ? trimmed.split(/\s+/) : [],
          commandName: repData.commandName,
          Reply: repData,
          getLang: makeLangHelper(repCmd),
        }));
        emit({ type: "done", reqId, sent: sentTracker.count });
        return;
      }
    }

    // 2. Prefixed command (exact repo name or alias)
    if (trimmed.startsWith(prefix)) {
      const withoutPrefix = trimmed.slice(prefix.length).trim();
      const parts = withoutPrefix.split(/\s+/);
      const rawName = (parts[0] || "").toLowerCase();
      const args = parts.slice(1);
      const canonical = global.GoatBot.commands.has(rawName)
        ? rawName
        : global.GoatBot.aliases.get(rawName);
      if (canonical && global.GoatBot.commands.has(canonical)) {
        const cmd = global.GoatBot.commands.get(canonical);
        const ctx = Object.assign({}, baseCtx, {
          args,
          commandName: rawName,
          getLang: makeLangHelper(cmd),
        });
        if (typeof cmd.onStart === "function" && !isEmptyFn(cmd.onStart)) {
          await cmd.onStart(ctx);
        } else if (typeof cmd.onChat === "function") {
          const chatEvent = Object.assign({}, event, { body: withoutPrefix });
          await cmd.onChat(Object.assign({}, ctx, { event: chatEvent }));
        }
        emit({ type: "done", reqId, sent: sentTracker.count, cmd: canonical, invoked: rawName });
        return;
      }
    }

    // 3a. Exact Siyam7 sequential replies when someone sends "bot" or "👍"
    if (BOT_KEY === "siyam" && (trimmed === "👍" || /^(bot|bby|baby|jan|babu|janu)$/i.test(trimmed))) {
      const rep = SIYAM_BOSS_REPLIES[siyamReplyIdx % SIYAM_BOSS_REPLIES.length];
      siyamReplyIdx++;
      await api.sendMessage(rep, event.threadID, event.messageID);
      emit({ type: "done", reqId, sent: sentTracker.count });
      return;
    }

    // 3. onChat handlers (for no-prefix commands like info, owner, os, bby/baby/bot, etc.)
    if (trimmed) {
      for (const name of global.GoatBot.onChat) {
        const cmd = global.GoatBot.commands.get(name);
        if (!cmd || typeof cmd.onChat !== "function") continue;
        try {
          await cmd.onChat(Object.assign({}, baseCtx, {
            args: trimmed.split(/\s+/),
            commandName: name,
            getLang: makeLangHelper(cmd),
          }));
        } catch (e) {
          console.error(`onChat(${name}) err:`, e.message);
        }
        if (sentTracker.count > 0) break;
      }
    }

    emit({ type: "done", reqId, sent: sentTracker.count });
  } catch (e) {
    emit({ type: "bot_message", reqId, msgID: "be" + Date.now(), text: "Error: " + (e && e.message ? e.message : String(e)), media: null, mediaList: [] });
    emit({ type: "done", reqId, sent: sentTracker.count + 1 });
  }
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", (line) => {
  const s = line.trim();
  if (!s) return;
  let msg;
  try { msg = JSON.parse(s); } catch { return; }
  if (msg.type === "cmd") {
    handleIncoming(msg);
  } else if (msg.type === "list") {
    const list = Array.from(global.GoatBot.commands.entries()).map(([name, mod]) => ({
      name,
      aliases: Array.isArray(mod.config && mod.config.aliases) ? mod.config.aliases : [],
      category: (mod.config && mod.config.category) || "",
      hasOnChat: typeof mod.onChat === "function",
    }));
    emit({ type: "list_res", reqId: msg.reqId, prefix: getPrefix(THREAD_ID), total: list.length, commands: list, errors: loadErrors });
  } else if (msg.type === "ping") {
    emit({ type: "pong", reqId: msg.reqId, loaded: global.GoatBot.commands.size });
  }
});

process.on("unhandledRejection", (e) => console.error("unhandledRejection:", e && e.message ? e.message : e));
process.on("uncaughtException", (e) => console.error("uncaughtException:", e && e.message ? e.message : e));

loadAllCommands();
