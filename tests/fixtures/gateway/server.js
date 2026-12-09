'use strict';
// Bounded protocol fixtures running in the already-delivered json-mock Node image.
// They have no dependency on either gateway implementation.
const http = require('http');
const http2 = require('http2');
const net = require('net');
const crypto = require('crypto');
const fs = require('fs');

if (process.argv[2] === 'grpc') {
  const endpoint = process.argv[3];
  const options = {ca: fs.readFileSync(process.argv[4]), servername: 'gateway.test'};
  const client = http2.connect(endpoint, options);
  const payload = Buffer.from('gateway-grpc-roundtrip');
  const frame = Buffer.alloc(5 + payload.length);
  frame.writeUInt32BE(payload.length, 1); payload.copy(frame, 5);
  const timeout = setTimeout(() => { client.destroy(); process.exit(2); }, 15000);
  client.on('error', () => process.exit(3));
  const request = client.request({':method': 'POST', ':path': '/echo.Echo/Ping',
    ':authority': 'gateway.test', 'content-type': 'application/grpc', te: 'trailers'});
  const chunks = []; let status = '', response = 0;
  request.on('response', headers => { response = headers[':status']; });
  request.on('trailers', headers => { status = headers['grpc-status']; });
  request.on('data', data => chunks.push(data));
  request.on('error', () => process.exit(4));
  request.on('end', () => {
    clearTimeout(timeout); client.close();
    if (response !== 200 || status !== '0' || !Buffer.concat(chunks).equals(frame)) process.exit(5);
    console.log('GATEWAY_GRPC_ROUNDTRIP_PASS');
  });
  request.end(frame);
} else if (process.argv[2] === 'ws') {
  const host = process.argv[3], port = Number(process.argv[4]);
  const socket = net.connect(port, host); let buffer = Buffer.alloc(0), upgraded = false;
  const timeout = setTimeout(() => { socket.destroy(); process.exit(2); }, 15000);
  socket.on('error', () => process.exit(3));
  socket.on('connect', () => socket.write('GET /ws HTTP/1.1\r\nHost: gateway.test\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n'));
  socket.on('data', chunk => {
    buffer = Buffer.concat([buffer, chunk]);
    if (!upgraded) {
      const index = buffer.indexOf('\r\n\r\n'); if (index < 0) return;
      if (!buffer.subarray(0, index).toString().startsWith('HTTP/1.1 101')) process.exit(4);
      buffer = buffer.subarray(index + 4); upgraded = true;
      const text = Buffer.from('gateway-websocket-roundtrip'); const mask = crypto.randomBytes(4);
      const frame = Buffer.alloc(6 + text.length); frame[0] = 0x81; frame[1] = 0x80 | text.length; mask.copy(frame, 2);
      for (let i = 0; i < text.length; i++) frame[6 + i] = text[i] ^ mask[i % 4];
      socket.write(frame);
    }
    if (buffer.length >= 2 && buffer.length >= 2 + (buffer[1] & 127)) {
      const text = buffer.subarray(2, 2 + (buffer[1] & 127)).toString();
      if (text !== 'gateway-websocket-roundtrip') process.exit(5);
      clearTimeout(timeout); socket.destroy(); console.log('GATEWAY_WEBSOCKET_ROUNDTRIP_PASS');
    }
  });
} else {
  const server = http.createServer((req, res) => {
    let size = 0;
    req.on('data', b => { size += b.length; if (size > 1024 * 1024) req.destroy(); });
    req.on('end', () => {
      res.setHeader('content-type', 'application/json');
      res.end(JSON.stringify({backend: process.env.BACKEND || 'a', method: req.method,
        path: req.url, header: req.headers['x-gateway-test'] || '', size}));
    });
  });
  server.on('upgrade', (req, socket) => {
    const accept = crypto.createHash('sha1').update(req.headers['sec-websocket-key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest('base64');
    socket.write('HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: ' + accept + '\r\n\r\n');
    let buffer = Buffer.alloc(0);
    socket.on('data', chunk => {
      buffer = Buffer.concat([buffer, chunk]); if (buffer.length < 6) return;
      const size = buffer[1] & 127;
      if (size > 125 || !(buffer[1] & 128)) { socket.destroy(); return; }
      if (buffer.length < size + 6) return;
      const data = Buffer.from(buffer.subarray(6, 6 + size));
      for (let i = 0; i < data.length; i++) data[i] ^= buffer[2 + i % 4];
      socket.write(Buffer.concat([Buffer.from([0x81, size]), data])); buffer = buffer.subarray(size + 6);
    });
    socket.on('error', () => {});
  });
  const bind = process.env.GATEWAY_FIXTURE_BIND || '0.0.0.0';
  server.listen(Number(process.env.GATEWAY_FIXTURE_HTTP_PORT || 8080), bind);
  const grpc = http2.createServer();
  grpc.on('stream', (stream, headers) => {
    const chunks = []; let size = 0;
    stream.on('data', chunk => { size += chunk.length; if (size > 65536) stream.close(); else chunks.push(chunk); });
    stream.on('error', () => {});
    stream.on('end', () => {
      if (stream.destroyed) return;
      stream.respond({':status': 200, 'content-type': 'application/grpc'}, {waitForTrailers: true});
      stream.on('wantTrailers', () => stream.sendTrailers({'grpc-status': '0'}));
      stream.end(Buffer.concat(chunks));
    });
  });
  grpc.listen(Number(process.env.GATEWAY_FIXTURE_GRPC_PORT || 8081), bind, () => {
    console.log('GATEWAY_FIXTURE_READY ' + JSON.stringify({http: server.address().port, grpc: grpc.address().port}));
  });
  process.on('SIGTERM', () => { server.close(); grpc.close(); setTimeout(() => process.exit(0), 1000); });
}
