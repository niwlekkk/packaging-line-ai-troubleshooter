const { Client, LocalAuth } = require("whatsapp-web.js");
const qrcode = require("qrcode-terminal");

const API_URL = process.env.AGENT_API_URL || "http://127.0.0.1:8000/diagnose";
const TRIGGER_PREFIX = "!fix";

const client = new Client({
  authStrategy: new LocalAuth(),
  puppeteer: {
    headless: true,
    args: ["--no-sandbox", "--disable-setuid-sandbox"],
  },
});

client.on("qr", (qr) => {
  console.log("\nScan this QR code with your test WhatsApp account:\n");
  qrcode.generate(qr, { small: true });
});

client.on("ready", () => {
  console.log("WhatsApp bridge is ready! Send '!fix <issue>' (with optional photo) in a group chat.");
});

client.on("message", async (msg) => {
  try {
    const body = (msg.body || "").trim();
    const chat = await msg.getChat();

    // In group chats, only respond when triggered with !fix (or when mentioned)
    const isMentioned = msg.mentionedIds && msg.mentionedIds.includes(client.info.wid._serialized);
    const hasTrigger = body.toLowerCase().startsWith(TRIGGER_PREFIX);

    if (chat.isGroup && !hasTrigger && !isMentioned) {
      return;
    }

    const cleanText = hasTrigger
      ? body.slice(TRIGGER_PREFIX.length).trim() || "Please diagnose the attached package photo."
      : body || "Please diagnose the attached package photo.";

    let imageBase64 = null;
    if (msg.hasMedia) {
      const media = await msg.downloadMedia();
      if (media && media.mimetype && media.mimetype.startsWith("image/")) {
        imageBase64 = media.data;
      }
    }

    const contact = await msg.getContact();
    const senderName = contact.pushname || contact.name || contact.number || "Technician";

    const response = await fetch(API_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        group_id: chat.id._serialized,
        sender: senderName,
        text: cleanText,
        image_base64: imageBase64,
      }),
    });

    if (!response.ok) {
      const errText = await response.text();
      await msg.reply(`Agent API error (${response.status}): ${errText}`);
      return;
    }

    const data = await response.json();
    await msg.reply(data.reply);
  } catch (err) {
    console.error("Error handling WhatsApp message:", err);
    await msg.reply("Sorry, I hit an error reaching the Packaging AI Agent.");
  }
});

client.initialize();
