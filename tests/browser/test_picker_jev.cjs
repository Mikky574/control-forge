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
    await page.locator('#custom-btn').click({button: 'right'});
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
