import {withSelectedTab} from './selected-tab.mjs';

const [file, scope] = process.argv.slice(2);
try {
  if (!file || process.argv.length > 4) throw Error('Usage: node read-selected-tab.mjs <learning-input.json> [region-selector]');
  const snapshot = await withSelectedTab(file, async ({call, origin, original}) => {
    const observe = (expectedOrigin, start, selector) => {
      if (location.origin !== expectedOrigin) return {status: 'origin-changed'};
      const regions = selector ? [...document.querySelectorAll(selector)] : [document.querySelector('main') || document.body];
      const visible = regions.filter(element => element?.getClientRects().length && getComputedStyle(element).visibility === 'visible');
      const initial = start ? new URL(start) : null;
      return {status: 'observed', path: location.pathname, readyState: document.readyState,
        hasQuery: location.search.length > 0,
        exactStart: initial ? location.href === start : null,
        sameQuery: initial ? location.search === initial.search : null,
        sameFragment: initial ? location.hash === initial.hash : null,
        visibleRegions: visible.length,
        visibleText: visible.length === 1 ? (visible[0].innerText || '').trim().slice(0, 420) : ''};
    };
    const args = [origin, original, scope || null].map(value => JSON.stringify(value)).join(',');
    const result = await call('Runtime.evaluate', {expression: '(' + observe + ')(' + args + ')', returnByValue: true});
    if (result.exceptionDetails) throw Error('Page read did not complete. Check the region selector or current page.');
    return result.result.value;
  });
  console.log(JSON.stringify(snapshot));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
