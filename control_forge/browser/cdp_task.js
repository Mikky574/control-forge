function runCdpTask(task) {
  'use strict';
  const execute = () => {
  let attempted = false;
  const blocked = (code, message, extra = {}) => ({status: 'blocked', actionAttempted: attempted, error: {code, message}, ...extra});
  const compact = (text, limit = 250) => String(text || '').replace(/\s+/g, ' ').trim().slice(0, limit);
  const sensitive = element => {
    const type = (element.getAttribute('type') || '').toLowerCase();
    const hints = ['id', 'name', 'autocomplete', 'aria-label', 'placeholder'].map(key => element.getAttribute(key) || '').join(' ');
    const form = element.closest('form');
    return ['password', 'hidden'].includes(type) || Boolean(form && form.querySelector('input[type="password"]')) || /password|passwd|secret|credential|api.?key|access.?token|refresh.?token|authorization|cookie|csrf|xsrf|one-time-code|密码|口令|验证码|私钥/i.test(hints);
  };
  const role = element => element.getAttribute('role') || ({button: 'button', a: element.hasAttribute('href') ? 'link' : '', input: ['checkbox', 'radio'].includes(element.type) ? element.type : ['button', 'reset', 'submit'].includes(element.type) ? 'button' : 'textbox', textarea: 'textbox', select: 'combobox'}[element.tagName.toLowerCase()] || '');
  const name = element => {
    const labelled = (element.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean).map(id => document.getElementById(id)).filter(Boolean).map(label => label.textContent).join(' ');
    const labels = element.labels ? [...element.labels].map(label => label.textContent).join(' ') : '';
    return compact(element.getAttribute('aria-label') || labelled || labels || (!element.matches('input,textarea,select,[contenteditable]') ? element.textContent : '') || element.getAttribute('title'));
  };
  const visible = element => {
    const bounds = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return bounds.width > 0 && bounds.height > 0 && style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0';
  };
  const enabled = element => !element.matches(':disabled') && element.getAttribute('aria-disabled') !== 'true' && !element.readOnly;
  const roleCandidates = 'button,a,input,textarea,select,[role]';
  const evidence = element => ({tagName: element.tagName.toLowerCase(), role: role(element), roleSource: 'dom-role-hint', name: name(element), nameSource: 'dom-label-hint', visible: visible(element), enabled: enabled(element), ...(element.matches('input,textarea,select') && !sensitive(element) ? {hasValue: Boolean(element.value)} : {})});
  function visibleText() {
    const chunks = []; let total = 0; let truncated = false;
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const parent = walker.currentNode.parentElement;
      if (!parent || parent.closest('script,style,noscript,template,input,textarea,select,option,[contenteditable],#__cdp_control_picker_root__,[hidden]') || !visible(parent)) continue;
      const value = compact(walker.currentNode.textContent, 3001);
      if (!value) continue;
      if (total + value.length + 1 > 3000) { chunks.push(value.slice(0, Math.max(0, 3000 - total - 1))); truncated = true; break; }
      chunks.push(value); total += value.length + 1;
    }
    return {text: chunks.join('\n').slice(0, 3000), truncated};
  }
  const matchVisibleText = expected => {
    const current = visibleText();
    return {matched: compact(current.text, 3000).includes(expected), truncated: current.truncated};
  };
  const businessAttributes = ['data-order-id', 'data-record-id', 'data-row-id', 'data-item-id', 'data-key'];
  const strategyOf = candidate => candidate.strategy || candidate.type || 'css';
  const valueOf = candidate => candidate.value || candidate.selector;
  const strongLocator = candidate => strategyOf(candidate) === 'id' || strategyOf(candidate) === 'role' ||
    strategyOf(candidate) === 'css' && typeof valueOf(candidate) === 'string' && /#|\[[\w:-]+\s*=/.test(valueOf(candidate));
  const comparableRole = value => value === 'searchbox' ? 'textbox' : value;
  const cssString = value => '"' + String(value).replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/[\n\r\f]/g, character => '\\' + character.charCodeAt(0).toString(16) + ' ') + '"';
  function businessScopes(control, candidates) {
    const scopes = new Set();
    for (const attributes of [control.attributes, ...(Array.isArray(control.ancestors) ? control.ancestors.map(item => item && item.attributes) : [])]) {
      if (!attributes || typeof attributes !== 'object') continue;
      for (const key of businessAttributes) {
        if (typeof attributes[key] === 'string' && attributes[key]) scopes.add('[' + key + '=' + cssString(attributes[key]) + ']');
      }
    }
    const pattern = /\[\s*(?:data-order-id|data-record-id|data-row-id|data-item-id|data-key)\s*=\s*(?:"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'|[^\]\s]+)\s*\]/gi;
    for (const candidate of candidates) {
      const strategy = strategyOf(candidate);
      const selector = strategy === 'role' ? candidate.scope : strategy === 'css' ? valueOf(candidate) : null;
      if (typeof selector === 'string') for (const match of selector.matchAll(pattern)) scopes.add(match[0]);
    }
    return [...scopes];
  }
  function scopedCssRange(selector) {
    // A captured ancestor selector followed by a target range, never bare `a`.
    let quote = '', depth = 0, escaped = false, scoped = false;
    for (let index = 0; index < selector.length; index++) {
      const character = selector[index];
      if (escaped) { escaped = false; continue; }
      if (character === '\\') { escaped = true; continue; }
      if (quote) { if (character === quote) quote = ''; continue; }
      if (character === '"' || character === "'") { quote = character; continue; }
      if (character === '[' || character === '(') { depth++; continue; }
      if (character === ']' || character === ')') { depth--; continue; }
      if (!depth && character === ',') return false;
      if (!depth && /[\s>+~]/.test(character) && selector.slice(index + 1).trim() &&
          /#|\[\s*(?:id|data-[\w-]+)\s*=/.test(selector.slice(0, index))) scoped = true;
    }
    return scoped;
  }
  function locate(item) {
    const control = item.capture.control || {};
    const raw = Array.isArray(control.locatorCandidates) && control.locatorCandidates.length ? control.locatorCandidates : control.selectors || [];
    const candidates = Array.isArray(raw) ? raw.slice(0, 20) : [];
    const validCandidates = candidates.filter(candidate => candidate && typeof candidate === 'object');
    const scopes = businessScopes(control, validCandidates);
    const hasStrongLocator = validCandidates.some(strongLocator);
    // These are observed page names. `control.name` and annotation names can be human-written.
    const capturedName = compact(control.domNameHint || control.labelHint || control.text || control.accessibleName);
    const capturedRole = typeof control.role === 'string' ? control.role : control.role && control.role.value;
    const expectedRole = capturedRole || ({a: 'link', button: 'button'}[String(control.tagName || '').toLowerCase()]);
    const originalRole = comparableRole(expectedRole);
    const identityName = ['input', 'textarea', 'select'].includes(control.tagName) ? compact(control.labelHint) : capturedName;
    const checkName = task.workflowVersion === 'frontend-then-backend-v2' && identityName &&
      ['button', 'textbox', 'combobox', 'checkbox', 'radio'].includes(originalRole);
    const nameFallback = checkName ? {strategy: 'role', role: originalRole, name: identityName} : null;
    const observations = [];
    for (const candidate of nameFallback ? [...candidates, nameFallback] : candidates) {
      if (!candidate || typeof candidate !== 'object') continue;
      const strategy = strategyOf(candidate);
      const value = valueOf(candidate);
      let matches;
      let locator = strategy === 'role' ? {strategy, role: candidate.role, name: candidate.name,
        ...(candidate.scope !== undefined ? {scope: candidate.scope} : {})} : {strategy, selector: value};
      if (hasStrongLocator && !strongLocator(candidate)) {
        observations.push({locator, status: 'weak-fallback-blocked'}); continue;
      }
      try {
        if (strategy === 'css' && typeof value === 'string' && value.length <= 1500) matches = [...document.querySelectorAll(value)];
        else if (strategy === 'id' && typeof value === 'string' && value.length <= 1500) {
          const selector = /^[a-zA-Z_][\w-]*$/.test(value) ? '#' + value : '[id=' + cssString(value) + ']';
          matches = [...document.querySelectorAll(selector)];
        }
        else if (strategy === 'role' && typeof candidate.role === 'string' && typeof candidate.name === 'string') {
          if (candidate.scope !== undefined && (typeof candidate.scope !== 'string' || !candidate.scope.trim() || candidate.scope.length > 1500)) throw Error('invalid scope');
          const range = document.querySelectorAll(candidate.scope === undefined ? roleCandidates : candidate.scope);
          matches = [...range].filter(element => (candidate === nameFallback ? comparableRole(role(element)) : role(element)) === candidate.role && name(element) === candidate.name &&
            (candidate !== nameFallback || [...scopes].every(scope => element.closest(scope))));
        }
        else { observations.push({locator, status: 'invalid-locator'}); continue; }
      } catch (_) { observations.push({locator, status: 'invalid-locator'}); continue; }
      observations.push({locator, matchCount: matches.length});
      if (strategy === 'css' && matches.length > 1 && capturedName && expectedRole && scopedCssRange(value)) {
        // Older cards kept a real region CSS range but no semantic locator.
        matches = matches.filter(element => role(element) === expectedRole && name(element) === capturedName);
        locator = {strategy: 'role', role: expectedRole, name: capturedName, scope: value};
        observations.push({locator, matchCount: matches.length, source: 'captured-scope-and-dom-name',
          ...(matches.length === 0 ? {status: 'name-not-found'} : {})});
      }
      if (matches.length !== 1) continue;
      const element = matches[0];
      if (control.tagName && element.tagName.toLowerCase() !== String(control.tagName).toLowerCase()) {
        observations[observations.length - 1].status = 'tag-mismatch'; continue;
      }
      if (sensitive(element)) return {captureId: item.captureId, status: 'sensitive', locator, matchCount: 1, candidateEvidence: observations};
      if (checkName && (comparableRole(role(element)) !== originalRole || name(element) !== identityName)) {
        observations[observations.length - 1].status = 'identity-mismatch'; continue;
      }
      if (scopes.some(scope => !element.closest(scope))) {
        observations[observations.length - 1].status = 'identity-mismatch'; continue;
      }
      if (!scopes.length && role(element) === 'link' && (capturedName ? name(element) !== capturedName : !strongLocator(candidate))) {
        observations[observations.length - 1].status = 'identity-mismatch'; continue;
      }
      return {captureId: item.captureId, status: 'located', locator, matchCount: 1, ...evidence(element), candidateEvidence: observations, element};
    }
    const status = observations.some(item => item.status === 'identity-mismatch') ? 'identity-mismatch' :
      observations.some(item => item.status === 'name-not-found') ? 'not-found' :
      observations.some(item => item.matchCount > 1) ? 'ambiguous' :
      observations.some(item => item.status === 'weak-fallback-blocked') ? 'identity-mismatch' :
      observations.some(item => typeof item.matchCount === 'number') ? 'not-found' : 'invalid-locator';
    const counts = observations.filter(item => typeof item.matchCount === 'number');
    return {captureId: item.captureId, status, matchCount: counts.length ? counts[counts.length - 1].matchCount : 0, candidateEvidence: observations};
  }
  const publicControl = located => { const {element, ...result} = located; return result; };
  function discover() {
    const elements = [...document.querySelectorAll(roleCandidates)];
    const controls = [];
    for (const element of elements) {
      if (element.closest('#__cdp_control_picker_root__,[hidden],[inert]') || !visible(element) || sensitive(element)) continue;
      const elementRole = role(element);
      if (!['button', 'link', 'textbox', 'searchbox', 'checkbox', 'radio', 'combobox',
        'listbox', 'switch', 'tab', 'menuitem', 'spinbutton', 'slider'].includes(elementRole)) continue;
      if (controls.length === 40) return {controls, truncated: true};
      const elementName = name(element);
      let locator = null;
      if (/^[a-zA-Z_][\w-]{0,120}$/.test(element.id) && document.querySelectorAll('#' + element.id).length === 1) {
        locator = {strategy: 'css', selector: '#' + element.id};
      } else if (elementName && elements.filter(candidate => role(candidate) === elementRole && name(candidate) === elementName).length === 1) {
        locator = {strategy: 'role', role: elementRole, name: elementName};
      }
      controls.push({tagName: element.tagName.toLowerCase(), role: elementRole, name: elementName,
        visible: true, enabled: enabled(element), locator});
    }
    return {controls, truncated: false};
  }
  function discoverFromSample() {
    if (typeof task.captureId !== 'string' || !task.captureId || typeof task.regionSelector !== 'string' ||
        !task.regionSelector.trim() || task.regionSelector.length > 512 || /[\x00-\x1f\x7f]/.test(task.regionSelector)) {
      return blocked('invalid-discovery-scope', '样本发现需要 captureId 与明确的区域 CSS，二者必须成对提供。');
    }
    const regionSelector = task.regionSelector.trim();
    let regions;
    try { regions = [...document.querySelectorAll(regionSelector)]; }
    catch (_) { return blocked('invalid-discovery-scope', '区域 CSS 无效，未扩大到全页面。'); }
    if (regions.length !== 1) return blocked('discovery-region-not-unique', '区域必须当前精确匹配一个位置。', {regionMatchCount: regions.length});
    const item = Array.isArray(task.captures) && task.captures.find(item => item.captureId === task.captureId);
    if (!item) return blocked('capture-not-found', '样本控件不在本包范围内。');
    const found = locate(item);
    if (found.status !== 'located') return blocked('sample-not-located', '样本未通过唯一定位或敏感字段检查。', {controls: [publicControl(found)]});
    const sample = found.element;
    if (!found.visible || sample.closest('#__cdp_control_picker_root__,[hidden],[inert]')) {
      return blocked('sample-unavailable', '样本当前不可见或不在可用页面区域。');
    }
    const region = regions[0];
    if (!region.contains(sample)) return blocked('sample-outside-region', '所选区域未包含原样本，未搜索其它区域。');
    let peerSelector = null, peerElements = null;
    if (Object.prototype.hasOwnProperty.call(task, 'peerSelector')) {
      if (typeof task.peerSelector !== 'string' || !task.peerSelector.trim() || task.peerSelector.length > 512 || /[\x00-\x1f\x7f]/.test(task.peerSelector)) {
        return blocked('invalid-peer-selector', '同类过滤需要非空的相对 CSS，最多 512 字符。');
      }
      peerSelector = task.peerSelector.trim();
      let quote = '', brackets = 0, parentheses = 0, escaped = false;
      for (let index = 0; index < peerSelector.length; index++) {
        const character = peerSelector[index];
        if (escaped) { escaped = false; continue; }
        if (character === '\\') { escaped = true; continue; }
        if (quote) { if (character === quote) quote = ''; continue; }
        if (character === '"' || character === "'") { quote = character; continue; }
        if (character === '[') { brackets++; continue; }
        if (character === ']') { brackets--; continue; }
        if (character === '(') { parentheses++; continue; }
        if (character === ')') { parentheses--; continue; }
        if ((!brackets && !parentheses && character === ',') || (!brackets && character === ':' &&
            /^:(?:scope|nth-(?:last-)?(?:child|of-type)|(?:first|last|only)-(?:child|of-type))\b/i.test(peerSelector.slice(index)))) {
          return blocked('invalid-peer-selector', '同类过滤不接受顶层选择器列表、位置序号或 :scope；请使用如 h3 a 的结构选择。');
        }
      }
      try { peerElements = new Set(region.querySelectorAll(peerSelector)); }
      catch (_) { return blocked('invalid-peer-selector', '同类过滤 CSS 无效，未扩大到其它控件。'); }
      if (!peerElements.has(sample)) return blocked('sample-outside-peer-scope', '同类过滤未命中原样本，未搜索其它控件。');
    }
    const tag = sample.tagName.toLowerCase(), sampleRole = role(sample);
    const elements = [region, ...region.querySelectorAll(tag)].filter(element =>
      element.tagName.toLowerCase() === tag && role(element) === sampleRole && (!peerElements || peerElements.has(element)));
    const controls = [];
    let truncated = false;
    for (const element of elements) {
      if (element.closest('#__cdp_control_picker_root__,[hidden],[inert]') || !visible(element) || sensitive(element)) continue;
      if (controls.length === 40) { truncated = true; break; }
      const elementName = name(element);
      let locator = null;
      if (element.id && element.id.length <= 160) {
        const selector = '[id=' + cssString(element.id) + ']';
        if (document.querySelectorAll(selector).length === 1) locator = {strategy: 'css', selector};
      }
      if (!locator && elementName && sampleRole) {
        // Scope denotes target elements, not a container to search globally from.
        const scope = peerSelector ? ':is(' + regionSelector + ') ' + tag + ':is(' + peerSelector + ')' :
          element === region ? tag + ':is(' + regionSelector + ')' : ':is(' + regionSelector + ') ' + tag;
        const matches = [...document.querySelectorAll(scope)].filter(candidate =>
          role(candidate) === sampleRole && name(candidate) === elementName);
        if (matches.length === 1) locator = {strategy: 'role', role: sampleRole, name: elementName, scope};
      }
      controls.push({tagName: tag, role: sampleRole, name: elementName, visible: true, enabled: enabled(element), locator});
    }
    return {status: 'completed', actionAttempted: false, controls, truncated,
      sampleCaptureId: task.captureId, regionSelector,
      sampleParentTag: sample.parentElement ? sample.parentElement.tagName.toLowerCase() : '',
      ...(peerSelector ? {peerSelector} : {})};
  }
  try {
    if (task.actionPolicy !== undefined && task.actionPolicy !== 'infer-from-purpose') return blocked('unsupported-action-policy', '页面动作策略无效，未执行动作。');
    if (location.href !== task.expectedLiveUrl) return blocked('page-changed', '检查后页面路由已经变化，未操作控件。');
    if (task.operation === 'inspect') {
      const selected = Object.prototype.hasOwnProperty.call(task, 'captureId') ? task.captures.filter(item => item.captureId === task.captureId) : task.captures;
      if (!selected.length && Object.prototype.hasOwnProperty.call(task, 'captureId')) return blocked('capture-not-found', '控件不在本包范围内。');
      return {status: 'completed', actionAttempted: false, controls: selected.map(item => publicControl(locate(item)))};
    }
    if (task.operation === 'preflight') {
      const controls = task.captures.map(item => {
        const found = locate(item);
        if (found.status !== 'located') return {captureId: item.captureId, status: found.status};
        const status = found.visible && found.enabled ? 'ready' : 'unavailable';
        return {captureId: item.captureId, status, locator: found.locator,
          tagName: found.tagName, visible: found.visible, enabled: found.enabled};
      });
      const counts = {};
      for (const control of controls) counts[control.status] = (counts[control.status] || 0) + 1;
      const outcome = counts.ready === controls.length && !task.truncated ? 'ready' : 'check-controls';
      return {status: 'completed', actionAttempted: false, controls,
        evidence: {preflight: {outcome, counts, checked: controls.length, truncated: task.truncated}}};
    }
    if (task.operation === 'match-visible-text') {
      return {status: 'completed', actionAttempted: false, evidence: matchVisibleText(task.expectedText)};
    }
    if (task.operation === 'discover-controls') {
      if (['captureId', 'regionSelector', 'peerSelector'].some(key => Object.prototype.hasOwnProperty.call(task, key))) return discoverFromSample();
      return {status: 'completed', actionAttempted: false, ...discover()};
    }
    if (task.operation === 'read-page') return {status: 'completed', actionAttempted: false, evidence: visibleText()};
    const item = task.captures.find(item => item.captureId === task.captureId);
    if (!item) return blocked('capture-not-found', '控件不在本包范围内。');
    const found = locate(item);
    if (found.status !== 'located') return blocked('control-not-located', '控件未通过唯一定位或敏感字段检查。', {controls: [publicControl(found)]});
    if (!found.visible || (task.action !== 'read' && !found.enabled)) return blocked('control-unavailable', '控件不可见或当前不可操作。', {controls: [publicControl(found)]});
    const element = found.element;
    const action = task.action;
    const allowed = (item.capture.annotation || {}).allowedActions || [];
    if (task.actionPolicy !== 'infer-from-purpose' && (!Array.isArray(allowed) || !allowed.includes(action))) return blocked('action-not-allowed', '控件标注没有允许此动作。');
    const result = {action, captureId: item.captureId, actionDispatched: false, control: publicControl(found)};
    if (action === 'read') {
      result.text = element.matches('input,textarea,select,[contenteditable]') ? '' : compact(element.innerText || element.textContent, 1500);
      return {status: 'completed', actionAttempted: false, evidence: result};
    }
    if (task.expectedText) result._readbackBaseline = matchVisibleText(task.expectedText);
    if (action === 'fill') {
      if (!element.matches('input,textarea') || typeof task.value !== 'string') return blocked('invalid-fill', '只支持已明确参数的普通输入框。');
      const descriptor = Object.getOwnPropertyDescriptor(element.tagName.toLowerCase() === 'textarea' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype, 'value');
      if (!descriptor || !descriptor.set) return blocked('unsupported-fill', '页面输入框缺少标准值设置接口。');
      result.hadValueBefore = Boolean(element.value);
      result.overwroteDifferentValue = Boolean(element.value) && element.value !== task.value;
      attempted = true; descriptor.set.call(element, task.value);
      element.dispatchEvent(new Event('input', {bubbles: true})); element.dispatchEvent(new Event('change', {bubbles: true}));
      result.valueMatchesRequested = element.value === task.value;
    } else if (action === 'select') {
      if (!(element instanceof HTMLSelectElement) || typeof task.value !== 'string' || ![...element.options].some(option => option.value === task.value && !option.disabled)) return blocked('invalid-select', '所选项不存在、不可用或参数不明确。');
      attempted = true; Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(element, task.value);
      element.dispatchEvent(new Event('input', {bubbles: true})); element.dispatchEvent(new Event('change', {bubbles: true}));
      result.selectionMatchesRequested = element.value === task.value;
    } else if (action === 'check') {
      if (!element.matches('input[type="checkbox"],input[type="radio"]') || typeof task.value !== 'boolean' || (element.type === 'radio' && task.value === false && element.checked)) return blocked('invalid-check', '勾选需要可用的原生选项和明确状态。');
      if (element.checked !== task.value) { attempted = true; element.click(); }
      result.checkedMatchesRequested = element.checked === task.value;
    } else if (action === 'click') {
      if (typeof element.click !== 'function') return blocked('unsupported-click', '控件不支持标准前端点击。');
      attempted = true; element.click();
    } else return blocked('unsupported-action', '不支持此动作。');
    result.actionDispatched = attempted;
    return {status: 'completed', actionAttempted: attempted, evidence: result, businessSuccessVerified: false};
  } catch (_) {
    return {status: 'failed', actionAttempted: attempted, error: {code: 'page-operation-failed', message: '页面检查或操作中断；未自动重试，不能据此判断业务成功。'}};
  }
  };
  const answer = execute();
  answer._pageLocation = {url: location.href, title: document.title};
  return answer;
}
