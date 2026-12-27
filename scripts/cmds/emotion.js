
module.exports = {
  config: {
    name: "emotion",
    version: "1.1.0",
    author: "PRINCE",
    countDown: 5,
    role: 0,
    shortDescription: "Send emotion video",
    category: "media"
  },

  onStart: async function ({ message }) {
    const videoUrl = "https://drive.google.com/uc?export=download&id=1gtfDD6CnCjskxwC57n-zvdD7OoJH5Cca";

    try {
      const stream = await global.utils.getStreamFromURL(videoUrl);

      return message.reply({
        body: "😻🍭𝐂𝐄𝐎⸙-💗𝗣͜͡𝗿𝗶𝗻𝗰𝗲'𝘀𓆪🍥🧸",
        attachment: stream
      });
    } catch (err) {
      return message.reply("❌ Video send failed! Drive link check করো।");
    }
  },

  onChat: async function ({ event, message }) {
    if (event.body?.trim().toLowerCase() === "emotion") {
      return this.onStart({ message });
    }
  }
};