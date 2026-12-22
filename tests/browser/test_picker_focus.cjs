// Real Chromium regression. Run with Playwright installed:
// node --test tests/test_picker_focus.cjs
// PICKER_TEST_BROWSER optionally selects the packaged Chromium executable.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const {chromium} = require('playwright');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'control_forge', 'browser', 'page_picker.js'), 'utf8');
const exposePickerRoot = `
  const attach = Element.prototype.attachShadow;
  Element.prototype.attachShadow = function (options) {
    const root = attach.call(this, options);
    if (this.id === '__cdp_control_picker_root__') window.testPickerRoot = root;
    return root;
  };
`;

async function clickPickerButton(page, action) {
  const box = await page.evaluate(action =>
    window.testPickerRoot.querySelector('[data-ui="' + action + '"]').getBoundingClientRect().toJSON(), action);
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
}

test('picker initializes, stays styled, and saves under enforced Trusted Types and strict style CSP', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage({viewport: {width: 850, height: 700}});
    const saved = [];
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.exposeFunction('__cdpControlPickerSave', data => saved.push(JSON.parse(data)));
    await page.route('https://picker.example.test/trusted-types', route => route.fulfill({
      contentType: 'text/html',
      headers: {'Content-Security-Policy': "default-src 'none'; script-src 'none'; style-src 'none'; require-trusted-types-for 'script'; trusted-types 'none'"},
      body: '<!doctype html><title>Trusted Types fixture</title><main><h1>Read-only fixture</h1>' +
        '<p>Page content</p>'.repeat(5) + '<button id="target">Translate fixture</button></main>'
    }));
    await page.goto('https://picker.example.test/trusted-types');
    const rejectsHTML = () => page.evaluate(() => {
      const root = document.createElement('div').attachShadow({mode: 'closed'});
      try { root.innerHTML = '<button>Unsafe fixture</button>'; return false; }
      catch (error) { return error instanceof TypeError && /TrustedHTML/.test(error.message); }
    });
    // Confirm that the real browser enforces the policy before injecting anything.
    assert.equal(await rejectsHTML(), true);
    await page.evaluate(exposePickerRoot);
    await page.evaluate(() => {
      window.siteClicks = 0;
      document.querySelector('#target').addEventListener('click', () => window.siteClicks++);
    });
    await page.evaluate(source);
    await page.evaluate(() => window.__cdpControlPicker.enable());
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().enabled), true);
    assert.deepEqual(await page.evaluate(() => {
      const banner = window.testPickerRoot.querySelector('.banner');
      return {background: getComputedStyle(banner).backgroundColor, visible: banner.getBoundingClientRect().height > 0};
    }), {background: 'rgb(20, 33, 57)', visible: true});
    await page.locator('#target').click();
    assert.equal(await page.evaluate(() => window.siteClicks), 1);
    await page.locator('#target').hover();
    assert.equal(await page.evaluate(() => window.testPickerRoot.querySelector('.outline').hidden), false);
    await page.locator('#target').click({button: 'right', modifiers: ['Alt']});
    await page.waitForFunction(() => window.__cdpControlPicker.state().formOpen);
    assert.equal(await page.evaluate(() => window.testPickerRoot.activeElement.id), 'picker-description');
    const purpose = 'Translate the fixture; <button> stays plain text';
    await page.keyboard.type(purpose);
    const saveBox = await page.evaluate(() =>
      window.testPickerRoot.querySelector('button[type="submit"]').getBoundingClientRect().toJSON());
    await page.mouse.click(saveBox.x + saveBox.width / 2, saveBox.y + saveBox.height / 2);
    await page.waitForFunction(() => !window.__cdpControlPicker.state().formOpen);
    assert.equal(saved.length, 1);
    assert.equal(saved[0].control.id, 'target');
    assert.equal(saved[0].annotation.description, purpose);
    assert.equal(await page.locator('#target').evaluate(element => document.activeElement === element), true);
    assert.equal(await page.evaluate(() => window.siteClicks), 1);
    // No default policy or other policy relaxation was introduced by the picker.
    assert.equal(await rejectsHTML(), true);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});

for (const nativeDialog of [false, true]) {
  test(nativeDialog ? 'picker over a native site dialog' : 'picker over a scripted site focus trap', async () => {
    const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
    try {
      const page = await browser.newPage({viewport: {width: 800, height: 640}});
      const saved = [];
      await page.exposeFunction('__cdpControlPickerSave', data => saved.push(JSON.parse(data)));
      const tag = nativeDialog ? 'dialog' : 'div';
      await page.setContent(`<${tag} id="site-dialog" style="margin:80px auto">
        <label for="site-search">Search or jump to</label>
        <input id="site-search" type="search" value="existing site query">
      </${tag}>`);
      await page.evaluate(native => {
        const site = document.querySelector('#site-dialog');
        const search = document.querySelector('#site-search');
        if (native) site.showModal();
        search.focus();
        document.addEventListener('focusin', event => {
          if (!site.contains(event.target)) search.focus();
        }, true);
        window.siteKeys = 0;
        document.addEventListener('keydown', event => {
          if (event.key !== 'Alt') window.siteKeys++;
        });
        const attach = Element.prototype.attachShadow;
        Element.prototype.attachShadow = function (options) {
          const root = attach.call(this, options);
          if (this.id === '__cdp_control_picker_root__') window.testPickerRoot = root;
          return root;
        };
      }, nativeDialog);
      await page.evaluate(source);
      await page.evaluate(() => window.__cdpControlPicker.enable());
      const search = page.locator('#site-search');
      await search.hover();
      assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().hoverTarget.id), 'site-search');
      assert.equal(await page.evaluate(() => window.testPickerRoot.querySelector('.outline').hidden), false);
      assert.equal(await page.evaluate(() => window.testPickerRoot.querySelector('.visuals').matches(':popover-open')), true);
      assert.equal(await page.evaluate(() => getComputedStyle(window.testPickerRoot.querySelector('.visuals')).pointerEvents), 'none');
      await search.click({button: 'right', modifiers: ['Alt']});
      await page.waitForFunction(() => window.__cdpControlPicker.state().formOpen);
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(resolve)));
      const activePickerField = () => page.evaluate(() => window.testPickerRoot.activeElement?.id ?? null);
      assert.equal(await activePickerField(), 'picker-description');
      await page.keyboard.type('Purpose belongs to the picker');
      assert.equal(await search.inputValue(), 'existing site query');
      assert.equal(await page.evaluate(() => window.testPickerRoot.querySelector('#picker-description').value),
        'Purpose belongs to the picker');
      assert.equal(await page.evaluate(() => window.siteKeys), 0);

      await page.keyboard.press('Tab');
      assert.equal(await activePickerField(), 'picker-result');
      await page.keyboard.press('Shift+Tab');
      assert.equal(await activePickerField(), 'picker-description');
      await page.evaluate(() => {
        const field = window.testPickerRoot.querySelector('#picker-description');
        field.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, composed: true, isComposing: true}));
      });
      assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().formOpen), true);

      const save = await page.evaluate(() =>
        window.testPickerRoot.querySelector('button[type="submit"]').getBoundingClientRect().toJSON());
      await page.mouse.click(save.x + save.width / 2, save.y + save.height / 2);
      await page.waitForFunction(() => !window.__cdpControlPicker.state().formOpen);
      assert.equal(saved.length, 1);
      assert.equal(saved[0].annotation.description, 'Purpose belongs to the picker');
      assert.ok(saved[0].control.selectors.some(selector =>
        selector.value.endsWith('#site-search') && selector.matchCount === 1));
      assert.equal(await search.evaluate(element => document.activeElement === element), true);
      assert.equal(await search.inputValue(), 'existing site query');

      await search.click({button: 'right', modifiers: ['Alt']});
      await page.waitForFunction(() => window.__cdpControlPicker.state().formOpen);
      await page.keyboard.press('Escape');
      assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().formOpen), false);
      assert.equal(await search.evaluate(element => document.activeElement === element), true);
      if (nativeDialog) assert.equal(await page.locator('#site-dialog').evaluate(dialog => dialog.open), true);
    } finally {
      await browser.close();
    }
  });
}

test('hovered DOM layer is the exact right-button capture, even when the site swallows contextmenu', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage({viewport: {width: 900, height: 700}});
    const saved = [];
    await page.exposeFunction('__cdpControlPickerSave', data => saved.push(JSON.parse(data)));
    await page.setContent(`<div id="outer" style="margin:150px 80px;padding:50px;background:#edf1f7">
      <button id="action" style="padding:24px"><span id="inner">View record</span></button>
    </div><div style="height:1200px"></div>`);
    await page.evaluate(() => {
      const attach = Element.prototype.attachShadow;
      Element.prototype.attachShadow = function (options) {
        const root = attach.call(this, options);
        if (this.id === '__cdp_control_picker_root__') window.testPickerRoot = root;
        return root;
      };
      window.siteActions = 0;
      document.querySelector('#action').addEventListener('click', () => window.siteActions++);
      // This page listener predates the picker, as on many real custom menus.
      window.addEventListener('contextmenu', event => {
        event.preventDefault();
        event.stopImmediatePropagation();
      }, true);
    });
    await page.evaluate(source);
    await page.evaluate(() => window.__cdpControlPicker.enable());
    await page.locator('#inner').hover();
    const hover = () => page.evaluate(() => window.__cdpControlPicker.state().hoverTarget);
    assert.equal((await hover()).id, 'action');
    assert.equal((await hover()).layer, 2);
    assert.match(await page.evaluate(() => window.testPickerRoot.querySelector('.target-label strong').textContent), /button#action/);
    if (process.env.PICKER_TEST_INNER_SCREENSHOT) await page.screenshot({path: process.env.PICKER_TEST_INNER_SCREENSHOT});

    await page.keyboard.press('Alt+ArrowUp');
    assert.equal((await hover()).id, 'outer');
    const rendered = await page.evaluate(() => ({
      actual: document.querySelector('#outer').getBoundingClientRect().toJSON(),
      overlay: window.testPickerRoot.querySelector('.outline').getBoundingClientRect().toJSON()
    }));
    assert.deepEqual(rendered.overlay, rendered.actual);
    if (process.env.PICKER_TEST_SCREENSHOT) await page.screenshot({path: process.env.PICKER_TEST_SCREENSHOT});

    // No pointer capture: an ordinary left click still reaches the real button.
    await page.mouse.click(rendered.actual.x + 76, rendered.actual.y + 76);
    assert.equal(await page.evaluate(() => window.siteActions), 1);
    // Return to the leaf, then explicitly select its outer div again.
    await page.locator('#inner').hover();
    await page.keyboard.press('Alt+ArrowUp');
    await page.keyboard.down('Alt');
    await page.mouse.click(...await page.locator('#inner').evaluate(element => {
      const box = element.getBoundingClientRect(); return [box.x + box.width / 2, box.y + box.height / 2];
    }), {button: 'right'});
    await page.keyboard.up('Alt');
    await page.waitForFunction(() => window.__cdpControlPicker.state().formOpen);
    assert.match(await page.evaluate(() => window.testPickerRoot.querySelector('.preview').textContent), /^div ·/);
    await page.evaluate(() => {
      window.testPickerRoot.querySelector('#picker-description').value = 'The outer record region';
      window.testPickerRoot.querySelector('form').requestSubmit();
    });
    await page.waitForFunction(() => !window.__cdpControlPicker.state().formOpen);
    assert.equal(saved.length, 1);
    assert.equal(saved[0].control.id, 'outer');
    assert.equal(saved[0].control.tagName, 'div');
    assert.equal(await page.evaluate(() => window.siteActions), 1);

    await page.locator('#inner').hover();
    await page.keyboard.down('Alt');
    await page.mouse.wheel(0, 100);
    await page.keyboard.up('Alt');
    await page.waitForFunction(() => window.__cdpControlPicker.state().hoverTarget?.id === 'inner');
    assert.equal(await page.evaluate(() => scrollY), 0);
    assert.match(await page.evaluate(() => window.testPickerRoot.querySelector('.target-label strong').textContent), /span#inner/);
    await page.keyboard.down('Alt');
    await page.mouse.click(...await page.locator('#inner').evaluate(element => {
      const box = element.getBoundingClientRect(); return [box.x + box.width / 2, box.y + box.height / 2];
    }), {button: 'right'});
    await page.keyboard.up('Alt');
    await page.waitForFunction(() => window.__cdpControlPicker.state().formOpen);
    assert.match(await page.evaluate(() => window.testPickerRoot.querySelector('.preview').textContent), /^span ·/);
    await page.keyboard.press('Escape');

    // Dismissing the banner keeps hover selection and right-button collection on.
    await page.evaluate(() => window.testPickerRoot.querySelector('[data-ui="dismiss"]').click());
    await page.mouse.move(0, 0);
    await page.locator('#inner').hover();
    assert.equal((await hover()).id, 'action');
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().bannerVisible), false);
    await page.keyboard.down('Alt');
    await page.mouse.click(...await page.locator('#inner').evaluate(element => {
      const box = element.getBoundingClientRect(); return [box.x + box.width / 2, box.y + box.height / 2];
    }), {button: 'right'});
    await page.keyboard.up('Alt');
    await page.waitForFunction(() => window.__cdpControlPicker.state().formOpen);
    await page.evaluate(() => window.__cdpControlPicker.disable());
    assert.equal(await page.locator('#__cdp_control_picker_root__').count(), 0);
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().hoverTarget), null);
  } finally {
    await browser.close();
  }
});

test('capture names distinguish a search input and submit, and named links stay within their scope', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage({viewport: {width: 850, height: 610}});
    const saved = [];
    await page.exposeFunction('__cdpControlPickerSave', data => saved.push(JSON.parse(data)));
    await page.setContent(`<main style="margin:100px">
      <form><input id="query" aria-label="搜索"><button id="submit" aria-label="搜索">Go</button></form>
      <div id="year"><a href="/search?year=2026" title="Filter this year">2026以来</a><a href="/search?year=2025">2025以来</a></div>
      <div id="pages"><a href="/search?page=2">2</a><a href="/search?page=3">3</a></div>
      <div id="other"><a href="/other">2</a><a href="/other-year">2026以来</a></div>
    </main>`);
    await page.evaluate(exposePickerRoot);
    await page.evaluate(source);
    await page.evaluate(() => window.__cdpControlPicker.enable());
    async function save(expectedName) {
      await page.waitForFunction(() => window.__cdpControlPicker.state().formOpen);
      const name = await page.evaluate(() => window.testPickerRoot.querySelector('#picker-name').value);
      assert.equal(name, expectedName);
      await page.evaluate(() => {
        window.testPickerRoot.querySelector('#picker-description').value = 'Read-only fixture';
        window.testPickerRoot.querySelector('form').requestSubmit();
      });
    }
    await page.locator('#query').click({button:'right', modifiers:['Alt']});
    await save('搜索（输入框）');
    await page.locator('#submit').click({button:'right', modifiers:['Alt']});
    await save('搜索（按钮）');
    await page.locator('#year a').first().click({button:'right', modifiers:['Alt']});
    await save('2026以来');
    await page.evaluate(() => {
      const correct = document.querySelector('#pages a');
      const outside = document.querySelector('#other a');
      correct.dispatchEvent(new PointerEvent('pointerdown', {button:2, altKey:true, bubbles:true, composed:true}));
      outside.dispatchEvent(new MouseEvent('contextmenu', {button:2, bubbles:true, composed:true}));
      correct.dispatchEvent(new MouseEvent('mouseup', {button:2, bubbles:true, composed:true}));
    });
    await save('2');
    assert.equal(saved.length, 4);
    for (const [index, name, scope] of [[2, '2026以来', 'div[id="year"] a[href]'], [3, '2', 'div[id="pages"] a[href]']]) {
      assert.ok(saved[index].control.selectors.some(item => item.strategy === 'role' &&
        item.role === 'link' && item.name === name && item.scope === scope && item.matchCount === 1));
    }
    assert.equal(saved[3].control.selectors.some(item => item.scope?.includes('other')), false);
  } finally {
    await browser.close();
  }
});

test('banner Hide continues capture; close stops locally and signals desktop removal before reload', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage({viewport: {width: 800, height: 640}});
    const client = await page.context().newCDPSession(page);
    await client.send('Page.enable');
    const signals = [];
    let scriptId;
    let acknowledge;
    const acknowledged = new Promise(resolve => { acknowledge = resolve; });
    await page.exposeFunction('__cdpControlPickerStopped', async data => {
      signals.push(JSON.parse(data));
      // Stand in for the desktop: remove only this fixture's auto-enable script.
      await client.send('Page.removeScriptToEvaluateOnNewDocument', {identifier: scriptId});
      acknowledge();
    });
    await page.route('https://picker.example.test/fixture', route => route.fulfill({
      contentType: 'text/html', body: `<button id="target" style="margin:150px 80px;padding:20px">Read fixture</button>
        <script>window.siteMenus=0;document.addEventListener('contextmenu',event=>{window.siteMenus++;event.preventDefault()});</script>`
    }));
    const installed = await client.send('Page.addScriptToEvaluateOnNewDocument', {
      source: exposePickerRoot + '\nwindow.__CDP_PICKER_AUTO_ENABLE__=true;window.__CDP_PICKER_STOP_TICKET__="fixture-stop-ticket";\n' + source
    });
    scriptId = installed.identifier;
    await page.goto('https://picker.example.test/fixture');
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().enabled), true);
    assert.equal(await page.evaluate(() => window.testPickerRoot.querySelector('[data-ui="dismiss"]').textContent), '隐藏');
    assert.equal(await page.evaluate(() => window.testPickerRoot.querySelector('[data-ui="stop"]').getAttribute('aria-label')), '停止采集');
    await clickPickerButton(page, 'dismiss');
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().bannerVisible), false);
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().enabled), true);
    assert.equal(await page.evaluate(() => window.__CDP_PICKER_AUTO_ENABLE__), true);
    await page.locator('#target').click({button: 'right'});
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().formOpen), false);
    assert.equal(await page.evaluate(() => window.siteMenus), 1);
    await page.locator('#target').click({button: 'right', modifiers: ['Alt']});
    await page.waitForFunction(() => window.__cdpControlPicker.state().formOpen);
    assert.equal(await page.evaluate(() => window.siteMenus), 1);
    await page.keyboard.press('Escape');

    // Programmatic cleanup/re-enable produces no user-stop signal.
    await page.evaluate(() => { window.__cdpControlPicker.disable(); window.__cdpControlPicker.enable(); });
    assert.deepEqual(signals, []);
    await clickPickerButton(page, 'stop');
    await acknowledged;
    assert.deepEqual(signals, [{schemaVersion: 1, reason: 'user-stop', source: 'banner', ticket: 'fixture-stop-ticket'}]);
    assert.equal(await page.evaluate(() => window.__CDP_PICKER_AUTO_ENABLE__), false);
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().enabled), false);
    assert.equal(await page.locator('#__cdp_control_picker_root__').count(), 0);
    await page.locator('#target').click({button: 'right'});
    assert.equal(await page.evaluate(() => window.siteMenus), 2);
    assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().formOpen), false);
    await page.reload();
    assert.equal(await page.evaluate(() => typeof window.__cdpControlPicker), 'undefined');
    assert.equal(await page.locator('#__cdp_control_picker_root__').count(), 0);
    assert.equal(signals.length, 1);
  } finally {
    await browser.close();
  }
});

test('banner close still stops when the bridge is absent or fails, and omits an absent ticket', async () => {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  try {
    const page = await browser.newPage({viewport: {width: 800, height: 640}});
    await page.setContent('<button id="target" style="margin:150px 80px">Fixture</button>');
    await page.evaluate(exposePickerRoot);
    await page.evaluate(source);
    for (const bridge of ['absent', 'throws', 'rejects', 'records']) {
      await page.evaluate(bridge => {
        window.__CDP_PICKER_AUTO_ENABLE__ = true;
        delete window.__CDP_PICKER_STOP_TICKET__;
        delete window.__cdpControlPickerStopped;
        if (bridge === 'throws') window.__cdpControlPickerStopped = () => { throw Error('fixture bridge unavailable'); };
        if (bridge === 'rejects') window.__cdpControlPickerStopped = () => Promise.reject(Error('fixture bridge unavailable'));
        if (bridge === 'records') window.__cdpControlPickerStopped = payload => { window.lastStopSignal = JSON.parse(payload); };
        window.__cdpControlPicker.enable();
      }, bridge);
      await clickPickerButton(page, 'stop');
      assert.equal(await page.evaluate(() => window.__CDP_PICKER_AUTO_ENABLE__), false);
      assert.equal(await page.evaluate(() => window.__cdpControlPicker.state().enabled), false);
      assert.equal(await page.locator('#__cdp_control_picker_root__').count(), 0);
    }
    assert.deepEqual(await page.evaluate(() => window.lastStopSignal), {schemaVersion: 1, reason: 'user-stop', source: 'banner'});
  } finally {
    await browser.close();
  }
});
