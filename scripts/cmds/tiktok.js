const axios = require('axios');

module.exports = {
  config: {
    name: "tiktok",
    aliases: ["tt", "tik"],
    version: "1.0",
    author: "Siyamvirus",
    countDown: 5,
    role: 0,
    shortDescription: {
        en: "Download TikTok video without watermark"
    },
    longDescription: {
        en: "Download any TikTok video instantly without watermark by providing the video link."
    },
    category: "media",
    guide: {
        en: "   {p}tiktok <video_link>"
    }
  },

  onStart: async function({ api, event, message, args, getLang }) {
    try {
      const link = args[0];
      if (!link) {
        return message.reply("❌ বস সিয়াম ভাই, দয়া করে একটি সঠিক TikTok ভিডিওর লিংক দিন!");
      }

      const waitingMsg = await message.reply("⏳ TikTok ভিডিও ডাউনলোড হচ্ছে, একটু অপেক্ষা করুন বস...");

      const apiUrl = `https://tikwm.com/api/?url=${encodeURIComponent(link)}`;
      const response = await axios.get(apiUrl);
      const data = response.data;

      if (!data || !data.data || !data.data.play) {
        if (waitingMsg && waitingMsg.messageID) {
          api.unsendMessage(waitingMsg.messageID);
        }
        return message.reply("❌ দুঃখিত বস, ভিডিওটি ডাউনলোড করা সম্ভব হয়নি। লিংকটি চেক করে আবার চেষ্টা করুন।");
      }

      const videoUrl = data.data.play;
      const title = data.data.title || "TikTok Video";
      const authorName = data.data.author?.nickname || "Unknown";

      const stream = await global.utils.getStreamFromURL(videoUrl);

      if (waitingMsg && waitingMsg.messageID) {
        api.unsendMessage(waitingMsg.messageID);
      }

      return message.reply({
        body: `🎬 TikTok Video Downloaded Successfully!\n\n👤 Creator: ${authorName}\n📝 Title: ${title}\n✨ Powered by Siyam Virus AI`,
        attachment: stream
      });

    } catch (error) {
      console.error(error);
      return message.reply("❌ টিকটক ভিডিও ডাউনলোড করার সময় একটি সমস্যা হয়েছে বস!");
    }
  }
};