// Isolated Chromium DOM checks; never attach to an existing browser or visit a site.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const {chromium} = require('playwright');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'control_forge', 'browser', 'cdp_task.js'), 'utf8');
const card = (captureId, control) => ({captureId, capture: {control, annotation: {
  name: 'Human purpose, not a locator name', allowedActions: ['click', 'fill']
}}});

async function fixture(html) {
  const browser = await chromium.launch({executablePath: process.env.PICKER_TEST_BROWSER || undefined});
  const page = await browser.newPage();
  await page.setContent(html);
  await page.evaluate('window.runCdpTask=(' + source + ');');
  await page.evaluate(() => {
    window.fixtureClicks = [];
    document.addEventListener('click', event => {
      event.preventDefault(); // Fictional links stay in this document.
      window.fixtureClicks.push(event.target.id);
    });
  });
  const run = (captures, operation = 'inspect', extra = {}) => page.evaluate(task => runCdpTask(task), {
    captures, operation, expectedLiveUrl: 'about:blank', ...extra
  });
  return {browser, page, run};
}

test('v2 preflight resolves a changed id by exact visible role and label, then refuses a duplicate', async () => {
  const {browser, page, run} = await fixture(`
    <button id="old">Another command</button>
    <button id="new">Search</button>
    <button id="disabled" disabled>Filter</button>`);
  try {
    const cards = [card('search', {tagName: 'button', domNameHint: 'Search', selectors: [{strategy: 'id', value: 'old'}]}),
      card('filter', {tagName: 'button', domNameHint: 'Filter', selectors: [{strategy: 'id', value: 'disabled'}]})];
    const version = {workflowVersion: 'frontend-then-backend-v2', truncated: false};
    const first = await run(cards, 'preflight', version);
    assert.equal(first.evidence.preflight.outcome, 'check-controls');
    assert.deepEqual(first.evidence.preflight.counts, {ready: 1, unavailable: 1});
    assert.deepEqual(first.controls[0].locator, {strategy: 'role', role: 'button', name: 'Search'});
    assert.equal('candidateEvidence' in first.controls[0], false);
    await run(cards, 'act', {...version, captureId: 'search', action: 'click'});
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), ['new']);
    await page.evaluate(() => document.body.append(document.querySelector('#new').cloneNode(true)));
    const duplicate = await run(cards, 'act', {...version, captureId: 'search', action: 'click'});
    assert.equal(duplicate.error.code, 'control-not-located');
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), ['new']);
  } finally {
    await browser.close();
  }
});

test('an action records whether visible result text was already present', async () => {
  const {browser, run} = await fixture(`
    <button id="search" onclick="document.getElementById('result').hidden = false">Go</button>
    <p id="result" hidden>Verified result</p>`);
  try {
    const cards = [card('search', {tagName: 'button', selectors: [{strategy: 'id', value: 'search'}]})];
    const parameters = {captureId: 'search', action: 'click', expectedText: 'Verified result'};
    const first = await run(cards, 'act', parameters);
    assert.deepEqual(first.evidence._readbackBaseline, {matched: false, truncated: false});
    const second = await run(cards, 'act', parameters);
    assert.deepEqual(second.evidence._readbackBaseline, {matched: true, truncated: false});
  } finally {
    await browser.close();
  }
});

test('scoped role and old region ranges select exact filter/page labels and stop when the option disappears', async () => {
  const {browser, page, run} = await fixture(`
    <nav id="years"><a id="year-2025" href="/search?year=2025">2025以来</a>
      <a id="year-2026" href="/search?year=2026">2026以来</a></nav>
    <nav id="pages"><a id="page-1" href="/search?start=0">1</a>
      <a id="page-2" title="Tooltip is not the visible page label" href="/search?start=10">2</a><a id="next" href="/search?start=20">下一页</a></nav>
    <aside><a id="unrelated-year" href="/other">2026以来</a><a id="unrelated-page" href="/other">2</a></aside>`);
  try {
    const captures = [card('cap-year', {tagName: 'a', domNameHint: '2026以来', selectors: [
      {strategy: 'css', value: 'nav[id="years"] a'}, {strategy: 'css', value: 'a'}
    ]}), card('cap-page', {tagName: 'a', domNameHint: '2', selectors: [
      {strategy: 'role', role: 'link', name: '2', scope: 'nav[id="pages"] a[href]'}
    ]})];
    let receipt = await run(captures, 'inspect', {captureId: 'cap-year'});
    assert.equal(receipt.controls.length, 1);
    assert.equal(receipt.controls[0].status, 'located');
    assert.deepEqual(receipt.controls[0].locator, {
      strategy: 'role', role: 'link', name: '2026以来', scope: 'nav[id="years"] a'
    });
    receipt = await run(captures);
    assert.deepEqual(receipt.controls.map(item => item.status), ['located', 'located']);
    for (const captureId of ['cap-year', 'cap-page']) {
      receipt = await run(captures, 'act', {captureId, action: 'click'});
      assert.equal(receipt.status, 'completed');
      assert.equal(receipt.businessSuccessVerified, false);
    }
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), ['year-2026', 'page-2']);
    await page.evaluate(() => {
      document.querySelector('#year-2026').remove();
      document.querySelector('#page-2').remove();
    });
    for (const captureId of ['cap-year', 'cap-page']) {
      receipt = await run(captures, 'act', {captureId, action: 'click'});
      assert.equal(receipt.status, 'blocked');
      assert.equal(receipt.actionAttempted, false);
    }
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), ['year-2026', 'page-2']);
    receipt = await run(captures, 'inspect', {captureId: 'cap-missing'});
    assert.equal(receipt.error.code, 'capture-not-found');
    await page.evaluate(() => {
      const duplicate = document.createElement('a'); duplicate.href = '/duplicate'; duplicate.textContent = '1';
      document.querySelector('#pages').appendChild(duplicate);
    });
    receipt = await run([card('cap-duplicate', {tagName: 'a', selectors: [
      {strategy: 'role', role: 'link', name: '1', scope: '#pages a[href]'}
    ]})]);
    assert.equal(receipt.controls[0].status, 'ambiguous');
    assert.equal(receipt.controls[0].matchCount, 2);
  } finally {
    await browser.close();
  }
});

test('lost result business scope and reused link slots block while stable form controls retain variable values/text', async () => {
  const {browser, page, run} = await fixture(`
    <section data-record-id="A"><a id="result-slot" data-action="details" href="/a">Result A</a></section>
    <section data-record-id="B"><a id="remaining" data-action="details" href="/b">Result B</a></section>
    <input id="query" value="old fixture value"><button id="search">Search (11)</button>`);
  try {
    const captures = [card('cap-result', {tagName: 'a', domNameHint: 'Result A', selectors: [
      {strategy: 'css', value: '[data-record-id="A"] a'},
      {strategy: 'css', value: 'a[data-action="details"]'}, {strategy: 'css', value: 'a'}
    ]}), card('cap-slot', {tagName: 'a', domNameHint: 'Result A', selectors: [
      {strategy: 'css', value: '#result-slot'}
    ]}), card('cap-search', {tagName: 'button', domNameHint: 'Search (11)', selectors: [
      {strategy: 'css', value: '#search'}, {strategy: 'css', value: 'button'}
    ]}), card('cap-input', {tagName: 'input', selectors: [{strategy: 'css', value: '#query'}]})];
    await page.evaluate(() => {
      document.querySelector('#result-slot').textContent = 'Result C';
      document.querySelector('#search').textContent = 'Search (12)';
    });
    let receipt = await run(captures, 'act', {captureId: 'cap-slot', action: 'click'});
    assert.equal(receipt.status, 'blocked');
    assert.equal(receipt.controls[0].status, 'identity-mismatch');
    await page.evaluate(() => document.querySelector('[data-record-id="A"]').remove());
    receipt = await run(captures, 'act', {captureId: 'cap-result', action: 'click'});
    assert.equal(receipt.status, 'blocked');
    assert.equal(receipt.controls[0].status, 'identity-mismatch');
    receipt = await run(captures, 'act', {captureId: 'cap-search', action: 'click'});
    assert.equal(receipt.status, 'completed');
    receipt = await run(captures, 'act', {captureId: 'cap-input', action: 'fill', value: 'new fixture value'});
    assert.equal(receipt.status, 'completed');
    assert.equal(receipt.evidence.valueMatchesRequested, true);
    assert.equal(JSON.stringify(receipt).includes('new fixture value'), false);
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), ['search']);
  } finally {
    await browser.close();
  }
});

test('sample discovery stays inside a unique region, returns bounded read-only peers and leaves duplicate names unresolved', async () => {
  const {browser, page, run} = await fixture(`
    <section id="articles">
      <a id="sample" href="/sample?private=FIXTURE_VALUE">Sample title</a>
      <a href="/unique">Unique title</a><a href="/duplicate-a">Repeated title</a><a href="/duplicate-b">Repeated title</a>
      <a id="结果:2" href="/unicode">Unicode ID title</a>
      <a href="/hidden" style="display:none">Only visibly unique</a><a href="/visible">Only visibly unique</a>
      <a href="/disabled" aria-disabled="true">Unavailable title</a>
      <a id="access_token_control" href="/credential">Sensitive title</a>
      <a role="button" href="/wrong-role">Other role</a><div role="link">Other tag</div>
    </section><aside><a href="/outside">Unique title</a><a href="/outside2">Outside title</a></aside>`);
  try {
    const captures = [card('cap-sample', {tagName: 'a', domNameHint: 'Sample title',
      selectors: [{strategy: 'css', value: '#sample'}]})];
    const receipt = await run(captures, 'discover-controls', {captureId: 'cap-sample', regionSelector: '#articles'});
    assert.equal(receipt.status, 'completed');
    assert.equal(receipt.actionAttempted, false);
    assert.equal(receipt.sampleCaptureId, 'cap-sample');
    assert.equal(receipt.regionSelector, '#articles');
    assert.equal(receipt.truncated, false);
    assert.deepEqual(receipt.controls.map(item => item.name), [
      'Sample title', 'Unique title', 'Repeated title', 'Repeated title', 'Unicode ID title', 'Only visibly unique', 'Unavailable title'
    ]);
    const unique = receipt.controls.find(item => item.name === 'Unique title');
    assert.deepEqual(unique.locator, {strategy: 'role', role: 'link', name: 'Unique title', scope: ':is(#articles) a'});
    assert.equal(receipt.controls.find(item => item.name === 'Sample title').locator.selector, '[id="sample"]');
    assert.equal(receipt.controls.find(item => item.name === 'Unicode ID title').locator.selector, '[id="结果:2"]');
    assert.equal(receipt.controls.find(item => item.name === 'Unavailable title').enabled, false);
    assert.equal(receipt.controls.find(item => item.name === 'Only visibly unique').locator, null);
    assert.ok(receipt.controls.filter(item => item.name === 'Repeated title').every(item => item.locator === null));
    assert.equal(JSON.stringify(receipt).includes('FIXTURE_VALUE'), false);
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), []);
    // Every offered locator must actually resolve under the existing inspector.
    for (const candidate of receipt.controls.filter(item => item.locator)) {
      const checked = await run([card('cap-candidate', {tagName: candidate.tagName, domNameHint: candidate.name,
        selectors: [candidate.locator]})]);
      assert.equal(checked.controls[0].status, 'located');
    }
    const legacy = await run([], 'discover-controls');
    assert.equal(legacy.status, 'completed');
    assert.equal(Object.hasOwn(legacy, 'sampleCaptureId'), false);
    assert.ok(legacy.controls.some(item => item.name === 'Outside title'));
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), []);
  } finally {
    await browser.close();
  }
});

test('sample discovery rejects invalid regions, missing or hidden samples and wrong membership without touching the page', async () => {
  const {browser, page, run} = await fixture(`
    <section id="articles" class="region"><a id="sample" href="/sample">Sample title</a>
      <a id="hidden" style="display:none" href="/hidden">Hidden title</a></section>
    <aside class="region"><a id="outside" href="/outside">Outside title</a></aside>`);
  try {
    const captures = [card('cap-sample', {tagName: 'a', domNameHint: 'Sample title', selectors: [{strategy: 'css', value: '#sample'}]}),
      card('cap-hidden', {tagName: 'a', domNameHint: 'Hidden title', selectors: [{strategy: 'css', value: '#hidden'}]}),
      card('cap-outside', {tagName: 'a', domNameHint: 'Outside title', selectors: [{strategy: 'css', value: '#outside'}]}),
      card('cap-missing', {tagName: 'a', selectors: [{strategy: 'css', value: '#does-not-exist'}]})];
    const cases = [
      [{captureId: 'cap-sample'}, 'invalid-discovery-scope'],
      [{regionSelector: '#articles'}, 'invalid-discovery-scope'],
      [{captureId: 'cap-sample', regionSelector: '[['}, 'invalid-discovery-scope'],
      [{captureId: 'cap-sample', regionSelector: 'x'.repeat(513)}, 'invalid-discovery-scope'],
      [{captureId: 'cap-sample', regionSelector: '.region'}, 'discovery-region-not-unique'],
      [{captureId: 'cap-sample', regionSelector: '#no-region'}, 'discovery-region-not-unique'],
      [{captureId: 'cap-unknown', regionSelector: '#articles'}, 'capture-not-found'],
      [{captureId: 'cap-missing', regionSelector: '#articles'}, 'sample-not-located'],
      [{captureId: 'cap-hidden', regionSelector: '#articles'}, 'sample-unavailable'],
      [{captureId: 'cap-outside', regionSelector: '#articles'}, 'sample-outside-region']
    ];
    for (const [extra, code] of cases) {
      const receipt = await run(captures, 'discover-controls', extra);
      assert.equal(receipt.status, 'blocked', JSON.stringify(extra));
      assert.equal(receipt.error.code, code, JSON.stringify(extra));
      assert.equal(receipt.actionAttempted, false);
    }
    await page.evaluate(() => document.querySelector('#sample').textContent = 'Replaced title');
    const stale = await run(captures, 'discover-controls', {captureId: 'cap-sample', regionSelector: '#articles'});
    assert.equal(stale.error.code, 'sample-not-located');
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), []);
  } finally {
    await browser.close();
  }
});

test('sample discovery reports truncation after forty peers without returning snapshots or executing actions', async () => {
  const {browser, page, run} = await fixture('<section id="articles">' + Array.from({length: 45}, (_, index) =>
    `<a id="item-${index}" href="/item/${index}">Title ${index}</a>`).join('') + '</section>');
  try {
    const receipt = await run([card('cap-sample', {tagName: 'a', domNameHint: 'Title 0',
      selectors: [{strategy: 'css', value: '#item-0'}]})], 'discover-controls', {captureId: 'cap-sample', regionSelector: '#articles'});
    assert.equal(receipt.status, 'completed');
    assert.equal(receipt.truncated, true);
    assert.equal(receipt.controls.length, 40);
    assert.ok(receipt.controls.every(item => Object.keys(item).sort().join(',') === 'enabled,locator,name,role,tagName,visible'));
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), []);
  } finally {
    await browser.close();
  }
});

test('peerSelector learns the title structure before excluding same-tag citation and related links', async () => {
  const {browser, page, run} = await fixture('<div id="gs_res_ccl_mid">' + Array.from({length: 15}, (_, index) =>
    `<article><h3><a ${index === 0 ? 'id="sample"' : ''} href="/article/${index}">Article ${index}</a></h3>
      <div class="actions"><a href="/cite/${index}">引用</a><a href="/related/${index}">${index === 1 ? 'Article 1' : '相关文章'}</a></div></article>`
  ).join('') + '</div><aside id="outside"><h3><a href="/outside">Article 1</a></h3></aside>');
  try {
    const captures = [card('cap-sample', {tagName: 'a', domNameHint: 'Article 0', selectors: [{strategy: 'css', value: '#sample'}]})];
    const params = {captureId: 'cap-sample', regionSelector: '#gs_res_ccl_mid'};
    const broad = await run(captures, 'discover-controls', params);
    assert.equal(broad.sampleParentTag, 'h3');
    assert.equal(broad.truncated, true);
    assert.ok(broad.controls.some(item => item.name === '引用'));
    assert.ok(broad.controls.filter(item => item.name === 'Article 1').every(item => item.locator === null));

    const titles = await run(captures, 'discover-controls', {...params, peerSelector: 'h3 a'});
    assert.equal(titles.status, 'completed');
    assert.equal(titles.peerSelector, 'h3 a');
    assert.equal(titles.sampleParentTag, 'h3');
    assert.equal(titles.truncated, false);
    assert.deepEqual(titles.controls.map(item => item.name), Array.from({length: 15}, (_, index) => `Article ${index}`));
    const article = titles.controls.find(item => item.name === 'Article 1');
    assert.deepEqual(article.locator, {
      strategy: 'role', role: 'link', name: 'Article 1', scope: ':is(#gs_res_ccl_mid) a:is(h3 a)'
    });
    let inspected = await run([card('cap-title', {tagName: 'a', domNameHint: article.name, selectors: [article.locator]})]);
    assert.equal(inspected.controls[0].status, 'located');
    assert.equal(inspected.controls[0].matchCount, 1);

    // An explicitly grouped selector cannot leak the matching name outside the region.
    const grouped = await run(captures, 'discover-controls', {...params, peerSelector: ':is(h3 a, #outside a)'});
    assert.equal(grouped.status, 'completed');
    assert.equal(grouped.controls.length, 15);
    const groupedArticle = grouped.controls.find(item => item.name === 'Article 1');
    inspected = await run([card('cap-title', {tagName: 'a', domNameHint: groupedArticle.name, selectors: [groupedArticle.locator]})]);
    assert.equal(inspected.controls[0].status, 'located');

    await page.evaluate(() => {
      const article = document.createElement('article');
      article.innerHTML = '<h3><a href="/duplicate">Article 1</a></h3>';
      document.querySelector('#gs_res_ccl_mid').appendChild(article);
    });
    const duplicate = await run(captures, 'discover-controls', {...params, peerSelector: 'h3 a'});
    assert.equal(duplicate.controls.filter(item => item.name === 'Article 1').length, 2);
    assert.ok(duplicate.controls.filter(item => item.name === 'Article 1').every(item => item.locator === null));
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), []);
  } finally {
    await browser.close();
  }
});

test('peerSelector rejects malformed or positional selectors, list escapes and filters missing the original sample', async () => {
  const {browser, page, run} = await fixture('<section id="articles"><h3><a id="sample" href="/one">Article 1</a></h3>' +
    '<h3><a href="/two">Article 2</a></h3></section><aside id="outside"><a href="/other">Outside title</a></aside>');
  try {
    const captures = [card('cap-sample', {tagName: 'a', domNameHint: 'Article 1', selectors: [{strategy: 'css', value: '#sample'}]})];
    const params = {captureId: 'cap-sample', regionSelector: '#articles'};
    for (const peerSelector of ['', '[[', null, 2, 'x'.repeat(513), 'h3 a, #outside a', 'h3 a:nth-child(1)',
      ':is(h3 a:nth-of-type(1))', 'h3:first-child a', ':scope h3 a']) {
      const receipt = await run(captures, 'discover-controls', {...params, peerSelector});
      assert.equal(receipt.status, 'blocked', JSON.stringify(peerSelector));
      assert.equal(receipt.error.code, 'invalid-peer-selector', JSON.stringify(peerSelector));
      assert.equal(receipt.actionAttempted, false);
    }
    for (const peerSelector of ['#outside a', 'h3 a:not(#sample)']) {
      const receipt = await run(captures, 'discover-controls', {...params, peerSelector});
      assert.equal(receipt.error.code, 'sample-outside-peer-scope');
    }
    const missingPair = await run(captures, 'discover-controls', {peerSelector: 'h3 a'});
    assert.equal(missingPair.error.code, 'invalid-discovery-scope');
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), []);
  } finally {
    await browser.close();
  }
});

test('legacy id locators count duplicate IDs globally and preserve Unicode and CSS-escaped values', async () => {
  const {browser, page, run} = await fixture('<button id="duplicate">First</button><button id="duplicate">Second</button>' +
    '<button id="结果:2">Unicode</button><button id="escaped">Escaped</button>');
  try {
    const captures = [card('cap-duplicate', {tagName: 'button', selectors: [{strategy: 'id', value: 'duplicate'}]})];
    const inspected = await run(captures);
    assert.equal(inspected.controls[0].status, 'ambiguous');
    assert.equal(inspected.controls[0].matchCount, 2);
    const acted = await run(captures, 'act', {captureId: 'cap-duplicate', action: 'click'});
    assert.equal(acted.status, 'blocked');
    assert.equal(acted.actionAttempted, false);
    const trickyId = 'quoted"\\id';
    await page.evaluate(value => document.querySelector('#escaped').id = value, trickyId);
    for (const value of ['结果:2', trickyId]) {
      const receipt = await run([card('cap-unique', {tagName: 'button', selectors: [{strategy: 'id', value}]})]);
      assert.equal(receipt.controls[0].status, 'located');
      assert.equal(receipt.controls[0].matchCount, 1);
    }
    assert.deepEqual(await page.evaluate(() => window.fixtureClicks), []);
  } finally {
    await browser.close();
  }
});
