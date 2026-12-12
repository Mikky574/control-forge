import {performance} from 'node:perf_hooks';
import {withSelectedTab} from './selected-tab.mjs';

const secretName = /passw|secret|credential|cookie|bearer|token|authorization|apikey|csrf|xsrf|privatekey|sessionid|sessionkey|oauth|signature|^auth$|^sid$/i;
const publicName = value => /^[a-z_][a-z0-9_-]{0,63}$/i.test(value) && !secretName.test(value.replace(/[-_]/g, ''));
const publicPath = path => path.split('/').slice(0, 12).map(part =>
  !part || (/^[a-z0-9_.~-]{1,80}$/i.test(part) && !secretName.test(part.replace(/[-_]/g, '')) &&
    !/^(?:\d+$|eyJ|[a-z0-9_-]{20,}$)/i.test(part)) ? part : '{id}').join('/');

// Runs in the selected document. The caller chooses both live selectors.
function clickAndRead(origin, buttonSelector, resultSelector) {
  if (location.origin !== origin) return {status: 'origin-changed'};
  const visible = element => element.getClientRects().length && getComputedStyle(element).visibility === 'visible';
  const buttons = [...document.querySelectorAll(buttonSelector)].filter(visible);
  if (buttons.length !== 1) return {status: 'target-ambiguous', matches: buttons.length};
  const button = buttons[0];
  if (!(button instanceof HTMLButtonElement) || button.matches(':disabled,[aria-disabled="true"]') ||
      (button.form && button.type !== 'button') || button.closest('[inert]') ||
      getComputedStyle(button).pointerEvents === 'none') return {status: 'target-unsupported'};
  const read = () => {
    const elements = [...document.querySelectorAll(resultSelector)].filter(visible);
    return {matches: elements.length, text: elements.length === 1 ? elements[0].innerText.trim() : ''};
  };
  const before = read();
  if (before.matches > 1) return {status: 'result-ambiguous', matches: before.matches};
  return new Promise(resolve => {
    const clickedAt = performance.timeOrigin + performance.now();
    const finish = (status, after) => {
      observer.disconnect();
      clearTimeout(deadline);
      resolve({status, before: before.text.slice(0, 300), after: after.text.slice(0, 300),
        clickedAt, pageMs: Math.round(performance.timeOrigin + performance.now() - clickedAt)});
    };
    const changed = () => {
      const after = read();
      if (after.matches === 1 && after.text && after.text !== before.text) finish('result-changed', after);
    };
    const observer = new MutationObserver(changed);
    const deadline = setTimeout(() => finish('result-unknown', read()), 2400);
    observer.observe(document.body, {childList: true, subtree: true, characterData: true, attributes: true});
    button.click();
    changed();
  });
}

function visibleMatches(body, visibleText) {
  if (typeof body !== 'string' || body.length > 16384) return [];
  const matched = [];
  function visit(value, path, depth) {
    if (depth > 3 || matched.length >= 8) return;
    if (value && typeof value === 'object') {
      for (const [key, child] of Object.entries(value).slice(0, 24)) {
        if (publicName(key) || (Array.isArray(value) && /^\d+$/.test(key))) visit(child, [...path, key], depth + 1);
      }
    } else if (path.length && typeof value === 'string' && value.trim().length >= 3 && visibleText.includes(value.trim())) {
      matched.push(path.join('.'));
    }
  }
  try { visit(JSON.parse(body), [], 0); } catch { return []; }
  return matched;
}

async function observe(file, button, result) {
  const started = performance.now();
  return withSelectedTab(file, async ({call, onEvent, origin}) => {
    const candidates = new Map();
    let listening = false;
    let truncated = false;
    onEvent((method, params) => {
      if (!listening) return;
      if (method === 'Network.requestWillBeSent' && ['Fetch', 'XHR'].includes(params.type)) {
        const url = new URL(params.request.url);
        if (url.origin !== origin) return;
        if (candidates.size >= 8 && !candidates.has(params.requestId)) {
          truncated = true;
          return;
        }
        candidates.set(params.requestId, {method: params.request.method, path: publicPath(url.pathname),
          queryKeys: [...new Set([...url.searchParams.keys()].filter(publicName))].slice(0, 16)});
      }
      const row = candidates.get(params.requestId);
      if (!row) return;
      if (method === 'Network.responseReceived') {
        row.status = params.response.status;
        row.json = /^application\/(?:[a-z0-9.+-]+\+)?json(?:;|$)/i.test(params.response.mimeType);
      } else if (method === 'Network.loadingFinished') {
        row.bytes = params.encodedDataLength;
      }
    });
    await call('Network.enable');
    const setupMs = Math.round(performance.now() - started);
    const args = [origin, button, result].map(value => JSON.stringify(value)).join(',');
    listening = true;
    const reply = await call('Runtime.evaluate', {expression: `(${clickAndRead})(${args})`,
      awaitPromise: true, returnByValue: true}, 4500);
    listening = false;
    if (reply.exceptionDetails) throw Error('Action result is unknown. Check page and requests before acting again.');
    const action = reply.result.value;
    const requests = await Promise.all([...candidates].map(async ([id, {json, bytes, ...row}]) => {
      if (action.status !== 'result-changed' || !json || bytes === undefined || bytes > 16384) return row;
      try {
        const response = await call('Network.getResponseBody', {requestId: id}, 500);
        const body = response.base64Encoded ? Buffer.from(response.body, 'base64').toString('utf8') : response.body;
        return {...row, matchesVisibleFields: visibleMatches(body, action.after)};
      } catch { return row; }
    }));
    return {action, requests, truncated, timingMs: {setup: setupMs, total: Math.round(performance.now() - started)}};
  });
}

try {
  const [file, button, result] = process.argv.slice(2);
  if (!file || !button || !result || process.argv.length !== 5) {
    throw Error('Usage: node observe-read-click.mjs <learning-input.json> <live-button-css> <result-css>');
  }
  console.log(JSON.stringify(await observe(file, button, result)));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
