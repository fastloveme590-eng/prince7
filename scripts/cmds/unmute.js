const { execFile } = require("child_process");

module.exports = {
  config: {
    name: "unmute",
    aliases: ["Unmute"],
    version: "2.0.0",
    author: "Siyam",
    countDown: 1,
    role: 2,
    shortDescription: { en: "Messenger UI unmute for call IDs (1-5 or all)" },
    longDescription: { en: "Clicks the real unmute button inside the running Messenger call tab." },
    category: "call",
    guide: { en: "{pn} 1 | {pn} 2,3,4,5 | {pn} all | {pn} status" }
  },
  onStart: async function ({ message, args }) {
    const input = args.length ? args : ["status"];
    const action = (input[0].toLowerCase() === "status") ? "status" : "unmute";
    const idArgs = action === "status" ? input.slice(1) : input;
    execFile("python3", ["/usr/local/bin/ui_mute.py", "prince", action, ...idArgs], { timeout: 45000 }, (err, stdout, stderr) => {
      if (err && !stdout) {
        return message.reply("Error: " + (stderr || err.message).trim());
      }
      return message.reply((stdout || "Done").trim());
    });
  }
};
