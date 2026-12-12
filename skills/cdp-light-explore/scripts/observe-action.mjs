import {performance} from 'node:perf_hooks';
import {withSelectedTab} from './selected-tab.mjs';

const secretName = /passw|secret|credential|cookie|bearer|token|authorization|apikey|csrf|xsrf|privatekey|sessionid|sessionkey|oauth|signature|^auth$|^sid$/i;
const authHeaderName = /^(?:authorization|cookie|x-csrf-token|x-xsrf-token|x-auth-token|x-api-key|x-session-id)$/i;
const publicName = value => /^[a-z_][a-z0-9_.-]{0,63}$/i.test(value) && !secretName.test(value.replace(/[-_.]/g, ''));
const publicPath = path => path.split('/').slice(0, 12).map(part =>
  !part || (/^[a-z0-9_.~-]{1,80}$/i.test(part) && !secretName.test(part.replace(/[-_]/g, '')) &&
    !/^(?:\d+$|eyJ|[a-z0-9_-]{20,}$)/i.test(part)) ? part : '{id}').join('/');

function parseArgs(argv) {
  const opts = {
    input: '',
    fill: '',
    value: '',
    click: '',
    enter: false,
    result: '',
    waitMs: 3500,
    includeDocument: false,
  };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--input') opts.input = argv[++i] || '';
    else if (arg === '--fill') opts.fill = argv[++i] || '';
    else if (arg === '--value') opts.value = argv[++i] ?? '';
    else if (arg === '--click') opts.click = argv[++i] || '';
    else if (arg === '--enter') opts.enter = true;
    else if (arg === '--result') opts.result = argv[++i] || '';
    else if (arg === '--wait-ms') opts.waitMs = Math.max(500, Math.min(10000, Number(argv[++i]) || 3500));
    else if (arg === '--include-document') opts.includeDocument = true;
    else throw Error(`Unknown argument: ${arg}`);
  }
  if (!opts.input) {
    throw Error(
      'Usage: node observe-action.mjs --input <learning-input.json> ' +
      '[--fill <input-css> --value <text>] [--click <button-css> | --enter] ' +
      '[--result <result-css>] [--wait-ms 3500] [--include-document]'
    );
  }
  if (!opts.fill && !opts.click && !opts.enter) {
    throw Error('Specify at least one action: --fill, --click, or --enter');
  }
  return opts;
}

function summarizeJsonKeys(body) {
  if (typeof body !== 'string' || body.length > 65536) return [];
  const keys = [];
  function visit(node, prefix, depth) {
    if (depth > 2 || keys.length >= 20) return;
    if (Array.isArray(node)) {
      if (node.length > 0 && typeof node[0] === 'object' && node[0] !== null) {
        visit(node[0], prefix ? `${prefix}[0]` : '[0]', depth + 1);
      }
      return;
    }
    if (node && typeof node === 'object') {
      for (const [key, child] of Object.entries(node).slice(0, 20)) {
        if (!publicName(key)) continue;
        const path = prefix ? `${prefix}.${key}` : key;
        keys.push(path);
        if (child && typeof child === 'object') visit(child, path, depth + 1);
      }
    }
  }
  try { visit(JSON.parse(body), '', 0); } catch { return []; }
  return keys;
}

function visibleMatches(body, visibleText) {
  if (typeof body !== 'string' || !visibleText || body.length > 65536) return [];
  const matched = [];
  function visit(value, path, depth) {
    if (depth > 3 || matched.length >= 8) return;
    if (value && typeof value === 'object') {
      for (const [key, child] of Object.entries(value).slice(0, 24)) {
        if (publicName(key) || (Array.isArray(value) && /^\d+$/.test(key))) {
          visit(child, [...path, key], depth + 1);
        }
      }
    } else if (path.length && typeof value === 'string' && value.trim().length >= 3 && visibleText.includes(value.trim())) {
      matched.push(path.join('.'));
    }
  }
  try { visit(JSON.parse(body), [], 0); } catch { return []; }
  return matched;
}

function extractPublicQuery(url) {
  const queryKeys = [];
  const publicQuerySample = {};
  for (const [key, val] of url.searchParams.entries()) {
    if (!publicName(key)) continue;
    if (!queryKeys.includes(key) && queryKeys.length < 16) queryKeys.push(key);
    if (!(key in publicQuerySample) && Object.keys(publicQuerySample).length < 8) {
      publicQuerySample[key] = val.slice(0, 80);
    }
  }
  return {queryKeys, publicQuerySample};
}

// Executed inside the page to read current state before/after action.
function readRegion(expectedOrigin, resultSelector) {
  if (location.origin !== expectedOrigin) return {status: 'origin-changed', href: location.origin};
  const visible = el => el && el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible';
  const nodes = resultSelector
    ? [...document.querySelectorAll(resultSelector)].filter(visible)
    : [document.querySelector('main') || document.body].filter(visible);
  const text = nodes.length === 1
    ? (nodes[0].innerText || '').trim()
    : nodes.slice(0, 3).map(n => (n.innerText || '').trim()).filter(Boolean).join('\n');
  return {
    status: 'ok',
    path: location.pathname,
    search: location.search,
    readyState: document.readyState,
    matches: nodes.length,
    text: text.slice(0, 600),
  };
}

// Executed inside the page to fill input and/or click target.
function performDomStep(expectedOrigin, fillSelector, fillValue, clickSelector) {
  if (location.origin !== expectedOrigin) return {status: 'origin-changed'};
  const visible = el => el && el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible';
  const result = {status: 'ok', filled: false, clicked: false};

  if (fillSelector) {
    const inputs = [...document.querySelectorAll(fillSelector)].filter(visible);
    if (inputs.length !== 1) return {status: 'fill-ambiguous', matches: inputs.length};
    const input = inputs[0];
    if (input.type === 'password') return {status: 'password-blocked'};
    if (input.matches(':disabled,[aria-disabled="true"]') || input.closest('[inert]')) {
      return {status: 'fill-disabled'};
    }
    input.focus();
    const proto = input instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : input instanceof HTMLInputElement
        ? HTMLInputElement.prototype
        : null;
    const setter = proto ? Object.getOwnPropertyDescriptor(proto, 'value')?.set : null;
    if (setter) setter.call(input, fillValue);
    else if ('value' in input) input.value = fillValue;
    else input.textContent = fillValue;
    input.dispatchEvent(new Event('input', {bubbles: true}));
    input.dispatchEvent(new Event('change', {bubbles: true}));
    result.filled = true;
    result.filledTag = input.tagName.toLowerCase();
  }

  if (clickSelector) {
    const targets = [...document.querySelectorAll(clickSelector)].filter(visible);
    if (targets.length !== 1) return {status: 'click-ambiguous', matches: targets.length};
    const target = targets[0];
    if (target.matches(':disabled,[aria-disabled="true"]') || target.closest('[inert]') ||
        getComputedStyle(target).pointerEvents === 'none') {
      return {status: 'click-disabled'};
    }
    target.click();
    result.clicked = true;
    result.clickedTag = target.tagName.toLowerCase();
  }
  return result;
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function observeAction(opts) {
  const started = performance.now();
  return withSelectedTab(opts.input, async ({call, onEvent, origin}) => {
    const candidates = new Map();
    const allowedTypes = opts.includeDocument ? ['Fetch', 'XHR', 'Document'] : ['Fetch', 'XHR'];
    let listening = false;
    let truncated = false;
    let navigated = false;
    let lastNetworkActivity = 0;

    onEvent((method, params) => {
      if (!listening) return;
      if (method === 'Page.frameNavigated' && !params.frame?.parentId) {
        navigated = true;
        lastNetworkActivity = performance.now();
        return;
      }
      if (method === 'Network.requestWillBeSent' && allowedTypes.includes(params.type)) {
        let url;
        try { url = new URL(params.request.url); } catch { return; }
        if (url.origin !== origin) return;
        if (candidates.size >= 12 && !candidates.has(params.requestId)) {
          truncated = true;
          return;
        }
        const headers = params.request.headers || {};
        const headerNames = Object.keys(headers);
        const authHints = headerNames
          .filter(name => authHeaderName.test(name))
          .map(name => name.toLowerCase());
        const contentType = headers['Content-Type'] || headers['content-type'] || '';
        const {queryKeys, publicQuerySample} = extractPublicQuery(url);
        candidates.set(params.requestId, {
          type: params.type,
          method: params.request.method,
          path: publicPath(url.pathname),
          queryKeys,
          publicQuerySample,
          hasPostData: Boolean(params.request.hasPostData || params.request.postData),
          requestContentType: contentType.split(';')[0].trim() || undefined,
          authHeaderHints: [...new Set(authHints)],
        });
        lastNetworkActivity = performance.now();
        return;
      }
      const row = candidates.get(params.requestId);
      if (!row) return;
      if (method === 'Network.requestWillBeSentExtraInfo') {
        const extraHeaders = Object.keys(params.headers || {});
        const extraAuth = extraHeaders
          .filter(name => authHeaderName.test(name))
          .map(name => name.toLowerCase());
        if (extraAuth.length) {
          row.authHeaderHints = [...new Set([...(row.authHeaderHints || []), ...extraAuth])];
        }
        if (Array.isArray(params.associatedCookies) && params.associatedCookies.some(c => !c.blockedReasons?.length)) {
          row.sentCookies = true;
        }
      } else if (method === 'Network.responseReceived') {
        row.status = params.response.status;
        row.mimeType = params.response.mimeType;
        row.json = /^application\/(?:[a-z0-9.+-]+\+)?json(?:;|$)/i.test(params.response.mimeType || '');
        lastNetworkActivity = performance.now();
      } else if (method === 'Network.loadingFinished') {
        row.bytes = params.encodedDataLength;
        lastNetworkActivity = performance.now();
      } else if (method === 'Network.loadingFailed') {
        row.failed = params.errorText || 'loading-failed';
        lastNetworkActivity = performance.now();
      }
    });

    await call('Network.enable');
    if (opts.includeDocument) {
      await call('Page.enable');
    }
    const setupMs = Math.round(performance.now() - started);

    const beforeEval = await call('Runtime.evaluate', {
      expression: `(${readRegion})(${JSON.stringify(origin)}, ${JSON.stringify(opts.result || null)})`,
      returnByValue: true,
    });
    const before = beforeEval.result?.value || {status: 'read-failed'};
    if (before.status !== 'ok') {
      return {status: before.status, before, requests: [], timingMs: {setup: setupMs, total: Math.round(performance.now() - started)}};
    }

    listening = true;
    const stepEval = await call('Runtime.evaluate', {
      expression: `(${performDomStep})(${[origin, opts.fill || null, opts.value, opts.click || null].map(v => JSON.stringify(v)).join(',')})`,
      returnByValue: true,
    });
    if (stepEval.exceptionDetails) {
      listening = false;
      throw Error('DOM action threw an exception. Inspect page state before retrying.');
    }
    const step = stepEval.result?.value;
    if (!step || step.status !== 'ok') {
      listening = false;
      return {status: step?.status || 'step-failed', step, before, requests: [], timingMs: {setup: setupMs, total: Math.round(performance.now() - started)}};
    }

    if (opts.enter) {
      await call('Input.dispatchKeyEvent', {type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13});
      await call('Input.dispatchKeyEvent', {type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13});
    }

    const deadline = performance.now() + opts.waitMs;
    let after = before;
    let changed = false;
    while (performance.now() < deadline) {
      await sleep(250);
      try {
        const curEval = await call('Runtime.evaluate', {
          expression: `(${readRegion})(${JSON.stringify(origin)}, ${JSON.stringify(opts.result || null)})`,
          returnByValue: true,
        }, 1500);
        if (curEval.result?.value) {
          after = curEval.result.value;
          const urlChanged = after.path !== before.path || after.search !== before.search;
          const textChanged = Boolean(after.text) && after.text !== before.text;
          if (urlChanged || textChanged) {
            changed = true;
            // Wait briefly for network traffic triggered by the action to settle.
            if (!lastNetworkActivity || performance.now() - lastNetworkActivity > 450) break;
          }
        }
      } catch {
        // Page may be mid-navigation; keep polling until deadline.
      }
    }
    listening = false;

    const requests = await Promise.all([...candidates].map(async ([id, {json, bytes, ...row}]) => {
      if (!json || bytes === undefined || bytes > 65536) return row;
      try {
        const response = await call('Network.getResponseBody', {requestId: id}, 800);
        const body = response.base64Encoded ? Buffer.from(response.body, 'base64').toString('utf8') : response.body;
        return {
          ...row,
          jsonKeys: summarizeJsonKeys(body),
          matchesVisibleFields: visibleMatches(body, after.text || ''),
        };
      } catch {
        return row;
      }
    }));

    return {
      status: changed ? 'result-changed' : (navigated ? 'navigated' : 'result-unchanged'),
      step,
      navigated,
      before: {path: before.path, search: before.search, matches: before.matches, text: before.text.slice(0, 300)},
      after: {path: after.path, search: after.search, matches: after.matches, text: (after.text || '').slice(0, 400)},
      requests,
      truncated,
      timingMs: {setup: setupMs, total: Math.round(performance.now() - started)},
    };
  });
}

try {
  const opts = parseArgs(process.argv.slice(2));
  console.log(JSON.stringify(await observeAction(opts), null, 2));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
