import {readFile} from 'node:fs/promises';
import {setTimeout as delay} from 'node:timers/promises';
import {withSelectedTab} from './selected-tab.mjs';

const [,, file, captureId, action, targetOverride] = process.argv;
if (!file || !captureId || !['inspect', 'select'].includes(action)) {
  throw Error('Usage: node frame-tabs.mjs <session-bundle.json> <captureId> inspect|select [testTargetId]');
}
const bundle = JSON.parse(await readFile(file, 'utf8'));
const saved = bundle.captures?.find(item => item.captureId === captureId)?.capture;
const control = saved?.control;
const chain = control?.frameChain;
if (!Array.isArray(chain) || !chain.length || chain.some(step => !step.selector || !step.origin || !step.path)) {
  throw Error('This capture has no unambiguous iframe chain');
}
const candidate = (control.locatorCandidates || control.selectors || []).find(step =>
  step.strategy === 'css' && step.matchCount === 1 && typeof step.value === 'string');
if (!candidate) throw Error('The captured control has no unique CSS candidate');
const label = control.accessibleName || saved.annotation?.name;
if (action === 'select' && (control.jev?.kind !== 'tab_select' || !label)) {
  throw Error('Only a captured and named tab can be selected by this helper');
}
const input = targetOverride ? {...bundle, cdp:{...bundle.cdp, targetId:targetOverride}} : bundle;
const autoAttach = {autoAttach:true, waitForDebuggerOnStart:false, flatten:true,
  filter:[{type:'iframe'}, {exclude:true}]};

const result = await withSelectedTab(input, async ({call, onEvent, original}) => {
  const sessions = new Map();
  const configure = sid => call('Target.setAutoAttach',autoAttach,3000,sid);
  onEvent((method, params) => {
    if (method === 'Target.attachedToTarget' && params.targetInfo?.type === 'iframe') {
      sessions.set(params.targetInfo.targetId, params.sessionId);
      configure(params.sessionId).catch(() => {});
    }
    if (method === 'Target.detachedFromTarget') {
      for (const [key,value] of sessions) if (value === params.sessionId) sessions.delete(key);
    }
  });
  if (original) {
    const root = await call('Runtime.evaluate',{expression:'location.href',returnByValue:true});
    if (root.result?.value !== original) throw Error('Open the recorded workbook URL in the test tab');
  }
  await configure();

  const worldFor = (frameId,sid) => call('Page.createIsolatedWorld',{
    frameId,worldName:'control-forge-readonly-frame-replay',
  },3000,sid);
  async function evaluate(expression, contextId, sid, returnByValue = true) {
    const row = await call('Runtime.evaluate',{expression,contextId,returnByValue},3000,sid);
    if (row.exceptionDetails) throw Error(row.exceptionDetails.exception?.description || 'Frame evaluation failed');
    return row.result;
  }
  const frameIdByOwner = async (node,sid) => {
    if (node.frameId) return node.frameId;
    for (const id of sessions.keys()) {
      const owner = await call('DOM.getFrameOwner',{frameId:id},1000,sid).catch(() => null);
      if (owner?.backendNodeId === node.backendNodeId) return id;
    }
    throw Error('Browser did not confirm the frame identity');
  };
  async function locate() {
    let frameId = (await call('Page.getFrameTree')).frameTree.frame.id;
    let sid;
    for (const step of chain) {
      const parent = (await worldFor(frameId,sid)).executionContextId;
      const owner = await evaluate(`(() => {
        const matches = document.querySelectorAll(${JSON.stringify(step.selector)});
        const el = matches[0];
        if (matches.length !== 1 || !['iframe','frame'].includes(el.localName) ||
            !el.getClientRects().length) throw Error('Expected one visible iframe');
        return el;
      })()`,parent,sid,false);
      try {
        const {node} = await call('DOM.describeNode',{objectId:owner.objectId},3000,sid);
        frameId = await frameIdByOwner(node,sid);
      } finally {
        await call('Runtime.releaseObject',{objectId:owner.objectId},1000,sid).catch(() => {});
      }
      sid = sessions.get(frameId) || sid;
      const context = (await worldFor(frameId,sid)).executionContextId;
      const path = (await evaluate('({origin:location.origin,path:location.pathname})',context,sid)).value;
      if (path.origin !== step.origin || path.path !== step.path) throw Error('Iframe origin or path changed');
    }
    return {sid, context:(await worldFor(frameId,sid)).executionContextId};
  }
  let scope, last;
  const deadline = Date.now()+15000;
  do {
    try { scope = await locate(); } catch (error) { last=error; await delay(200); }
  } while (!scope && Date.now()<deadline);
  if (!scope) throw last;
  const terminalFrame = chain.at(-1);
  const inspectTab = activate => evaluate(`(() => {
    if (location.origin !== ${JSON.stringify(terminalFrame.origin)} ||
        location.pathname !== ${JSON.stringify(terminalFrame.path)})
      throw Error('Iframe origin or path changed');
    const normalize = value => String(value || '').replace(/\\s+/g,' ').trim();
    const matches = document.querySelectorAll(${JSON.stringify(candidate.value)});
    const el = matches[0];
    if (matches.length !== 1 || !el.getClientRects().length || getComputedStyle(el).visibility !== 'visible')
      throw Error('Captured tab must have one visible match in the recorded iframe');
    const role = el.getAttribute('role');
    const actual = normalize(el.getAttribute('aria-label') || el.textContent);
    if (role !== 'tab' || actual !== normalize(${JSON.stringify(label)}))
      throw Error('Tab semantics do not match the recorded control');
    if (el.getAttribute('aria-disabled') === 'true' || el.matches(':disabled'))
      throw Error('The captured tab is disabled');
    const before = el.getAttribute('aria-selected');
    if (${activate} && before !== 'true') el.click();
    return {label:actual, role, selected:before};
  })()`,scope.context,scope.sid);
  const before = (await inspectTab(action === 'select')).value;
  let after = before;
  if (action === 'select' && before.selected !== 'true') {
    for (let attempt=0; attempt<25; attempt++) {
      after = (await inspectTab(false)).value;
      if (after.selected === 'true') break;
      await delay(120);
    }
  }
  return {status:action === 'inspect' ? 'observed' : before.selected === 'true' ? 'already-selected' :
    after.selected === 'true' ? 'verified' : 'not-confirmed',
    action, frameChain:chain, selector:candidate.value, before, after};
});
console.log(JSON.stringify(result,null,2));
