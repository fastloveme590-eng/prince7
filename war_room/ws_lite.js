// Minimal zero-dependency RFC 6455 WebSocket server for War Room v2.
const crypto = require("crypto");

const GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

function encodeTextFrame(text) {
  const payload = Buffer.from(text, "utf8");
  const len = payload.length;
  let header;
  if (len < 126) {
    header = Buffer.alloc(2);
    header[0] = 0x81;
    header[1] = len;
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x81;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x81;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payload]);
}

function attachWebSocket(server, onClient) {
  const clients = new Set();

  server.on("upgrade", (req, socket) => {
    const upgrade = String(req.headers.upgrade || "").toLowerCase();
    const key = req.headers["sec-websocket-key"];
    if (upgrade !== "websocket" || !key) {
      socket.destroy();
      return;
    }
    const accept = crypto.createHash("sha1").update(key + GUID).digest("base64");
    socket.write(
      "HTTP/1.1 101 Switching Protocols\r\n" +
      "Upgrade: websocket\r\n" +
      "Connection: Upgrade\r\n" +
      `Sec-WebSocket-Accept: ${accept}\r\n\r\n`
    );

    const client = {
      req,
      socket,
      url: new URL(req.url, "http://localhost"),
      alive: true,
      meta: {},
      send(obj) {
        if (socket.destroyed) return;
        try {
          socket.write(encodeTextFrame(typeof obj === "string" ? obj : JSON.stringify(obj)));
        } catch {}
      },
      close() {
        try { socket.end(Buffer.from([0x88, 0x00])); } catch {}
        try { socket.destroy(); } catch {}
      },
    };
    clients.add(client);

    let buf = Buffer.alloc(0);
    let msgHandler = null;
    let closeHandler = null;
    client.onMessage = (fn) => { msgHandler = fn; };
    client.onClose = (fn) => { closeHandler = fn; };

    const cleanup = () => {
      if (!clients.has(client)) return;
      clients.delete(client);
      if (closeHandler) { try { closeHandler(); } catch {} }
    };

    socket.on("data", (chunk) => {
      buf = Buffer.concat([buf, chunk]);
      while (buf.length >= 2) {
        const b0 = buf[0];
        const b1 = buf[1];
        const opcode = b0 & 0x0f;
        const masked = (b1 & 0x80) !== 0;
        let payloadLen = b1 & 0x7f;
        let offset = 2;
        if (payloadLen === 126) {
          if (buf.length < 4) return;
          payloadLen = buf.readUInt16BE(2);
          offset = 4;
        } else if (payloadLen === 127) {
          if (buf.length < 10) return;
          payloadLen = Number(buf.readBigUInt64BE(2));
          offset = 10;
        }
        const maskOffset = offset;
        if (masked) offset += 4;
        if (payloadLen > 1024 * 1024) { cleanup(); socket.destroy(); return; }
        if (buf.length < offset + payloadLen) return;

        let payload = buf.slice(offset, offset + payloadLen);
        if (masked) {
          const mask = buf.slice(maskOffset, maskOffset + 4);
          const unmasked = Buffer.alloc(payloadLen);
          for (let i = 0; i < payloadLen; i++) unmasked[i] = payload[i] ^ mask[i & 3];
          payload = unmasked;
        }
        buf = buf.slice(offset + payloadLen);

        if (opcode === 0x08) {
          cleanup();
          socket.end();
          return;
        }
        if (opcode === 0x09) {
          // Ping -> Pong
          try { socket.write(Buffer.concat([Buffer.from([0x8a, payload.length]), payload])); } catch {}
          continue;
        }
        if (opcode === 0x0a) {
          client.alive = true;
          continue;
        }
        if (opcode === 0x01 && msgHandler) {
          try {
            const text = payload.toString("utf8");
            msgHandler(text);
          } catch {}
        }
      }
    });

    socket.on("close", cleanup);
    socket.on("error", cleanup);
    socket.on("end", cleanup);

    if (onClient) onClient(client);
  });

  // Periodic keep-alive ping
  const iv = setInterval(() => {
    for (const c of clients) {
      if (c.socket.destroyed) { clients.delete(c); continue; }
      try { c.socket.write(Buffer.from([0x89, 0x00])); } catch { clients.delete(c); }
    }
  }, 15000);
  iv.unref();

  return { clients };
}

module.exports = { attachWebSocket };
