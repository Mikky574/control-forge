import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {inspect,watch} from './engine.mjs';

const tools=[
  ['wx_structure','读取微信可见控件的匿名结构与计数。不会输入或发送。'],
  ['wx_changes','观察微信 12 秒，返回变化统计，不返回聊天内容。'],
  ['wx_stream','获取已由用户开启的本轮只读观察码和执行回执。未开启时不监控会话。']
].map(([name,description])=>({name,description,inputSchema:{type:'object',properties:{},additionalProperties:false},annotations:{readOnlyHint:true}}));
async function call(name){
  if(name==='wx_structure')return inspect();
  if(name==='wx_changes'){
    const changes=[];
    const w=watch(12,x=>{if(x.kind==='change')changes.push(x.diff);else if(x.kind==='end')changes.push(x)});
    if(await w.closed!==0)throw Error();
    return changes;
  }
  if(name==='wx_stream'){
    try{
      const load=async()=>JSON.parse(await readFile(join(process.env.WX_STUDY_DATA,'wechat-session.json'),'utf8'));
      let x=await load();
      const original=x.token;
      for(let i=0;i<35 && x.results.some(r=>r.result.state==='reading');i++){
        await new Promise(r=>setTimeout(r,100));x=await load();
        if(x.token!==original)return {status:'off'};
      }
      if(Date.now()<x.expires&&['ready','parsed'].includes(x.status))return x;
    }catch{}
    return {status:'off'};
  }
  throw Error();
}
const reply=msg=>process.stdout.write(JSON.stringify({jsonrpc:'2.0',...msg})+'\n');
createInterface({input:process.stdin}).on('line',async line=>{
  let q;try{q=JSON.parse(line)}catch{return}
  if(q?.id==null)return;
  const {id,method,params={}}=q;
  if(method==='initialize')return reply({id,result:{protocolVersion:params.protocolVersion||'2025-03-26',capabilities:{tools:{}},serverInfo:{name:'wechat-study',version:'0.2.1'}}});
  if(method==='ping')return reply({id,result:{}});
  if(method==='tools/list')return reply({id,result:{tools}});
  if(method!=='tools/call'||!tools.some(t=>t.name===params.name))return reply({id,error:{code:-32601,message:'Unknown method'}});
  try{
    const data=await call(params.name);
    reply({id,result:{content:[{type:'text',text:JSON.stringify(data)}]}});
  }catch{reply({id,result:{isError:true,content:[{type:'text',text:'请显示微信主窗口，打开一个聊天，并检查 Observer.exe。'}]}})}
});
