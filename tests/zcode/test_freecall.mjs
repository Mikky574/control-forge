import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {registerDashboard} from '../../zcode-extension/freecall/wechat-study/dashboard.mjs';
const root=new URL('../../zcode-extension/freecall/wechat-study/',import.meta.url);
const html=readFileSync(new URL('dashboard.html',root),'utf8');
new vm.Script(html.split('<script>')[1].split('</script>')[0]);
let tools,cb,exit,stops=0,starts=0;
const ctx={
  views:{register(id,opts){assert.equal(id,'freecall');tools=opts.tools}},
  commands:{register(id){assert.equal(id,'open')}}
};
const dashboard=registerDashboard(ctx,(seconds,fn)=>{
  starts++;cb=fn;
  const closed=new Promise(resolve=>exit=resolve);
  return {closed,stop(){stops++;exit(-1)}};
});
assert.equal(tools.state.run().status,'idle');
tools.observe.run();tools.observe.run();
assert.equal(starts,1);
const data={kind:'baseline',controls:{input:'Edit',sendMatches:1,send:'Button',sessions:'List',messages:'List',raw:'SECRET'},
  view:{sessionRows:8,bubbles:3,readable:3,raw:'SECRET'},diff:{}};
cb(data);
cb({...data,kind:'change',diff:{chatChanged:true,appendCandidates:5}});
let state=tools.state.run();
assert.equal(state.snapshot.input.role,'Edit');
assert.equal(state.events[0].text,'对话已切换');
assert.ok(!JSON.stringify(state).includes('SECRET'));
tools.stop.run();dashboard.close();assert.equal(stops,1);
const old=cb;
tools.refresh.run();old(data);assert.equal(tools.state.run().snapshot,null);
exit(3);await Promise.resolve();
assert.equal(tools.state.run().status,'unavailable');
console.log('PASS Freecall view syntax, no autostart, session switch, filtering, stop and late callbacks');
