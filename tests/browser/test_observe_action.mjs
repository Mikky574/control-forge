import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import crypto from 'node:crypto';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';

const execFileAsync = promisify(execFile);
const scriptPath = path.resolve('skills/cdp-light-explore/scripts/observe-action.mjs');

function encodeFrame(text) {
  const payload = Buffer.from(text, 'utf8');
  if (payload.length < 126) {
    return Buffer.concat([Buffer.from([0x81, payload.length]), payload]);
  }
  const header = Buffer.alloc(4);
  header[0] = 0x81;
  header[1] = 126;
  header.writeUInt16BE(payload.length, 2);
  return Buffer.concat([header, payload]);
}

function decodeFrames(buffer) {
  const messages = [];
  let closed = false;
  let offset = 0;
  while (offset + 2 <= buffer.length) {
    const opcode = buffer[offset] & 0x0f;
    const masked = (buffer[offset + 1] & 0x80) !== 0;
    let len = buffer[offset + 1] & 0x7f;
    let headerLen = 2;
    if (len === 126) {
      if (offset + 4 > buffer.length) break;
      len = buffer.readUInt16BE(offset + 2);
      headerLen = 4;
    }
    const maskLen = masked ? 4 : 0;
    if (offset + headerLen + maskLen + len > buffer.length) break;
    const mask = masked ? buffer.subarray(offset + headerLen, offset + headerLen + 4) : null;
    const data = Buffer.from(buffer.subarray(offset + headerLen + maskLen, offset + headerLen + maskLen + len));
    if (mask) {
      for (let i = 0; i < data.length; i++) data[i] ^= mask[i % 4];
    }
    if (opcode === 8) closed = true;
    else if (opcode === 1) messages.push(data.toString('utf8'));
    offset += headerLen + maskLen + len;
  }
  return {messages, closed, remaining: buffer.subarray(offset)};
}

test('observe-action enables network before acting, submits search via enter, captures JSON API and redacts secrets', async () => {
  const targetId = 'SEARCH_TAB_1';
  const calls = [];
  let stateChanged = false;
  let evalCount = 0;

  const server = http.createServer((req, res) => {
    if (req.url === '/json/list') {
      const {port} = server.address();
      res.writeHead(200, {'Content-Type': 'application/json'});
      res.end(JSON.stringify([{
        id: targetId,
        type: 'page',
        url: 'https://search.example.test/',
        webSocketDebuggerUrl: `ws://127.0.0.1:${port}/devtools/page/${targetId}`,
      }]));
      return;
    }
    res.writeHead(404);
    res.end();
  });

  server.on('upgrade', (req, socket) => {
    const key = req.headers['sec-websocket-key'];
    const accept = crypto.createHash('sha1')
      .update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11')
      .digest('base64');
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\n' +
      'Upgrade: websocket\r\n' +
      'Connection: Upgrade\r\n' +
      `Sec-WebSocket-Accept: ${accept}\r\n\r\n`
    );

    let pendingBuf = Buffer.alloc(0);
    const send = obj => socket.write(encodeFrame(JSON.stringify(obj)));

    socket.on('data', chunk => {
      pendingBuf = Buffer.concat([pendingBuf, chunk]);
      const {messages, closed, remaining} = decodeFrames(pendingBuf);
      pendingBuf = remaining;
      if (closed) {
        socket.end(Buffer.from([0x88, 0x00]));
        return;
      }
      for (const raw of messages) {
        let msg;
        try { msg = JSON.parse(raw); } catch { continue; }
        calls.push(msg.method);
        if (msg.method === 'Network.enable' || msg.method === 'Page.enable') {
          send({id: msg.id, result: {}});
        } else if (msg.method === 'Runtime.evaluate') {
          evalCount += 1;
          if (msg.params.expression === 'location.origin') {
            send({id: msg.id, result: {result: {value: 'https://search.example.test'}}});
          } else if (evalCount === 2) {
            // before readRegion
            send({id: msg.id, result: {result: {value: {status: 'ok', path: '/', search: '', readyState: 'complete', matches: 1, text: 'Ready'}}}});
          } else if (evalCount === 3) {
            // performDomStep
            send({id: msg.id, result: {result: {value: {status: 'ok', filled: true, filledTag: 'textarea', clicked: false}}}});
          } else {
            // after readRegion
            send({id: msg.id, result: {result: {value: {
              status: 'ok', path: '/search', search: '?q=deepseek', readyState: 'complete', matches: 1,
              text: stateChanged ? 'DeepSeek Workflow Guide - Official Result' : 'Ready',
            }}}});
          }
        } else if (msg.method === 'Input.dispatchKeyEvent') {
          send({id: msg.id, result: {}});
          if (msg.params.type === 'keyUp') {
            stateChanged = true;
            send({
              method: 'Network.requestWillBeSent',
              params: {
                requestId: 'req-1',
                type: 'Fetch',
                request: {
                  url: 'https://search.example.test/api/search?q=deepseek&token=SUPER_SECRET_123',
                  method: 'GET',
                  headers: {'Authorization': 'Bearer SECRET_JWT', 'X-Trace-Id': 'abc'},
                },
              },
            });
            send({
              method: 'Network.requestWillBeSentExtraInfo',
              params: {
                requestId: 'req-1',
                headers: {'Cookie': 'sid=SECRET_COOKIE'},
                associatedCookies: [{cookie: {name: 'sid'}, blockedReasons: []}],
              },
            });
            send({
              method: 'Network.responseReceived',
              params: {
                requestId: 'req-1',
                response: {status: 200, mimeType: 'application/json; charset=utf-8'},
              },
            });
            send({
              method: 'Network.loadingFinished',
              params: {requestId: 'req-1', encodedDataLength: 128},
            });
          }
        } else if (msg.method === 'Network.getResponseBody') {
          send({
            id: msg.id,
            result: {
              base64Encoded: false,
              body: JSON.stringify({
                query: 'deepseek',
                items: [{title: 'DeepSeek Workflow Guide', url: 'https://docs.example.test/guide'}],
              }),
            },
          });
        }
      }
    });
  });

  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const {port} = server.address();
  const tmpDir = await fs.mkdtemp(path.join(os.tmpdir(), 'observe-action-'));
  const inputPath = path.join(tmpDir, 'learning-input.json');
  await fs.writeFile(inputPath, JSON.stringify({
    cdp: {endpoint: `http://127.0.0.1:${port}`, targetId},
    start: {mode: 'live-tab-only', origin: 'https://search.example.test'},
  }), 'utf8');

  try {
    const {stdout} = await execFileAsync(process.execPath, [
      scriptPath,
      '--input', inputPath,
      '--fill', 'textarea[name="q"]',
      '--value', 'deepseek',
      '--enter',
      '--result', '#results',
      '--wait-ms', '1500',
    ]);
    const report = JSON.parse(stdout);
    assert.equal(report.status, 'result-changed');
    assert.equal(report.step.filled, true);
    assert.equal(report.requests.length, 1);
    const req = report.requests[0];
    assert.equal(req.method, 'GET');
    assert.equal(req.path, '/api/search');
    assert.deepEqual(req.queryKeys, ['q']);
    assert.deepEqual(req.publicQuerySample, {q: 'deepseek'});
    assert.equal(req.status, 200);
    assert.equal(req.sentCookies, true);
    assert.ok(req.authHeaderHints.includes('authorization'));
    assert.ok(req.authHeaderHints.includes('cookie'));
    assert.ok(req.jsonKeys.includes('items[0].title'));
    assert.ok(req.matchesVisibleFields.includes('items.0.title'));
    // Ensure no secret values leaked into stdout.
    assert.ok(!stdout.includes('SUPER_SECRET_123'));
    assert.ok(!stdout.includes('SECRET_JWT'));
    assert.ok(!stdout.includes('SECRET_COOKIE'));
    // Ensure Network.enable happened strictly before Input.dispatchKeyEvent.
    assert.ok(calls.indexOf('Network.enable') >= 0);
    assert.ok(calls.indexOf('Network.enable') < calls.indexOf('Input.dispatchKeyEvent'));
  } finally {
    server.closeAllConnections?.();
    server.close();
    await fs.rm(tmpDir, {recursive: true, force: true});
  }
});
