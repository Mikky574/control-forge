/* CDP control picker. No business click/fill is performed. */
(() => {
  'use strict';
  if (window !== window.top && window.__CDP_PICKER_FRAME__ !== true) return;
  const VERSION = '1.1.10';
  if (window.__cdpControlPicker && window.__cdpControlPicker.state) {
    try {
      if (window.__cdpControlPicker.state().version === VERSION) {
        if (window.__CDP_PICKER_AUTO_ENABLE__ === true) window.__cdpControlPicker.enable();
        return;
      }
      window.__cdpControlPicker.disable();
    } catch (_) { /* Replace only this tool's prior instance. */ }
  }

  const MENU_ROLES = ['menuitem', 'menuitemcheckbox', 'menuitemradio'];
  const ACTIONABLE = [
    'button', 'a[href]', 'input', 'textarea', 'select', '[contenteditable="true"]',
    ...['button', 'link', 'textbox', 'checkbox', 'radio', 'combobox', 'switch', 'tab',
      'option', 'gridcell', ...MENU_ROLES].map(role => `[role="${role}"]`),
  ].join(',');
  const ATTRS = ['id', 'type', 'name', 'role', 'aria-label', 'aria-labelledby', 'data-testid', 'data-test-id', 'data-test', 'data-qa', 'data-action', 'data-field', 'data-col'];
  const BUSINESS_ATTRS = ['data-order-id', 'data-record-id', 'data-row-id', 'data-item-id', 'data-key'];
  const SAFE_ATTRS = [...ATTRS, ...BUSINESS_ATTRS];
  const registry = new Map();
  const listeners = [];
  let enabled = false;
  let jevCapture = false;
  let blockSensitive = window.__CDP_PICKER_BLOCK_SENSITIVE__ !== false;
  let jevRules = { ignoreSelectors: [], customRules: [] };
  const jevRecent = new WeakMap();
  const jevInputTimers = new WeakMap();
  const enteredParameters = new WeakSet();
  let lastParameter = null;
  let bannerDismissed = false;
  let host = null;
  let shadow = null;
  let ui = null;
  let selected = null;
  let highlighted = null;
  let hovered = null;
  let pointer = null;
  let pendingPick = null;
  let message = '';
  let toastTimer = null;
  let highlightTimer = null;
  let readyPending = false;
  let updatePending = false;
  let altRightGesture = false;
  let rightGestureTimer = null;
  let hoverHighlight = true;

  function compact(value, max = 160) {
    return String(value || '').replace(/\s+/g, ' ').trim().slice(0, max);
  }
  function token() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
    return `picker-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  }
  function cssString(value) {
    return '"' + String(value).replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/[\n\r\f]/g, char => `\\${char.charCodeAt(0).toString(16)} `) + '"';
  }
  function attrSelector(name, value) { return `[${name}=${cssString(value)}]`; }
  function safeAttributes(element) {
    const result = {};
    for (const name of SAFE_ATTRS) {
      const value = element.getAttribute(name);
      if (value && value.length <= 160) result[name] = value;
    }
    return result;
  }
  function isFormValue(element) {
    return element.matches('input,textarea,select,[contenteditable]:not([contenteditable="false"])') || element.isContentEditable;
  }
  function safeText(element) {
    if (!element || isFormValue(element)) return '';
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    let result = '';
    let node;
    let scanned = 0;
    while ((node = walker.nextNode()) && scanned++ < 80 && result.length < 240) {
      let parent = node.parentElement;
      let blocked = false;
      while (parent && parent !== element.parentElement) {
        if (parent.matches('script,style,noscript,input,textarea,select,[contenteditable]:not([contenteditable="false"])') || parent.isContentEditable || parent === host) { blocked = true; break; }
        parent = parent.parentElement;
      }
      if (!blocked) result += ' ' + node.textContent;
    }
    return compact(result);
  }
  function isSensitive(element) {
    if (!element.matches('input,textarea')) return false;
    const type = (element.getAttribute('type') || '').toLowerCase();
    const autocomplete = (element.getAttribute('autocomplete') || '').toLowerCase();
    const fieldName = element.getAttribute('name') || '';
    return type === 'password' || type === 'hidden' || /(?:current-password|new-password|one-time-code|cc-number|cc-csc)/.test(autocomplete) || /(?:password|passwd|secret|credential|access[_-]?token)/i.test(fieldName);
  }
  function shouldBlockSensitive(element) {
    return blockSensitive && isSensitive(element);
  }
  function setSecurityPolicy(policy) {
    if (policy && typeof policy === 'object' && 'blockSensitive' in policy) {
      blockSensitive = Boolean(policy.blockSensitive);
    }
    return { ok: true, blockSensitive };
  }
  function sanitizeJevSample(value) {
    const text = compact(value, 80);
    if (!text) return '';
    if (/^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/.test(text) || /\b\d{13,19}\b/.test(text) || /[^\s@]+@[^\s@]+\.[^\s@]+/.test(text) || /\b1[3-9]\d{9}\b/.test(text)) {
      return '<已脱敏输入>';
    }
    return text;
  }
  const WRITE_LABEL = /(?:删除|清空|移除|注销|支付|下单|付款|转账|提交订单|发布|归档|解绑|审批通过|保存修改|\bdelete\b|\bremove\b|\bdestroy\b|\bpay\b|\bcheckout\b|\bpurchase\b|\bpublish\b|\barchive\b|\bunlink\b)/i;
  const WRITE_PATH = /(?:^|\/)(?:delete|remove|destroy|pay|checkout|purchase|publish|archive|unlink)\/?$/i;
  const CONFIRM_LABEL = /^(?:提交|确定|确认|保存|submit|confirm|save)$/i;

  function searchSuggestion(element) {
    const option = element.closest('[role="option"]');
    const list = option?.closest('[role="listbox"]');
    if (!list) return false;
    if (list.closest('search,[role="search"]') ||
        list.closest('form')?.querySelector('input[type="search"],[role="searchbox"]')) return true;
    if (!list.id) return false;
    return Array.from(document.querySelectorAll('input[type="search"],[role="searchbox"]')).some(input =>
      ['aria-controls', 'aria-owns'].some(attribute => (input.getAttribute(attribute) || '').split(/\s+/).includes(list.id)));
  }

  const JEV_BUILTIN_RULES = [
    {
      kind: 'password_input',
      label: '密码/凭据输入框',
      risk: 'sensitive',
      purpose: '输入登录密码、验证码或安全凭据（本地 JEV 识别）',
      expectedResult: '写入密码或凭据字段，用于登录与身份验证',
      test: (el, info) => isSensitive(el) || (info.isTextInput && /(?:password|passwd|pwd|passcode|otp|密码|口令|验证码)/i.test(info.inputMeta)),
    },
    {
      kind: 'dangerous_write',
      label: '⚠️ 疑似写操作',
      risk: 'write_guard',
      purpose: '疑似修改或删除真实业务记录（请人工确认范围并在隔离环境测试）',
      expectedResult: '需人工确认是否允许执行写操作',
      test: (el, info) => info.writeEvidence.length > 0,
    },
    {
      kind: 'search_input',
      label: '搜索输入框',
      risk: 'readonly',
      purpose: '输入搜索关键词',
      expectedResult: '输入框填入关键词并可触发搜索',
      test: (el, info) => info.isTextInput && (info.type === 'search' || /(?:^|\b)(?:q|query|search|keyword)(?:\b|$)|搜索|查询|检索/i.test(info.inputMeta)),
    },
    {
      kind: 'submit_action',
      label: '查询按钮',
      risk: 'readonly',
      purpose: '提交查询条件并请求结果',
      expectedResult: '页面返回与查询条件一致的结果',
      test: (el, info) => info.isButton && (/^(?:搜索|查询|检索|查找|search\b|query\b)/i.test(info.actionLabel) ||
        (info.isSubmit && Boolean(info.form?.closest('[role="search"]')))),
    },
    {
      kind: 'submit_action',
      ruleId: 'unconfirmed_submit',
      label: '表单提交 · 待核验',
      risk: 'write_guard',
      purpose: '提交表单或确认操作，业务影响待核验',
      expectedResult: '',
      test: (el, info) => info.isButton && (info.isSubmit || CONFIRM_LABEL.test(info.actionLabel)),
    },
    {
      kind: 'pagination',
      label: '翻页控件',
      risk: 'readonly',
      purpose: '翻页或加载更多列表结果',
      expectedResult: '列表切换至目标页并保留原有筛选条件',
      test: (el, info) => Boolean(el.closest('nav,[role="navigation"],.pagination,[class*="paginat"]')) &&
        /(?:下一页|上一页|首页|末页|加载更多|\bnext\b|\bprev\b|\bpage\b|^\d+$)/i.test(info.haystack) ||
        /(?:下一页|上一页|加载更多|\bnext page\b|\bprevious page\b)/i.test(info.haystack),
    },
    {
      kind: 'download_link',
      label: '下载/导出',
      risk: 'readonly',
      purpose: '触发文件下载或数据导出',
      expectedResult: '浏览器开始下载目标文件',
      test: (el, info) => el.hasAttribute('download') || /\.(?:pdf|csv|xlsx?|zip|tar|gz|docx?)(?:[?#]|$)/i.test(info.href) || /(?:下载|导出|\bdownload\b|\bexport\b)/i.test(info.haystack),
    },
    {
      kind: 'search_suggestion',
      label: '搜索建议',
      risk: 'readonly',
      purpose: '选中搜索建议，具体跳转或填充行为待验证',
      expectedResult: '使用所选建议继续查询或打开对应结果',
      test: (el) => searchSuggestion(el),
    },
    {
      kind: 'menu_open',
      label: '菜单入口',
      risk: 'readonly',
      purpose: '展开菜单查看可用命令',
      expectedResult: '显示与此入口关联的菜单',
      test: (el, info) => MENU_ROLES.includes(info.role) &&
        (Boolean(el.closest('[role="menubar"]')) || ['menu', 'true'].includes(el.getAttribute('aria-haspopup'))),
    },
    {
      kind: 'menu_action',
      label: '菜单项 · 待核验',
      risk: 'unknown',
      purpose: '选中菜单命令，业务影响待核验',
      expectedResult: '',
      test: (el, info) => MENU_ROLES.includes(info.role),
    },
    {
      kind: 'view_zoom',
      label: '视图缩放',
      risk: 'readonly',
      purpose: '调整当前视图的显示比例',
      expectedResult: '视图按指定比例显示',
      test: (el, info) => (info.isTextInput || info.role === 'combobox') &&
        /^(?:缩放比例|zoom level|组合框名称为[:：]\s*缩放)(?:$|[。,.，])/i.test(info.label),
    },
    {
      kind: 'tab_select',
      label: '标签切换',
      risk: 'readonly',
      purpose: '切换标签以查看对应内容',
      expectedResult: '所选标签变为活动状态',
      test: (el, info) => info.role === 'tab',
    },
    {
      kind: 'grid_cell',
      label: '网格单元格 · 待核验',
      risk: 'unknown',
      purpose: '选中一个有 DOM 标识的单元格，读写行为待核验',
      expectedResult: '',
      test: (el, info) => info.role === 'gridcell',
    },
    {
      kind: 'select_option',
      label: '列表选项 · 待核验',
      risk: 'unknown',
      purpose: '选择列表中的候选项，后续行为待核验',
      expectedResult: '',
      test: (el, info) => info.role === 'option',
    },
    {
      kind: 'filter_control',
      label: '筛选/排序',
      risk: 'readonly',
      purpose: '切换筛选、排序或分类条件',
      expectedResult: '列表按所选条件刷新结果',
      test: (el, info) => info.tag === 'select' || ['combobox', 'listbox', 'checkbox', 'radio', 'switch'].includes(info.role) ||
        /(?:筛选|排序|过滤|分类|\bfilter\b|\bsort\b)/i.test(info.haystack),
    },
    {
      kind: 'text_input',
      label: '文本输入框',
      risk: 'readonly',
      purpose: '填写业务参数或文本内容',
      expectedResult: '输入框保留所填内容',
      test: (el, info) => info.isTextInput,
    },
    {
      kind: 'navigation_link',
      label: '导航/详情链接',
      risk: 'readonly',
      purpose: '点击打开目标页面或条目详情',
      expectedResult: '跳转到目标详情或新视图',
      test: (el, info) => info.tag === 'a' || info.role === 'link',
    },
    {
      kind: 'button_action',
      label: '交互按钮',
      risk: 'unknown',
      purpose: '控件可交互，具体用途待核验',
      expectedResult: '',
      test: (el, info) => info.isButton,
    },
  ];
  function jevClassify(element, trigger = 'inspect') {
    const tag = element.tagName.toLowerCase();
    const type = (element.getAttribute('type') || '').toLowerCase();
    const role = domRole(element);
    const label = labelHint(element, 120);
    const text = safeText(element);
    const placeholder = compact(element.getAttribute('placeholder'), 120);
    const nameAttr = compact(element.getAttribute('name'), 80);
    const idAttr = compact(element.getAttribute('id'), 80);
    const dataAction = compact(element.getAttribute('data-action'), 80);
    const href = compact(element.getAttribute('href'), 200);
    const isTextInput = (tag === 'textarea' || element.isContentEditable ||
      (tag === 'input' && !['button', 'submit', 'reset', 'checkbox', 'radio', 'range', 'file', 'image'].includes(type)));
    const inputMeta = [nameAttr, idAttr, placeholder, label, element.closest('[role="search"]') ? 'search' : ''].filter(Boolean).join(' ');
    const haystack = [label, text, placeholder, nameAttr, idAttr, dataAction].filter(Boolean).join(' ');
    const isButton = tag === 'button' || role === 'button';
    const isAction = isButton || tag === 'a' || role === 'link' || MENU_ROLES.includes(role);
    const form = element.form || null;
    const isSubmit = Boolean(form && ['button', 'input'].includes(tag) && ['submit', 'image'].includes(element.type));
    const actionLabel = label || text || ((tag === 'input' && isButton) ? compact(element.getAttribute('value'), 120) : '');
    const actionText = [actionLabel, dataAction].join(' ').trim();
    const formMethod = isSubmit ? (element.getAttribute('formmethod') || form.method).toLowerCase() : '';
    const destination = isSubmit ? element.getAttribute('formaction') || form.getAttribute('action') : href;
    const writeEvidence = [];
    if (isAction && WRITE_LABEL.test(actionText)) writeEvidence.push('action-label');
    if (isAction && destination) {
      try {
        if (WRITE_PATH.test(new URL(destination, document.baseURI).pathname)) writeEvidence.push('action-path');
      } catch (_) { /* An invalid destination is no evidence of an action. */ }
    }
    if (isButton && CONFIRM_LABEL.test(actionLabel)) {
      const dialog = element.closest('dialog,[role="dialog"],[role="alertdialog"]');
      const heading = dialog && (labelHint(dialog, 120) || compact(dialog.querySelector('h1,h2,h3,[role="heading"]')?.textContent, 120));
      if (heading && WRITE_LABEL.test(heading)) writeEvidence.push('confirmation-heading');
    }
    const info = { tag, type, role, label, text, placeholder, nameAttr, idAttr, href, isTextInput, inputMeta, haystack,
      isButton, form, isSubmit, actionLabel, writeEvidence };
    const rule = JEV_BUILTIN_RULES.find(candidate => candidate.test(element, info));
    const queryPost = rule?.kind === 'submit_action' && rule.risk === 'readonly' && formMethod === 'post';
    if (queryPost) {
      return {
        kind: 'submit_action', label: '查询（POST） · 待核验', risk: 'unknown',
        purpose: '控件文案指向查询，但表单使用 POST，业务影响待核验',
        expectedResult: '', matchedRule: 'builtin:search_post_conflict',
        evidence: ['search-intent', 'form-post'], reviewRequired: true, trigger,
      };
    }
    const protectedRule = rule?.risk === 'sensitive' || rule?.kind === 'dangerous_write';

    for (const custom of (protectedRule ? [] : jevRules.customRules)) {
      try {
        const m = custom.match || {};
        if (m.tag && m.tag.toLowerCase() !== tag) continue;
        if (m.selector && !element.matches(m.selector)) continue;
        if (m.textRegex && !new RegExp(m.textRegex, 'i').test(haystack)) continue;
        const riskySubmit = rule?.risk === 'write_guard' || (isSubmit && rule?.kind !== 'submit_action');
        return {
          kind: String(custom.kind || 'custom_rule'),
          label: compact(custom.label || custom.kind || '自定义规则', 40),
          risk: riskySubmit ? 'write_guard' : (custom.risk || 'unknown'),
          purpose: compact(custom.purpose || '按自定义规则识别的控件', 240),
          expectedResult: compact(custom.expectedResult || '', 200),
          matchedRule: 'custom:' + (custom.kind || 'rule'),
          reviewRequired: true,
          trigger,
        };
      } catch (_) { /* Ignore malformed custom rule. */ }
    }
    if (rule) {
      return {
        kind: rule.kind,
        label: rule.label,
        risk: rule.risk,
        purpose: rule.purpose,
        expectedResult: rule.expectedResult,
        matchedRule: 'builtin:' + (rule.ruleId || rule.kind),
        ...(writeEvidence.length ? { evidence: writeEvidence } : {}),
        reviewRequired: ['unknown', 'write_guard', 'sensitive'].includes(rule.risk),
        trigger,
      };
    }
    return {
      kind: 'content_region',
      label: '内容/结果区',
      risk: 'readback',
      purpose: '读取页面展示的业务内容或结果区域',
      expectedResult: '可稳定读回当前业务结果文本',
      matchedRule: 'builtin:content_region',
      reviewRequired: true,
      trigger,
    };
  }
  function setJevRules(rules) {
    if (!rules || typeof rules !== 'object') return { ok: false };
    jevRules = {
      ignoreSelectors: Array.isArray(rules.ignoreSelectors) ? rules.ignoreSelectors.filter(s => typeof s === 'string' && s.trim()) : [],
      customRules: Array.isArray(rules.customRules) ? rules.customRules.filter(r => r && typeof r === 'object') : [],
    };
    return { ok: true, ignoreCount: jevRules.ignoreSelectors.length, customCount: jevRules.customRules.length };
  }
  function updateJevBannerButton() {
    if (!ui || !ui.jevToggle) return;
    ui.jevToggle.textContent = jevCapture ? '交互捕捉：开' : '交互捕捉：关';
    ui.jevToggle.setAttribute('aria-pressed', jevCapture ? 'true' : 'false');
    if (jevCapture) ui.jevToggle.setAttribute('data-active', 'true');
    else ui.jevToggle.removeAttribute('data-active');
  }
  function setJevCapture(on) {
    jevCapture = Boolean(on);
    updateJevBannerButton();
    try {
      if (typeof window.__cdpControlPickerJevState === 'function') {
        const sent = window.__cdpControlPickerJevState(JSON.stringify({ schemaVersion: 1, jevCapture }));
        if (sent && typeof sent.catch === 'function') sent.catch(() => {});
      }
    } catch (_) {}
    if (enabled) {
      notify(jevCapture
        ? 'JEV 已开启：左键自动匹配控件，Alt＋右键可补充标注。'
        : 'JEV 已关闭：仍可用 Alt＋右键标注。', 4000);
    }
    return state();
  }
  function labelHint(element, limit = 160) {
    const explicit = compact(element.getAttribute('aria-label'), limit);
    if (explicit) return explicit;
    const ids = (element.getAttribute('aria-labelledby') || '').trim().split(/\s+/).filter(Boolean).slice(0, 4);
    const labelled = compact(ids.map(id => safeText(document.getElementById(id))).filter(Boolean).join(' '), limit);
    if (labelled) return labelled;
    if (element.labels && element.labels.length) return compact([...element.labels].slice(0, 3).map(safeText).join(' '), limit);
    return '';
  }
  function domRole(element) {
    if (element.getAttribute('role')) return compact(element.getAttribute('role'), 50);
    const tag = element.tagName.toLowerCase();
    if (tag === 'button') return 'button';
    if (tag === 'a' && element.hasAttribute('href')) return 'link';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'select') return element.multiple ? 'listbox' : 'combobox';
    if (tag === 'input') {
      const type = (element.getAttribute('type') || 'text').toLowerCase();
      return ({ button: 'button', submit: 'button', reset: 'button', image: 'button', checkbox: 'checkbox', radio: 'radio', range: 'slider', number: 'spinbutton', search: 'searchbox' })[type] || 'textbox';
    }
    return element.isContentEditable ? 'textbox' : '';
  }
  function summary(element) {
    return { tagName: element.tagName.toLowerCase(), attributes: safeAttributes(element), role: domRole(element), roleSource: 'dom-heuristic', labelHint: labelHint(element), text: safeText(element) };
  }
  function ownEvent(event) {
    return Boolean(host && (event.composedPath().includes(host) || event.target === host));
  }
  function localCount(selector) {
    try { return [...document.querySelectorAll(selector)].filter(element => element !== host).length; }
    catch (_) { return 0; }
  }
  function linkName(element) {
    return labelHint(element, 250) || compact(element.textContent, 250) || compact(element.getAttribute('title'), 250);
  }
  function namedLinks(scope, name) {
    return [...document.querySelectorAll(scope)].filter(element => element !== host &&
      element.matches('a[href]') && domRole(element) === 'link' && linkName(element) === name);
  }
  function selectorCandidates(element) {
    const tag = element.tagName.toLowerCase();
    const bases = [];
    const addBase = (value, priority, reason) => bases.push({ value, priority, reason });
    const id = element.getAttribute('id');
    if (id && id.length <= 160) addBase(window.CSS && CSS.escape ? `#${CSS.escape(id)}` : attrSelector('id', id), 100, 'id');
    for (const [name, priority] of [['data-testid', 98], ['data-test-id', 97], ['data-test', 96], ['data-qa', 95], ['data-action', 76], ['name', 72], ['aria-label', 70], ['data-field', 68], ['data-col', 65]]) {
      const value = element.getAttribute(name);
      if (value && value.length <= 160) addBase(`${tag}${attrSelector(name, value)}`, priority, name);
    }
    addBase(tag, 10, 'tag-only');
    const scoped = [];
    const named = [];
    const name = tag === 'a' && domRole(element) === 'link' ? linkName(element) : '';
    let ancestor = element.parentElement;
    for (let depth = 0; ancestor && depth < 7; depth++, ancestor = ancestor.parentElement) {
      if (ancestor === document.body || ancestor === document.documentElement) break;
      const scopes = [];
      for (const name of BUSINESS_ATTRS) {
        const value = ancestor.getAttribute(name);
        if (value && value.length <= 160) scopes.push({ value: `${ancestor.tagName.toLowerCase()}${attrSelector(name, value)}`, business: true });
      }
      for (const name of ['data-testid', 'id']) {
        const value = ancestor.getAttribute(name);
        if (value && value.length <= 160) scopes.push({ value: `${ancestor.tagName.toLowerCase()}${attrSelector(name, value)}`, business: false });
      }
      for (const scope of scopes) {
        if (name) {
          const selector = `${scope.value} a[href]`;
          const matches = namedLinks(selector, name);
          if (matches.length === 1 && matches[0] === element) {
            named.push({ strategy: 'role', role: 'link', name, scope: selector, matchCount: 1,
              _priority: (scope.business ? 185 : 109) - depth });
          }
        }
        for (const base of bases) scoped.push({ value: `${scope.value} ${base.value}`, priority: base.priority + (scope.business ? 100 : 25) - depth, reason: scope.business ? 'business-scope' : 'region-scope' });
      }
    }
    const deduped = new Map();
    for (const candidate of [...scoped, ...bases]) {
      if (!deduped.has(candidate.value)) deduped.set(candidate.value, { strategy: 'css', value: candidate.value, matchCount: localCount(candidate.value), reason: candidate.reason, _priority: candidate.priority });
    }
    return [...deduped.values(), ...new Map(named.map(candidate => [candidate.scope, candidate])).values()]
      .sort((a, b) => Number(b.matchCount === 1) - Number(a.matchCount === 1) || b._priority - a._priority ||
        (a.value || a.scope).length - (b.value || b.scope).length)
      .slice(0, 12).map(({ _priority, ...candidate }) => candidate);
  }
  function ancestorEvidence(element) {
    const result = [];
    let parent = element.parentElement;
    for (let depth = 0; parent && depth < 7 && result.length < 3; parent = parent.parentElement, depth++) {
      const attributes = safeAttributes(parent);
      if (BUSINESS_ATTRS.some(name => attributes[name]) || attributes['data-testid']) result.push({ tagName: parent.tagName.toLowerCase(), attributes });
    }
    return result;
  }
  function pageIdentity() {
    const current = new URL(window.location.href);
    return { url: current.protocol === 'http:' || current.protocol === 'https:' ? current.origin + current.pathname : current.protocol + current.pathname, origin: current.origin, path: current.pathname, title: compact(document.title, 200), frameChain: [] };
  }
  function bounds(element) {
    const rect = element.getBoundingClientRect();
    return { x: Math.round(rect.x), y: Math.round(rect.y), width: Math.round(rect.width), height: Math.round(rect.height) };
  }
  function remember(element) {
    const elementToken = token();
    registry.set(elementToken, typeof WeakRef === 'function' ? new WeakRef(element) : element);
    if (registry.size > 256) registry.delete(registry.keys().next().value);
    return elementToken;
  }
  function resolveElement(elementToken) {
    const saved = registry.get(elementToken);
    const element = saved && typeof saved.deref === 'function' ? saved.deref() : saved;
    return element && element.isConnected && element.ownerDocument === document ? element : null;
  }

  function createUI() {
    if (host && host.isConnected) return true;
    if (!document.documentElement) {
      if (!readyPending) { readyPending = true; document.addEventListener('DOMContentLoaded', onReady, { once: true }); }
      return false;
    }
    host = document.createElement('div');
    host.id = '__cdp_control_picker_root__';
    host.setAttribute('data-cdp-picker-ui', 'true');
    shadow = host.attachShadow({ mode: 'closed' });
    const css = `
      :host{all:initial!important;position:fixed!important;inset:0!important;width:100vw!important;height:100vh!important;z-index:2147483647!important;pointer-events:none!important;font-family:"Microsoft YaHei","Segoe UI",sans-serif!important;color:#142139!important;font-size:14px!important;line-height:1.55!important}
      *{box-sizing:border-box} [hidden]{display:none!important} button,input,textarea,select{font:inherit}button{cursor:pointer}button:focus-visible,input:focus-visible,textarea:focus-visible,select:focus-visible{outline:3px solid #317be8;outline-offset:2px}
      .banner{position:fixed;top:12px;left:12px;max-width:calc(100vw - 24px);padding:8px 9px 8px 11px;background:#142139;color:#fff;border-radius:9px;box-shadow:0 4px 24px #14213922;pointer-events:auto;display:flex;align-items:center;gap:7px;font-size:13px}.banner small{display:block;font-size:11px;color:#c7d8f0}.banner button{background:#fff;color:#142139;border:0;border-radius:5px;padding:5px 8px;white-space:nowrap}.banner button[data-active="true"]{background:#0b7c70;color:#fff}.banner .grip{cursor:grab;touch-action:none;user-select:none;padding-right:4px}.banner .grip[data-dragging]{cursor:grabbing}.banner .dismiss{background:transparent;color:#fff;font-size:18px;line-height:1;padding:6px}
      .jev-pill{display:inline-block;margin-top:5px;padding:3px 9px;border:1px solid #0b7c70;border-radius:999px;background:#ecfdf5;color:#065f46;font-size:12px;cursor:pointer}
      .jev-pill[data-risk="write_guard"]{border-color:#b42318;background:#fef2f2;color:#b42318}
      .visuals{all:initial;position:fixed;inset:0;margin:0;padding:0;width:100vw;height:100vh;max-width:none;max-height:none;border:0;background:transparent;overflow:visible;pointer-events:none;font:13px/1.5 "Microsoft YaHei","Segoe UI",sans-serif;color:#fff}.visuals::backdrop{background:transparent;pointer-events:none}
      .outline{position:fixed;border:3px solid #0b7c70;background:#0b7c7018;box-shadow:0 0 0 1px #fff;pointer-events:none;border-radius:3px}
      .target-label{position:fixed;max-width:min(460px,calc(100vw - 16px));padding:7px 10px;background:#075c54;color:#fff;border:1px solid #fff;border-radius:6px;box-shadow:0 3px 14px #14213933;pointer-events:none;overflow-wrap:anywhere}.target-label strong{display:block;font-size:13px}.target-label small{display:block;font-size:11px;color:#d8fff7}
      .panel{position:fixed;inset:auto;margin:0;color:inherit;width:390px;max-width:calc(100vw - 24px);max-height:calc(100vh - 24px);overflow:auto;padding:18px;background:#fff;border:1px solid #d2ddea;border-radius:12px;box-shadow:0 12px 44px #14213933;pointer-events:auto}.panel::backdrop{background:transparent}.panel h2{font-size:17px;margin:0 0 4px}.preview{font-size:12px;color:#5a6b83;overflow-wrap:anywhere;margin:0 0 13px}.panel label{font-size:13px;display:block;margin:11px 0 4px;font-weight:600}.panel input,.panel textarea,.panel select{display:block;width:100%;border:1px solid #bdcce0;border-radius:6px;background:#fff;color:#142139;padding:8px 10px;font-size:14px;min-height:38px}.panel textarea{resize:vertical;min-height:68px}.hint{font-size:12px;color:#5a6b83;margin-top:8px}.error{color:#b42318;font-size:13px;margin-top:9px}.actions{display:flex;justify-content:flex-end;gap:9px;margin-top:15px}.actions button{border:1px solid #c7d4e6;border-radius:6px;background:#fff;color:#142139;padding:7px 15px;min-height:36px}.actions button.primary{background:#175bd7;color:#fff;border-color:#175bd7}.toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);max-width:calc(100vw - 28px);padding:11px 16px;background:#142139;color:#fff;border-radius:8px;box-shadow:0 4px 24px #14213933;pointer-events:none;overflow-wrap:anywhere;font-size:13px}
      @media(prefers-reduced-motion:reduce){*{scroll-behavior:auto}} @media print{:host{display:none!important}}
    `;
    // Build nodes directly: pages enforcing Trusted Types reject HTML strings.
    // A constructed sheet also keeps this isolated UI styled under style-src CSP.
    try {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(css);
      shadow.adoptedStyleSheets = [sheet];
    } catch (_) {
      const style = document.createElement('style');
      style.textContent = css;
      shadow.append(style);
    }
    const node = (tag, attributes = {}, ...children) => {
      const element = document.createElement(tag);
      for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
      element.append(...children);
      return element;
    };
    shadow.append(
      node('div', { class: 'visuals', popover: 'manual', 'aria-hidden': 'true' },
        node('div', { class: 'outline', hidden: '' }),
        node('div', { class: 'target-label', hidden: '' }, node('strong'),
          node('small', {}, 'Alt+滚轮↑ 选外层，↓ 选内层；也可用 Alt+↑ / ↓'))),
      node('div', { class: 'banner', hidden: '' },
        node('div', { class: 'grip', title: '拖动提示' }, node('strong', {}, '控件采集模式'),
          node('small', {}, 'Alt＋右键标注 · Alt＋滚轮选内外层')),
        node('button', { type: 'button', 'data-ui': 'jev-toggle', 'aria-pressed': 'false', title: '左键自动匹配；Alt＋右键补充标注' }, '交互捕捉：关'),
        node('button', { type: 'button', 'data-ui': 'dismiss', 'aria-label': '隐藏提示，继续采集', title: '隐藏提示，继续采集' }, '隐藏'),
        node('button', { type: 'button', class: 'dismiss', 'data-ui': 'stop', 'aria-label': '停止采集', title: '停止采集，恢复网页右键' }, '×')),
      node('dialog', { class: 'panel', 'aria-label': '记录控件用途' },
        node('h2', {}, '记录这个控件'), node('p', { class: 'preview' }),
        node('form', { novalidate: '' },
          node('label', { for: 'picker-name' }, '控件名称'),
          node('input', { id: 'picker-name', name: 'name', maxlength: '120', autocomplete: 'off' }),
          node('label', { for: 'picker-description' }, '这个位置是做什么的？ ', node('span', { 'aria-hidden': 'true' }, '*')),
          node('button', { type: 'button', class: 'jev-pill', 'data-ui': 'jev-apply', hidden: '' }, '采用 JEV 建议用途'),
          node('textarea', { id: 'picker-description', name: 'description', maxlength: '1500', required: '', autofocus: '', placeholder: '例如：打开当前记录的只读详情' }),
          node('label', { for: 'picker-result' }, '预期结果'),
          node('input', { id: 'picker-result', name: 'result', maxlength: '500', autocomplete: 'off', placeholder: '例如：详情中显示相同的记录编号' }),
          node('p', { class: 'hint' }), node('div', { class: 'error', role: 'alert', hidden: '' }),
          node('div', { class: 'actions' },
            node('button', { type: 'button', 'data-ui': 'cancel' }, '取消'),
            node('button', { class: 'primary', type: 'submit' }, '保存控件卡')))),
      node('div', { class: 'toast', role: 'status', 'aria-live': 'polite', hidden: '' })
    );
    const find = selector => shadow.querySelector(selector);
    ui = { visuals: find('.visuals'), outline: find('.outline'), targetLabel: find('.target-label'), targetTitle: find('.target-label strong'), banner: find('.banner'), jevToggle: find('[data-ui="jev-toggle"]'), jevApply: find('[data-ui="jev-apply"]'), panel: find('.panel'), preview: find('.preview'), form: find('form'), name: find('#picker-name'), description: find('#picker-description'), result: find('#picker-result'), hint: find('.hint'), error: find('.error'), toast: find('.toast') };
    updateJevBannerButton();
    if (typeof ui.visuals.showPopover !== 'function') ui.visuals.removeAttribute('popover');
    const grip = find('.grip');
    let drag = null;
    grip.addEventListener('pointerdown', event => {
      if (!event.isPrimary || event.button !== 0) return;
      const rect = ui.banner.getBoundingClientRect();
      drag = { id: event.pointerId, x: event.clientX - rect.left, y: event.clientY - rect.top };
      grip.setPointerCapture(event.pointerId);
      grip.setAttribute('data-dragging', '');
    });
    grip.addEventListener('pointermove', event => {
      if (drag?.id === event.pointerId) placeBanner(event.clientX - drag.x, event.clientY - drag.y);
    });
    grip.addEventListener('lostpointercapture', () => {
      drag = null;
      grip.removeAttribute('data-dragging');
    });
    ui.jevToggle.addEventListener('click', () => setJevCapture(!jevCapture));
    ui.jevApply.addEventListener('click', () => {
      if (!selected?.jev) return;
      ui.description.value = selected.jev.purpose;
      if (!ui.result.value.trim() && selected.jev.expectedResult) ui.result.value = selected.jev.expectedResult;
      ui.description.focus();
    });
    find('[data-ui="dismiss"]').addEventListener('click', () => {
      bannerDismissed = true;
      ui.banner.hidden = true;
    });
    find('[data-ui="stop"]').addEventListener('click', stopFromBanner);
    find('[data-ui="cancel"]').addEventListener('click', closeForm);
    ui.panel.addEventListener('cancel', event => { event.preventDefault(); closeForm(); });
    ui.form.addEventListener('submit', saveForm);
    for (const name of ['click', 'dblclick', 'input', 'change', 'submit', 'pointerdown', 'pointermove', 'pointerup', 'mousedown', 'mouseup', 'contextmenu']) shadow.addEventListener(name, event => event.stopPropagation());
    for (const name of ['keydown', 'keypress', 'keyup', 'beforeinput', 'compositionstart', 'compositionupdate', 'compositionend', 'copy', 'cut', 'paste', 'focusin', 'focusout']) {
      ui.panel.addEventListener(name, event => event.stopPropagation());
    }
    document.documentElement.appendChild(host);
    ui.banner.hidden = !enabled || bannerDismissed;
    return true;
  }
  function onReady() { readyPending = false; if (enabled) createUI(); }
  function placeBanner(left, top) {
    const {width, height} = ui.banner.getBoundingClientRect();
    Object.assign(ui.banner.style, {
      left: `${Math.max(0, Math.min(left, innerWidth - width))}px`,
      top: `${Math.max(0, Math.min(top, innerHeight - height))}px`
    });
  }
  function resizeUI() {
    if (ui && !ui.banner.hidden && ui.banner.style.left) {
      const {left, top} = ui.banner.getBoundingClientRect();
      placeBanner(left, top);
    }
    updatePosition();
  }
  function notify(text, duration = 5000) {
    message = text;
    if (!createUI()) return;
    clearTimeout(toastTimer);
    ui.toast.textContent = text;
    ui.toast.hidden = false;
    toastTimer = setTimeout(() => { if (ui) ui.toast.hidden = true; }, duration);
  }
  function paint(element) {
    if (!ui) return;
    if ((!hoverHighlight && !highlighted) || !element || !element.isConnected) {
      ui.outline.hidden = true;
      ui.targetLabel.hidden = true;
      if (ui.visuals.hasAttribute('popover') && ui.visuals.matches(':popover-open')) ui.visuals.hidePopover();
      return;
    }
    const rect = element.getBoundingClientRect();
    ui.outline.hidden = rect.width <= 0 || rect.height <= 0 || rect.bottom < 0 || rect.right < 0 || rect.top > innerHeight || rect.left > innerWidth;
    Object.assign(ui.outline.style, { left: `${rect.left}px`, top: `${rect.top}px`, width: `${rect.width}px`, height: `${rect.height}px` });
    ui.targetLabel.hidden = ui.outline.hidden || Boolean(selected) || hovered?.element !== element;
    if (!ui.outline.hidden && ui.visuals.hasAttribute('popover') && !ui.visuals.matches(':popover-open')) {
      // Native top layer also covers controls inside a site's open modal dialog.
      ui.visuals.showPopover();
    }
    if (!ui.targetLabel.hidden) {
      const id = element.id ? `#${compact(element.id, 60)}` : '';
      const role = domRole(element);
    ui.targetTitle.textContent = `Alt＋右键：${element.tagName.toLowerCase()}${id}${role ? ` [${role}]` : ''} · 第 ${hovered.index + 1}/${hovered.chain.length} 层`;
      const label = ui.targetLabel.getBoundingClientRect();
      const left = Math.max(8, Math.min(rect.left, innerWidth - label.width - 8));
      let top = rect.top - label.height - 7;
      if (top < 8) top = Math.min(innerHeight - label.height - 8, rect.bottom + 7);
      Object.assign(ui.targetLabel.style, { left: `${left}px`, top: `${Math.max(8, top)}px` });
    }
  }
  function positionPanel() {
    if (!selected || !ui?.panel.open) return;
    if (!selected.element.isConnected) {
      ui.error.textContent = '页面已重绘，原控件已失效。请取消后重新选择。';
      ui.error.hidden = false;
      paint(null);
      return;
    }
    const rect = selected.element.getBoundingClientRect();
    const panel = ui.panel.getBoundingClientRect();
    const left = Math.max(12, Math.min(rect.left, innerWidth - panel.width - 12));
    let top = rect.bottom + 8;
    if (top + panel.height > innerHeight - 12) top = rect.top - panel.height - 8;
    top = Math.max(12, Math.min(top, innerHeight - panel.height - 12));
    Object.assign(ui.panel.style, { left: `${left}px`, top: `${top}px` });
  }
  function updatePosition() {
    if (updatePending) return;
    updatePending = true;
    requestAnimationFrame(() => {
      updatePending = false;
      if (!selected && pointer) updateHover(document.elementFromPoint(pointer.x, pointer.y));
      paint(selected ? selected.element : hovered?.element || highlighted);
      positionPanel();
    });
  }
  function closeForm() {
    pendingPick = null;
    selected = null;
    highlighted = null;
    hovered = null;
    if (!ui) return;
    paint(null);
    if (ui.panel.open) ui.panel.close();
  }
  function showForm(element, clicked) {
    if (!createUI()) return;
    clearTimeout(highlightTimer);
    const candidates = selectorCandidates(element);
    const elementSummary = summary(element);
    const jev = jevClassify(element, 'right-click');
    selected = { element, clicked, elementSummary, candidates, jev, elementToken: remember(element) };
    highlighted = element;
    ui.preview.textContent = `${elementSummary.tagName} · [${jev.label}] · ${elementSummary.labelHint || elementSummary.text || '无可用名称；请补充用途'}`;
    if (ui.jevApply) {
      ui.jevApply.hidden = false;
      ui.jevApply.setAttribute('data-risk', jev.risk || 'readonly');
      ui.jevApply.textContent = `采用 JEV 建议：${jev.label}`;
    }
    ui.description.placeholder = `建议用途：${jev.purpose}`;
    const label = elementSummary.labelHint || elementSummary.text;
    const role = elementSummary.role;
    const form = element.closest('form');
    const kind = role === 'button' ? '按钮' : ['textbox', 'searchbox'].includes(role) ? '输入框' : '';
    const hasOtherKind = label && kind && form && [...form.querySelectorAll('button,input,textarea')].some(other => {
      const otherRole = domRole(other);
      return other !== element && (kind === '按钮' ? ['textbox', 'searchbox'].includes(otherRole) : otherRole === 'button')
        && (labelHint(other) || safeText(other)) === label;
    });
    ui.name.value = compact(hasOtherKind ? `${label}（${kind}）` : label || elementSummary.tagName, 120);
    ui.description.value = '';
    ui.result.value = '';
    ui.error.hidden = true;
    ui.error.textContent = '';
    const unique = candidates.find(candidate => candidate.matchCount === 1);
    ui.hint.textContent = unique ? '当前位置已有唯一线索，学习时会在实际页面重新核对。' : '当前位置可能匹配多项。照常填写用途，ZCode 会在实际页面根据用途和所在区域查找。';
    // Use the top layer so the site's modal or focus trap can't reclaim this field.
    if (!ui.panel.open) ui.panel.showModal();
    paint(element);
    positionPanel();
  }
  function saveForm(event) {
    event.preventDefault();
    event.stopPropagation();
    if (!selected || !selected.element.isConnected) { ui.error.textContent = '原控件已失效，请取消后重新选择。'; ui.error.hidden = false; return; }
    const description = ui.description.value.trim();
    if (!description) { ui.error.textContent = '请先说明这个控件的功能或用途。'; ui.error.hidden = false; ui.description.focus(); return; }
    const element = selected.element;
    if (isSensitive(element)) { ui.error.textContent = '不采集密码或凭据输入控件。'; ui.error.hidden = false; return; }
    const candidates = selectorCandidates(element);
    const card = {
      schemaVersion: 1,
      captureId: `cap-${token()}`,
      createdAt: new Date().toISOString(),
      page: pageIdentity(),
      control: {
        ...summary(element),
        id: element.getAttribute('id') || '',
        type: element.getAttribute('type') || '',
        name: compact(ui.name.value, 120) || selected.elementSummary.tagName,
        domNameHint: labelHint(element) || safeText(element),
        nameSource: 'user-or-dom-hint-not-accessibility-tree',
        selectors: candidates,
        locatorCandidates: candidates,
        ancestors: ancestorEvidence(element),
        closestActionableAncestor: element.matches(ACTIONABLE) ? summary(element) : null,
        clickedTagName: selected.clicked.tagName.toLowerCase(),
        usedActionableAncestor: selected.clicked !== element && element.matches(ACTIONABLE),
        bounds: bounds(element),
        jev: selected.jev || jevClassify(element, 'right-click')
      },
      annotation: { name: compact(ui.name.value, 120) || selected.elementSummary.tagName, description: description.slice(0, 1500), expectedResult: ui.result.value.trim().slice(0, 500) },
      validation: { status: 'draft', runtimeValidation: 'unvalidated', capturedAt: new Date().toISOString(), uniqueCandidateCount: candidates.filter(candidate => candidate.matchCount === 1).length, note: '采集唯一性不等于刷新后复用或业务动作验证；未执行点击或填写。' },
      ephemeral: { elementToken: selected.elementToken }
    };
    if (typeof window.__cdpControlPickerSave !== 'function') { ui.error.textContent = '桌面保存通道未连接；请检查控制面板后重试。'; ui.error.hidden = false; return; }
    try {
      window.__cdpControlPickerSave(JSON.stringify(card));
      closeForm();
      notify('控件卡已发送到桌面，等待保存确认。');
    } catch (_) { ui.error.textContent = '发送失败，内容仍保留。请检查控制面板后重试。'; ui.error.hidden = false; }
  }
  function ordinaryElement(element) {
    return element instanceof Element && element !== host && !host?.contains(element) &&
      element.getRootNode() === document && !element.shadowRoot && !element.tagName.includes('-') &&
      !element.closest('iframe,frame,canvas,object,embed');
  }
  function eventInCaptureView(event) {
    return window.__CDP_PICKER_BROWSER_EVENTS__ !== true ||
      (event.isTrusted && document.visibilityState === 'visible');
  }
  function updateHover(clicked) {
    if (!ordinaryElement(clicked)) { hovered = null; return; }
    if (hovered?.clicked === clicked && hovered.element.isConnected &&
        hovered.chain.every((element, index) => !index || hovered.chain[index - 1].parentElement === element)) return;
    const chain = [];
    for (let element = clicked; ordinaryElement(element) && element !== document.body && element !== document.documentElement; element = element.parentElement) {
      chain.push(element);
    }
    if (!chain.length) { hovered = null; return; }
    const actionable = chain.findIndex(element => element.matches(ACTIONABLE));
    const index = Math.max(0, actionable);
    hovered = {clicked, chain, index, element: chain[index]};
  }
  function onPointerMove(event) {
    if (!enabled || selected || event.buttons || !eventInCaptureView(event)) return;
    clearTimeout(highlightTimer);
    highlighted = null;
    if (ownEvent(event)) { hovered = null; pointer = null; paint(null); return; }
    pointer = {x: event.clientX, y: event.clientY};
    const path = event.composedPath();
    const clicked = path.find(item => item instanceof Element);
    if (path.some(item => item instanceof ShadowRoot)) hovered = null;
    else updateHover(clicked);
    paint(hovered?.element);
  }
  function clearHover() {
    pointer = null;
    hovered = null;
    if (!selected) paint(null);
  }
  function changeLayer(direction, event) {
    if (!enabled || selected || !hovered || !hovered.element.isConnected) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    hovered.index = Math.max(0, Math.min(hovered.chain.length - 1, hovered.index + direction));
    hovered.element = hovered.chain[hovered.index];
    paint(hovered.element);
  }
  function onWheel(event) {
    if (event.altKey && event.deltaY && !ownEvent(event)) changeLayer(event.deltaY < 0 ? 1 : -1, event);
  }
  function blockRightMouse(event) {
    if (!enabled || ownEvent(event) || event.button !== 2 || !eventInCaptureView(event)) return;
    if (event.type === 'pointerdown' || (event.type === 'mousedown' && !altRightGesture)) {
      clearTimeout(rightGestureTimer);
      altRightGesture = event.altKey;
      pendingPick = null;
    }
    if (!altRightGesture) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    // Keep the original target before page right-button handlers can redraw it.
    // Open after release so the modal does not interrupt the mouse gesture itself.
    if (!selected && event.type === 'pointerdown') {
      pendingPick = null;
      pickEvent(event, true);
    } else if (!selected && event.type === 'mousedown' && !pendingPick) {
      pickEvent(event, true);
    }
    if (!selected && (event.type === 'pointerup' || event.type === 'mouseup')) {
      // Finish dispatching the release before a modal changes the hit target.
      setTimeout(() => { if (enabled && !selected) commitPick(); }, 0);
    }
    if (event.type === 'pointerup' || event.type === 'mouseup') {
      clearTimeout(rightGestureTimer);
      rightGestureTimer = setTimeout(() => { altRightGesture = false; }, 350);
    }
  }
  function commitPick() {
    if (!pendingPick) return;
    const {element, clicked} = pendingPick;
    pendingPick = null;
    if (element.isConnected) showForm(element, clicked);
  }
  function pickEvent(event, defer = false) {
    const path = event.composedPath();
    const clicked = path.find(item => item instanceof Element);
    if (!clicked) return;
    if (path.some(item => item instanceof ShadowRoot) || clicked.getRootNode() !== document || clicked.shadowRoot || clicked.tagName.includes('-')) {
      notify('此目标涉及 Shadow DOM 或 Web 组件边界，请改选普通 DOM 控件。'); return;
    }
    if (clicked.closest('iframe,frame,canvas,object,embed')) { notify('请在 iframe 载入后直接指向其中的 DOM 控件。Canvas 绘制内容没有独立 DOM 位置。'); return; }
    updateHover(clicked);
    const element = hovered?.element;
    if (!element) return;
    if (shouldBlockSensitive(element)) { closeForm(); notify('不采集密码、验证码或凭据输入控件，也不会读取输入值。'); return; }
    pendingPick = {element, clicked};
    if (!defer) commitPick();
  }
  function onContextMenu(event) {
    if (!enabled || ownEvent(event) || event.button !== 2 || !(event.altKey || altRightGesture) || !eventInCaptureView(event)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!altRightGesture && !selected && !pendingPick) pickEvent(event);
  }
  function jevIgnored(element) {
    for (const sel of (jevRules.ignoreSelectors || [])) {
      try { if (element.matches(sel) || element.closest(sel)) return true; } catch (_) {}
    }
    return false;
  }
  function jevAutoSave(element, clicked, trigger, extra = {}) {
    if (!enabled || !jevCapture || selected || !ordinaryElement(element) || jevIgnored(element)) return;
    if (shouldBlockSensitive(element)) { notify('JEV 已自动跳过密码或敏感输入控件。', 3000); return; }
    const now = Date.now();
    const prev = jevRecent.get(element);
    const individualClick = window.__CDP_PICKER_BROWSER_EVENTS__ === true && trigger === 'left-click';
    if (!individualClick && prev && prev.trigger === trigger && now - prev.ts < 1200 && prev.sample === (extra.sample || '')) return;
    jevRecent.set(element, { trigger, ts: now, sample: extra.sample || '' });

    const jev = { ...jevClassify(element, trigger), ...extra };
    const candidates = selectorCandidates(element);
    jev.locatorStatus = candidates.some(candidate => candidate.matchCount === 1 && candidate.reason !== 'tag-only')
      ? 'unique-in-document' : 'needs-review';
    if (jev.locatorStatus === 'needs-review') jev.reviewRequired = true;
    const elSummary = summary(element);
    const rawName = elSummary.labelHint || elSummary.text || compact(element.getAttribute('placeholder'), 60) || jev.label;
    const name = compact(rawName, 120) || elSummary.tagName;
    const sampleNote = extra.sample ? `（样本：${extra.sample}）` : '';
    const desc = compact(`${jev.purpose}${sampleNote}`, 1500);
    const card = {
      schemaVersion: 1,
      captureId: `cap-${token()}`,
      createdAt: new Date().toISOString(),
      page: pageIdentity(),
      control: {
        ...elSummary,
        id: element.getAttribute('id') || '',
        type: element.getAttribute('type') || '',
        name,
        domNameHint: labelHint(element) || safeText(element),
        nameSource: 'jev-auto-capture',
        selectors: candidates,
        locatorCandidates: candidates,
        ancestors: ancestorEvidence(element),
        closestActionableAncestor: element.matches(ACTIONABLE) ? elSummary : null,
        clickedTagName: (clicked || element).tagName.toLowerCase(),
        usedActionableAncestor: clicked && clicked !== element && element.matches(ACTIONABLE),
        bounds: bounds(element),
        jev,
      },
      annotation: { name, description: desc, expectedResult: jev.expectedResult || '' },
      validation: { status: 'draft', runtimeValidation: 'unvalidated', capturedAt: new Date().toISOString(), uniqueCandidateCount: candidates.filter(candidate => candidate.matchCount === 1).length, note: 'JEV 记录了用户的交互；控件用途、跨刷新定位和业务结果尚未验证。' },
      ephemeral: { elementToken: remember(element) },
    };
    if (typeof window.__cdpControlPickerSave === 'function') {
      try {
        window.__cdpControlPickerSave(JSON.stringify(card));
        if (!bannerDismissed) notify(`JEV 匹配 [${jev.label}]：${name}（Alt＋右键可补充说明）`, 3200);
      } catch (_) {}
    }
  }
  function onJevLeftClick(event) {
    if (!enabled || !jevCapture || selected || ownEvent(event) || !event.isTrusted || event.button !== 0 ||
        event.detail === 0 || !eventInCaptureView(event)) return;
    const path = event.composedPath();
    if (path.some(item => item instanceof ShadowRoot)) return;
    const clicked = path.find(item => item instanceof Element);
    if (!clicked || !ordinaryElement(clicked)) return;
    const target = clicked.closest(ACTIONABLE) || (window.__CDP_PICKER_BROWSER_EVENTS__ === true ? clicked : null);
    if (!target || target === document.body || target === document.documentElement || !ordinaryElement(target)) return;
    if (target.matches(':disabled') || target.closest('[aria-disabled="true"]')) return;
    jevAutoSave(target, clicked, 'left-click');
  }
  function flushJevInput(element, trigger = 'input') {
    const timer = jevInputTimers.get(element);
    if (timer) { clearTimeout(timer); jevInputTimers.delete(element); }
    if (!enabled || !jevCapture || selected || !ordinaryElement(element) || shouldBlockSensitive(element)) return;
    const rawVal = 'value' in element ? element.value : element.textContent;
    const sample = isSensitive(element) ? compact(rawVal, 80) : sanitizeJevSample(rawVal);
    if (!sample) return;
    jevAutoSave(element, element, trigger, { sample, submittedWithEnter: trigger === 'input+enter' });
  }
  function onJevInput(event) {
    if (!enabled || !jevCapture || selected || ownEvent(event) || !eventInCaptureView(event)) return;
    const el = event.target;
    if (!(el instanceof Element) || !ordinaryElement(el) || !isFormValue(el)) return;
    if (window.__CDP_PICKER_RECORD_INPUT_INTENT__ === true) {
      if (event.isTrusted && !isSensitive(el) && !enteredParameters.has(el)) {
        enteredParameters.add(el);
        const key = el.id || el.getAttribute('name');
        const now = Date.now();
        if (key && lastParameter?.key === key && now - lastParameter.at < 1000) return;
        lastParameter = {key, at:now};
        jevAutoSave(el, el, 'parameter-input');
      }
      return;
    }
    if (shouldBlockSensitive(el)) return;
    const prev = jevInputTimers.get(el);
    if (prev) clearTimeout(prev);
    jevInputTimers.set(el, setTimeout(() => flushJevInput(el, 'input'), 450));
  }
  function onJevBlur(event) {
    if (!enabled || !jevCapture || selected || ownEvent(event)) return;
    const el = event.target;
    if (el instanceof Element) enteredParameters.delete(el);
    if (el instanceof Element && jevInputTimers.has(el)) flushJevInput(el, 'input');
  }
  function onKeyDown(event) {
    if (!window.__CDP_PICKER_JEV_CLICKS_ONLY__ && enabled && jevCapture && !selected && !ownEvent(event) && event.key === 'Enter' && !event.isComposing) {
      const el = event.target;
      if (el instanceof Element && ordinaryElement(el) && isFormValue(el) && !shouldBlockSensitive(el)) {
        flushJevInput(el, 'input+enter');
      }
    }
    if (enabled && !selected && event.altKey && !event.isComposing && !ownEvent(event) && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      changeLayer(event.key === 'ArrowUp' ? 1 : -1, event);
      return;
    }
    if (enabled && event.key === 'Escape' && !event.isComposing && (pendingPick || ui?.panel.open)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      closeForm();
    }
  }
  function listen(target, name, handler, options) {
    target.addEventListener(name, handler, options);
    listeners.push(() => target.removeEventListener(name, handler, options));
  }
  function enable() {
    if (window.__CDP_PICKER_AUTO_ENABLE__ === true) {
      jevCapture = window.__CDP_PICKER_AUTO_JEV__ === true;
      blockSensitive = window.__CDP_PICKER_BLOCK_SENSITIVE__ !== false;
      hoverHighlight = window.__CDP_PICKER_HOVER_HIGHLIGHT__ !== false;
      setJevRules(window.__CDP_PICKER_JEV_RULES__ || {});
    }
    if (enabled) { createUI(); updateJevBannerButton(); return state(); }
    enabled = true;
    bannerDismissed = window.__CDP_PICKER_HIDE_BANNER__ === true;
    for (const name of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'auxclick']) listen(window, name, blockRightMouse, { capture: true, passive: false });
    listen(window, 'pointermove', onPointerMove, {capture: true, passive: true});
    listen(window, 'wheel', onWheel, {capture: true, passive: false});
    listen(document, 'pointerleave', clearHover, {passive: true});
    listen(window, 'blur', clearHover);
    listen(window, 'contextmenu', onContextMenu, { capture: true, passive: false });
    listen(window, 'click', onJevLeftClick, { capture: true, passive: true });
    if (!window.__CDP_PICKER_JEV_CLICKS_ONLY__ || window.__CDP_PICKER_RECORD_INPUT_INTENT__ === true) {
      listen(document, 'input', onJevInput, { capture: true, passive: true });
      listen(document, 'blur', onJevBlur, { capture: true, passive: true });
    }
    listen(window, 'keydown', onKeyDown, true);
    listen(window, 'scroll', updatePosition, { capture: true, passive: true });
    listen(window, 'resize', resizeUI, { passive: true });
    createUI();
    message = '采集已开启。Alt＋右键标注；Alt＋滚轮或 Alt＋上下键切换内外层。';
    return state();
  }
  function disable() {
    enabled = false;
    pointer = null;
    pendingPick = null;
    altRightGesture = false;
    clearTimeout(rightGestureTimer);
    closeForm();
    for (const remove of listeners.splice(0)) remove();
    if (readyPending) { document.removeEventListener('DOMContentLoaded', onReady); readyPending = false; }
    clearTimeout(toastTimer);
    clearTimeout(highlightTimer);
    if (host) host.remove();
    host = null; shadow = null; ui = null;
    message = '采集已关闭，已移除本工具的浮层和监听。';
    return state();
  }
  function stopFromBanner() {
    if (!enabled) return state();
    const ticket = window.__CDP_PICKER_STOP_TICKET__;
    window.__CDP_PICKER_AUTO_ENABLE__ = false;
    const stopped = disable();
    try {
      if (typeof window.__cdpControlPickerStopped === 'function') {
        const sent = window.__cdpControlPickerStopped(JSON.stringify({
          schemaVersion: 1, reason: 'user-stop', source: 'banner', ticket
        }));
        // Desktop acknowledgement can be asynchronous; local stop always wins.
        if (sent && typeof sent.catch === 'function') sent.catch(() => {});
      }
    } catch (_) { /* Preserve local stop if the desktop bridge is unavailable. */ }
    return stopped;
  }
  function highlight(card) {
    const identity = card && card.page;
    if (identity && (identity.origin && identity.origin !== location.origin || identity.path && identity.path !== location.pathname)) return { ok: false, reason: 'wrong-page', message: '当前页面与卡片的 origin/path 不一致。' };
    const control = card && card.control || {};
    const candidates = control.selectors || control.locatorCandidates || card && card.selectorCandidates || [];
    let bestCount = 0;
    for (const candidate of candidates) {
      const named = candidate?.strategy === 'role' && candidate.role === 'link' && candidate.scope && candidate.name;
      if (typeof candidate !== 'string' && candidate.strategy && candidate.strategy !== 'css' && !named) continue;
      const value = typeof candidate === 'string' ? candidate : candidate.value || candidate.selector;
      if (!named && typeof value !== 'string') continue;
      let matches;
      try {
        matches = (named ? namedLinks(candidate.scope, candidate.name) : [...document.querySelectorAll(value)])
          .filter(element => element !== host && !shouldBlockSensitive(element));
      } catch (_) { continue; }
      bestCount = Math.max(bestCount, matches.length);
      if (matches.length !== 1) continue;
      const element = matches[0];
      if (control.tagName && element.tagName.toLowerCase() !== control.tagName.toLowerCase()) continue;
      const rect = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      if (rect.width <= 0 || rect.height <= 0 || style.visibility === 'hidden' || style.display === 'none') continue;
      if (!createUI()) return { ok: false, reason: 'page-not-ready' };
      clearTimeout(highlightTimer);
      highlighted = element;
      paint(element);
      highlightTimer = setTimeout(() => { if (!selected && ui) { ui.outline.hidden = true; highlighted = null; if (!enabled) { host.remove(); host = null; shadow = null; ui = null; } } }, 5000);
      return { ok: true, matchCount: 1, ...(named ? { locator: candidate } : { selector: value }),
        bounds: bounds(element), validation: 'highlight-only-not-business-validation' };
    }
    return { ok: false, matchCount: bestCount, reason: bestCount > 1 ? 'multiple-matches' : 'no-unique-visible-match', message: '未找到符合类型的唯一可见控件；未选择 first/nth。' };
  }
  function state() {
    return { version: VERSION, enabled, jevCapture, blockSensitive, bannerVisible: Boolean(ui && !ui.banner.hidden), formOpen: Boolean(selected && ui?.panel.open), hoverTarget: hovered ? {tagName: hovered.element.tagName.toLowerCase(), id: hovered.element.id || '', layer: hovered.index + 1, layerCount: hovered.chain.length} : null, support: window.__CDP_PICKER_FRAME__ === true ? 'ordinary-iframe-dom' : 'ordinary-main-frame-only', limitations: ['shadow-dom', 'canvas', 'earlier-page-window-mouse-listeners'], message };
  }
  const api = { enable, disable, highlight, state, setJevCapture, setJevRules, setSecurityPolicy, jevClassify,
    setHoverHighlight(on) {
      hoverHighlight = Boolean(on);
      paint(hovered?.element);
    },
  };
  Object.defineProperty(api, '_resolveElement', { value: resolveElement, enumerable: false });
  Object.defineProperty(window, '__cdpControlPicker', { value: api, configurable: true });
  if (window.__CDP_PICKER_AUTO_ENABLE__ === true) enable();
})();
