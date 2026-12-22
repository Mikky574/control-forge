// Real Chromium regression for JEV fast rule classifier, left-click/input capture,
// privacy redaction, and right-click modal suggestion pill.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const {chromium} = require('playwright');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'control_forge', 'browser', 'page_picker.js'), 'utf8');

test('reattaching to a document applies both enabled and disabled interaction capture states', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage();
    await page.setContent('<button id="sample">查询</button>');
    for (const capture of [false, true, false]) {
      await page.evaluate(capture => {
        window.__cdpControlPicker?.disable();
        window.__CDP_PICKER_AUTO_ENABLE__ = true;
        window.__CDP_PICKER_AUTO_JEV__ = capture;
      }, capture);
      await page.evaluate(source);
      const state = await page.evaluate(() => window.__cdpControlPicker.state());
      assert.equal(state.enabled, true);
      assert.equal(state.jevCapture, capture);
    }
  } finally {
    await browser.close();
  }
});
const exposePickerRoot = `
  const attach = Element.prototype.attachShadow;
  Element.prototype.attachShadow = function (options) {
    const root = attach.call(this, options);
    if (this.id === '__cdp_control_picker_root__') window.testPickerRoot = root;
    return root;
  };
`;

test('JEV classifies controls, captures left-click & input+enter, blocks passwords, redacts tokens, and keeps right-click modal', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage({viewport: {width: 900, height: 700}});
    const saved = [];
    await page.exposeFunction('__cdpControlPickerSave', data => saved.push(JSON.parse(data)));
    await page.setContent(`<!doctype html><title>JEV Fixture</title><main style="margin-top:90px">
      <form id="search-form" onsubmit="event.preventDefault()">
        <input id="q" name="q" type="search" placeholder="搜索关键词">
        <button id="go" type="submit">搜索</button>
      </form>
      <input id="pwd" type="password" name="password">
      <input id="token-box" type="text" placeholder="备注">
      <button id="del-btn" type="button">删除订单</button>
      <button id="custom-btn" type="button" data-action="export-report">导出月报</button>
      <nav class="pagination"><a href="#p2">下一页</a></nav>
    </main>`);
    await page.evaluate(exposePickerRoot);
    await page.evaluate(source);
    await page.evaluate(() => {
      window.__cdpControlPicker.enable();
      window.__cdpControlPicker.setJevRules({
        customRules: [{kind: 'monthly_export', label: '月报导出', match: {selector: '[data-action="export-report"]'}, purpose: '导出当月报表'}],
      });
    });

    // 1. Verify fast rule classifier directly (<1ms)
    const classified = await page.evaluate(() => ({
      search: window.__cdpControlPicker.jevClassify(document.querySelector('#q')).kind,
      submit: window.__cdpControlPicker.jevClassify(document.querySelector('#go')).kind,
      password: window.__cdpControlPicker.jevClassify(document.querySelector('#pwd')),
      danger: window.__cdpControlPicker.jevClassify(document.querySelector('#del-btn')),
      custom: window.__cdpControlPicker.jevClassify(document.querySelector('#custom-btn')),
      page: window.__cdpControlPicker.jevClassify(document.querySelector('nav a')).kind,
    }));
    assert.equal(classified.search, 'search_input');
    assert.equal(classified.submit, 'submit_action');
    assert.equal(classified.password.kind, 'password_input');
    assert.equal(classified.password.risk, 'sensitive');
    assert.equal(classified.danger.kind, 'dangerous_write');
    assert.equal(classified.danger.risk, 'write_guard');
    assert.equal(classified.custom.kind, 'monthly_export');
    assert.equal(classified.page, 'pagination');

    // 2. Toggle JEV interactive capture ON via the banner button
    const toggleBox = await page.evaluate(() =>
      window.testPickerRoot.querySelector('[data-ui="jev-toggle"]').getBoundingClientRect().toJSON());
    await page.mouse.click(toggleBox.x + toggleBox.width / 2, toggleBox.y + toggleBox.height / 2);
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().jevCapture), true);

    // 3. Type into search box + press Enter -> auto-captured as search_input with input+enter
    await page.locator('#q').click();
    await page.locator('#q').fill('DeepSeek');
    await page.locator('#q').press('Enter');
    await page.waitForFunction(() => true);
    assert.ok(saved.some(c => c.control.id === 'q' && c.control.jev.kind === 'search_input' && c.control.jev.trigger === 'input+enter' && c.control.jev.sample === 'DeepSeek'));

    // 4. Password input is blocked by default when blockSensitive=true
    const beforePwd = saved.length;
    await page.locator('#pwd').click();
    await page.locator('#pwd').fill('MySecretPass123!');
    await page.locator('#pwd').press('Enter');
    assert.equal(saved.filter(c => c.control.id === 'pwd').length, 0);
    assert.equal(saved.length, beforePwd);

    // 4b. When user disables blockSensitive in Security Settings, JEV captures & classifies password_input locally
    await page.evaluate(() => window.__cdpControlPicker.setSecurityPolicy({blockSensitive: false}));
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().blockSensitive), false);
    await page.locator('#pwd').fill('LocalPersonalPass!');
    await page.locator('#pwd').press('Enter');
    const pwdCard = saved.find(c => c.control.id === 'pwd' && c.control.jev.kind === 'password_input' && c.control.jev.trigger === 'input+enter');
    assert.ok(pwdCard);
    assert.equal(pwdCard.control.jev.sample, 'LocalPersonalPass!');
    // Re-enable strict blocking for remaining assertions
    await page.evaluate(() => window.__cdpControlPicker.setSecurityPolicy({blockSensitive: true}));

    // 5. Sensitive JWT value in plain text box must be redacted
    await page.locator('#token-box').fill('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sig');
    await page.locator('#token-box').press('Enter');
    const tokenCard = saved.find(c => c.control.id === 'token-box' && c.control.jev.trigger === 'input+enter');
    assert.ok(tokenCard);
    assert.equal(tokenCard.control.jev.sample, '<已脱敏输入>');
    assert.ok(!JSON.stringify(saved).includes('eyJhbGciOiJIUzI1NiJ9'));

    // 6. Right-click STILL opens modal with JEV suggestion pill
    await page.locator('#custom-btn').click({button: 'right', modifiers: ['Alt']});
    await page.waitForFunction(() => window.__cdpControlPicker.state().formOpen);
    const pillText = await page.evaluate(() => window.testPickerRoot.querySelector('[data-ui="jev-apply"]').textContent);
    assert.ok(pillText.includes('月报导出'));
    const pillBox = await page.evaluate(() =>
      window.testPickerRoot.querySelector('[data-ui="jev-apply"]').getBoundingClientRect().toJSON());
    await page.mouse.click(pillBox.x + pillBox.width / 2, pillBox.y + pillBox.height / 2);
    assert.equal(await page.evaluate(() => window.testPickerRoot.querySelector('#picker-description').value), '导出当月报表');
  } finally {
    await browser.close();
  }
});

test('desktop left-click mode keeps real page behavior and separates rule, locator and outcome', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage();
    const saved = [];
    await page.exposeFunction('__cdpControlPickerSave', raw => saved.push(JSON.parse(raw)));
    await page.setContent(`<base href="https://picker.example.test/"><form action="#confirm" onsubmit="event.preventDefault()">
      <button id="confirm">确认</button></form>
      <form role="search" onsubmit="event.preventDefault()">
      <input id="query" type="search"><button id="search">搜索</button></form>
      <form method="post" role="search" onsubmit="event.preventDefault()"><button id="post">查询</button></form>
      <form method="post" action="/pay" onsubmit="event.preventDefault()"><button id="pay">查询</button></form>
      <section role="dialog" aria-label="删除申请"><button id="dialog-confirm">确定</button></section>
      <button id="delete"><span>删除记录</span></button>
      <div><button class="details">详情</button></div><div><button class="details">详情</button></div>
      <script>
        window.pageClicks = 0;
        document.addEventListener('click', () => window.pageClicks++);
        document.querySelector('#delete').addEventListener('click', event => event.currentTarget.remove());
      </script>`);
    await page.evaluate(() => {
      window.__CDP_PICKER_AUTO_ENABLE__ = true;
      window.__CDP_PICKER_AUTO_JEV__ = true;
      window.__CDP_PICKER_JEV_CLICKS_ONLY__ = true;
      window.__CDP_PICKER_HIDE_BANNER__ = true;
      window.__CDP_PICKER_JEV_RULES__ = {
        customRules: [{kind: 'fixture-read', risk: 'readonly', match: {selector: '#delete'}}],
      };
    });
    await page.evaluate(source);
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().bannerVisible), false);
    await page.evaluate(() => document.querySelector('#search').click());
    await page.locator('#query').fill('sample text');
    await page.locator('#query').press('Enter');
    await page.locator('#confirm').click();
    await page.locator('#search').click();
    await page.locator('#post').click();
    await page.locator('#pay').click();
    await page.locator('#dialog-confirm').click();
    await page.locator('#delete span').click();
    await page.locator('.details').last().click();
    assert.deepEqual(saved.map(card => card.control.id), ['confirm', 'search', 'post', 'pay', 'dialog-confirm', 'delete', '']);
    assert.deepEqual(saved.map(card => card.control.jev.risk), [
      'write_guard', 'readonly', 'unknown', 'write_guard', 'write_guard', 'write_guard', 'unknown',
    ]);
    assert.deepEqual(saved.map(card => card.control.jev.matchedRule), [
      'builtin:unconfirmed_submit', 'builtin:submit_action', 'builtin:search_post_conflict', 'builtin:dangerous_write',
      'builtin:dangerous_write', 'builtin:dangerous_write', 'builtin:button_action',
    ]);
    assert.deepEqual(saved[2].control.jev.evidence, ['search-intent', 'form-post']);
    assert.deepEqual(saved[3].control.jev.evidence, ['action-path']);
    assert.deepEqual(saved[4].control.jev.evidence, ['confirmation-heading']);
    assert.equal(saved[5].control.closestActionableAncestor.tagName, 'button');
    assert.equal(saved[5].control.clickedTagName, 'span');
    assert.equal(saved[6].control.jev.locatorStatus, 'needs-review');
    assert.equal(saved[6].control.jev.reviewRequired, true);
    assert.ok(saved.every(card => card.validation.runtimeValidation === 'unvalidated'));
    assert.ok(saved.every(card => card.control.jev.sample === undefined));
    assert.equal(await page.evaluate(() => window.pageClicks), 9);
    assert.equal(await page.locator('#delete').count(), 0);
  } finally {
    await browser.close();
  }
});

test('matches search suggestions and shared document controls from DOM semantics', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage();
    const saved = [];
    await page.exposeFunction('__cdpControlPickerSave', raw => saved.push(JSON.parse(raw)));
    await page.setContent(`
      <input type="search" aria-controls="results">
      <ul id="results" role="listbox"><li role="option"><a href="#saturn"><span>Saturn</span></a></li></ul>
      <div role="menubar"><div id="view" role="menuitem" tabindex="0"><span>查看</span></div></div>
      <div role="menu"><div id="delete" role="menuitem" tabindex="0">删除文档</div></div>
      <div role="menu"><div id="unavailable" role="menuitem" aria-disabled="true">暂不可用</div></div>
      <div role="toolbar"><input aria-label="缩放比例"></div>
      <div role="tablist"><div id="summary" role="tab">汇总表</div></div>
      <div role="grid"><div role="row"><div id="b2" role="gridcell">B2</div></div></div>
      <canvas id="drawn-sheet" width="80" height="70"></canvas>
      <iframe id="embedded-sheet" srcdoc="<button>Sheet tab</button>"></iframe>`);
    await page.evaluate(() => {
      window.__CDP_PICKER_AUTO_ENABLE__ = true;
      window.__CDP_PICKER_AUTO_JEV__ = true;
      window.__CDP_PICKER_HIDE_BANNER__ = true;
    });
    await page.evaluate(source);
    for (const selector of ['li span', '#view span', '#delete', '[aria-label="缩放比例"]', '#summary', '#b2', '#drawn-sheet']) {
      await page.locator(selector).click();
    }
    const disabled = await page.locator('#unavailable').boundingBox();
    await page.mouse.click(disabled.x + disabled.width / 2, disabled.y + disabled.height / 2);
    await page.frameLocator('#embedded-sheet').getByRole('button').click();
    assert.deepEqual(saved.map(card => card.control.jev.kind), [
      'search_suggestion', 'menu_open', 'dangerous_write', 'view_zoom', 'tab_select', 'grid_cell',
    ]);
    assert.equal(saved[1].control.id, 'view');
    assert.equal(saved[5].control.jev.reviewRequired, true);
    assert.ok(saved.every(card => card.validation.runtimeValidation === 'unvalidated'));
  } finally {
    await browser.close();
  }
});

test('session records when a search parameter was entered without keeping the value', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage();
    const saved = [];
    await page.exposeFunction('__cdpControlPickerSave', raw => saved.push(JSON.parse(raw)));
    await page.setContent('<input id="q" type="search"><input id="password" type="password">');
    await page.evaluate(() => {
      window.__CDP_PICKER_AUTO_ENABLE__ = true;
      window.__CDP_PICKER_AUTO_JEV__ = true;
      window.__CDP_PICKER_JEV_CLICKS_ONLY__ = true;
      window.__CDP_PICKER_RECORD_INPUT_INTENT__ = true;
    });
    await page.evaluate(source);
    await page.locator('#q').pressSequentially('fictional search sample');
    await page.locator('#password').fill('unrecorded fixture secret');
    assert.deepEqual(saved.map(card => card.control.jev.trigger), ['parameter-input']);
    assert.equal(saved[0].control.jev.kind,'search_input');
    assert.match(saved[0].createdAt,/T.*Z$/);
    assert.doesNotMatch(JSON.stringify(saved),/fictional search sample|unrecorded fixture secret/);
  } finally {
    await browser.close();
  }
});

test('browser-wide recording preserves individual trusted clicks and ignores scripted clicks', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage();
    const saved = [];
    await page.exposeFunction('__cdpControlPickerSave', raw => saved.push(JSON.parse(raw)));
    await page.setContent('<button id="repeat">Repeat</button><div id="plain">Plain DOM</div><input type="password" id="secret">');
    await page.evaluate(() => {
      window.__CDP_PICKER_BROWSER_EVENTS__ = true;
      window.__CDP_PICKER_AUTO_ENABLE__ = true;
      window.__CDP_PICKER_AUTO_JEV__ = true;
      window.__CDP_PICKER_HIDE_BANNER__ = true;
    });
    await page.evaluate(source);
    await page.evaluate(() => document.getElementById('repeat').click());
    await page.locator('#repeat').dblclick();
    await page.locator('#plain').click();
    await page.locator('#secret').click();
    assert.deepEqual(saved.map(card => card.control.id), ['repeat','repeat','plain']);
    assert.equal(new Set(saved.map(card => card.captureId)).size, 3);
    assert.ok(saved.every(card => card.control.jev.trigger === 'left-click'));
  } finally {
    await browser.close();
  }
});
