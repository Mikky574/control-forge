import assert from 'node:assert/strict';
import {readFile,mkdir} from 'node:fs/promises';
import {join,resolve} from 'node:path';
import {setTimeout as sleep} from 'node:timers/promises';
import {LineReader} from './engine.mjs';
import {activate,deactivate} from './extension.js';
import {streamSSE} from './providers.mjs';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const reads=[];
const r=new LineReader('WX? ',x=>reads.push(x));
r.update('WX? in');assert.equal(reads.length,0);
r.update('WX? input\n');r.update('WX? input\nWX? input\n');
assert.deepEqual(reads,['input']);
assert.equal(r.update('WX? input\nWX? input\nWX? send\nWX? messages\n'),'blocked');
assert.equal(reads.length,1);
const s=new LineReader('WX? ',()=>assert.fail());
s.update('WX? se');assert.equal(s.update('WX? input\n'),'stopped');
const sse=[];
const raw=['WX? in','put\nWX? m','essages\nWX? END\n'].map(content=>'data: '+JSON.stringify({choices:[{delta:{content}}]})+'\r\n\r\n').join('');
await streamSSE([raw.slice(0,4),raw.slice(4,60),raw.slice(60)],v=>sse.push(v));
assert.deepEqual(sse,['input','messages']);
console.log('PASS partial / replay / forbidden / rewritten / SSE');
if(!process.argv[2])process.exit(0);
const dir=resolve(process.argv[2]);await mkdir(dir,{recursive:true});
let arm,rows=[{rowId:1,kind:'assistantText',text:'old'}];
const ctx={extension:{dataPath:dir},commands:{register(k,f){if(k==='arm')arm=f}},views:{register(){}},slots:{update(){}},grants:{async request(){}},
 workbench:{async visibleSessions(){return [{sessionId:'mock',focused:true}]}},
 sessions:{async readRows(){return {logEpoch:'A',rows}}}};
const state=async()=>JSON.parse(await readFile(join(dir,'wechat-session.json'),'utf8'));
function mcp(name){
 const res=spawnSync(process.execPath,[fileURLToPath(new URL('./mcp.mjs',import.meta.url))],{windowsHide:true,env:{...process.env,WX_STUDY_DATA:dir},encoding:'utf8',
 input:JSON.stringify({jsonrpc:'2.0',id:2,method:'tools/call',params:{name}})+'\n',timeout:18000});
 const x=JSON.parse(res.stdout);assert.ok(!x.result.isError);return JSON.parse(x.result.content[0].text);
}
await activate(ctx);
try{
 await arm();
 const token=(await state()).token;
 assert.match(token,/^[a-f0-9]{12}$/);
 const t='WX? '+token+' ';
 rows.push({rowId:2,kind:'reasoning',text:t+'messages\n',state:'streaming'});
 const row={rowId:3,kind:'assistantText',text:t+'input\n'+t+'send_',state:'streaming'};
 rows.push(row);
 await sleep(1800);
 let info=await state();assert.equal(info.results.length,1);
 assert.equal(info.results[0].result.role,'Edit');console.log('PASS real UIA before end of simulated row',info.results[0]);
 row.text+='button\n'+t+'END\n';row.state='complete';
 await sleep(1700);
 info=mcp('wx_stream');
 assert.equal(info.results.length,2);
 assert.equal(info.results[1].result.role,'Button');
 console.log('PASS MCP feedback',info.results[1]);
 const fresh=mcp('wx_structure');assert.equal(fresh.controls.messages,'List');
 console.log('PASS MCP wx_structure',fresh.view);
}finally{await deactivate()}
