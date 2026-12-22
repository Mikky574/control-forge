import {readFile} from 'node:fs/promises';

async function selectedPage(file) {
  const {cdp, start} = typeof file === 'string' ? JSON.parse(await readFile(file, 'utf8')) : file;
  const endpoint = new URL(cdp.endpoint);
  if (endpoint.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(endpoint.hostname) ||
      endpoint.username || endpoint.password || endpoint.pathname !== '/' || endpoint.search || endpoint.hash) {
    throw Error('Expected the selected loopback CDP endpoint');
  }
  if (typeof cdp.targetId !== 'string' || !/^[a-zA-Z0-9_-]+$/.test(cdp.targetId)) {
    throw Error('Expected a selected CDP page ID');
  }
  const original = start.mode === 'exact-url' ? start.url : null;
  const origin = original ? new URL(original).origin : start.origin;
  if (!origin || !['http:', 'https:'].includes(new URL(origin).protocol)) throw Error('Expected page origin needs confirmation');

  const listed = await fetch(new URL('/json/list', endpoint), {redirect: 'error', signal: AbortSignal.timeout(3000)});
  if (!listed.ok) throw Error('Could not list local CDP targets');
  const targets = (await listed.json()).filter(row => row.type === 'page' && row.id === cdp.targetId);
  if (targets.length !== 1) throw Error('Selected page is missing or ambiguous');
  if (new URL(targets[0].url).origin !== origin) throw Error('Selected page is outside the expected origin');
  const socket = new URL(targets[0].webSocketDebuggerUrl);
  if (socket.protocol !== 'ws:' || socket.host !== endpoint.host || socket.username || socket.password ||
      socket.pathname !== '/devtools/page/' + cdp.targetId || socket.search || socket.hash) {
    throw Error('Debugger socket does not match the selected page');
  }
  return {socket, origin, original};
}

export async function withSelectedTab(file, use) {
  const {socket, origin, original} = await selectedPage(file);
  const ws = new WebSocket(socket);
  const pending = new Map();
  let id = 0;
  let eventHandler;
  ws.addEventListener('message', ({data}) => {
    const message = JSON.parse(data);
    const settle = pending.get(message.id);
    if (settle) settle(message.error ? Error('CDP rejected the method') : null, message.result);
    if (message.method) eventHandler?.(message.method, message.params, message.sessionId);
  });
  ws.addEventListener('close', () => {
    for (const settle of pending.values()) settle(Error('CDP connection closed'));
  });

  function call(method, params = {}, timeoutMs = 3000, sessionId) {
    return new Promise((resolve, reject) => {
      if (ws.readyState !== WebSocket.OPEN) {
        reject(Error('CDP connection is not open'));
        return;
      }
      const requestId = ++id;
      const settle = (error, result) => {
        clearTimeout(timer);
        pending.delete(requestId);
        if (error) reject(error);
        else resolve(result);
      };
      const timer = setTimeout(() => settle(Error('CDP timed out: ' + method)), timeoutMs);
      pending.set(requestId, settle);
      try {
        ws.send(JSON.stringify({id: requestId, method, params, ...(sessionId ? {sessionId} : {})}));
      } catch (error) {
        settle(error);
      }
    });
  }

  let openTimeout;
  try {
    await new Promise((resolve, reject) => {
      openTimeout = setTimeout(() => reject(Error('CDP connection timed out')), 3000);
      ws.addEventListener('error', () => reject(Error('CDP connection failed')), {once: true});
      ws.addEventListener('open', resolve, {once: true});
    });
    clearTimeout(openTimeout);
    const live = await call('Runtime.evaluate', {expression: 'location.origin', returnByValue: true});
    if (live.result?.value !== origin) throw Error('Selected page changed origin');
    return await use({call, onEvent: handler => { eventHandler = handler; }, origin, original});
  } finally {
    clearTimeout(openTimeout);
    ws.close();
  }
}
