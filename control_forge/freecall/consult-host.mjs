// Native host for a locally installed GPT Consult 1.1 project. No ZCode APIs.
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {createInterface} from 'node:readline';
import {existsSync} from 'node:fs';
import {AsyncLocalStorage} from 'node:async_hooks';

const [project,dir,mode]=process.argv.slice(2);
const load=name=>import(pathToFileURL(path.join(project,'gpt-consult',name)));
const {Consult}=await load('consult.mjs');
const {Setup}=await load('backend.mjs');
const {Reviewer}=await load('privacy.mjs');
const setup=new Setup(project,{home:path.join(dir,'services-home')});
setup.local=path.join(dir,'bindings');
const out=data=>process.stdout.write(JSON.stringify(data)+'\n');
if(mode==='--check'){
  out({gpt:setup.has('gpt'),gemini:setup.has('gemini'),jev:setup.has('jev')});
  process.exit(0);
}
const owner=new AsyncLocalStorage();
const owners=new WeakMap();
const app=new Consult(dir,{setup,environment:setup.environment,reviewer:new Reviewer(setup.bin('jev')),
  notify:()=>{
    const client=owner.getStore();
    if(client)for(const j of app.jobs.values())if(!owners.has(j))owners.set(j,client);
    queueMicrotask(update);
  }});
const policy=path.join(project,'.local','settings.json');
if(existsSync(policy))app.config=policy; // init reads only. No configure endpoint.
await app.init();
app.settings={...app.settings,mode:'manual',preload:false,autoStart:false};
const pending=new Set(['review','manual_edit','review_error','rewrite_required','setup_required']);
let last='',displayed='';
function update(){
  const jobs=[...app.jobs.values()].reverse();
  const j=jobs.find(x=>x.id===displayed&&pending.has(x.status))??
    jobs.find(x=>pending.has(x.status))??jobs[0];
  if(!j)return;
  displayed=j.id;
  const item={kind:'task',id:j.id,revision:j.revision,provider:j.provider,state:j.status,
    agent:owners.get(j)||'Agent',
    attention:pending.has(j.status),text:pending.has(j.status)?j.text:'',
    message:j.status==='review'?(j.noReview?'未启用预审，请手动检查。':'预审通过，请核对后确认。'):j.message,
    action:j.setup?.next_args?.action||''};
  const key=JSON.stringify(item);
  if(key!==last){out(item);last=key}
}
const allowed=new Set(['consult_gpt','consult_result','consult_followup','consult_recover','consult_revise','consult_resume_setup']);
async function handle(event){
  const {id,revision,op}=event;
  if(op==='call'){
    if(!allowed.has(event.name))throw Error();
    const result=await owner.run(event.agent,()=>app.call(event.name,event.args));
    if(result.instruction)result.instruction=result.instruction.replaceAll('ZCode 浮窗','Freecall 任务卡');
    return result;
  }
  const job=app.jobs.get(id);
  if(!job||job.revision!==revision||id!==displayed)throw Error();
  if(op==='prepare'&&job.status==='setup_required'){
    const next=job.setup?.next_args;
    if(next&&['install_component','start_backend','bind'].includes(next.action)){
      const state=await setup.action(job.provider,app.settings,next);
      if(job.status!=='setup_required'||job.revision!==revision)return;
      if(state.status!=='ready'){
        job.setup=state;
        app.change(job,'setup_required',state.instruction);
        return;
      }
    }
    await app.call('consult_resume_setup',{request_id:id});
  }else if(op==='deny'||op==='confirm'&&job.status==='review'){
    app.decide({id,revision,text:job.text,cancel:op==='deny'});
  }else throw Error();
}
out({kind:'ready',review:app.settings.reviewEnabled});
const lines=createInterface({input:process.stdin});
lines.on('line',async line=>{
  let event;
  try{
    event=JSON.parse(line);
    const result=await handle(event);
    if(event.seq)out({seq:event.seq,result});
  }catch{
    out({seq:event?.seq,error:'操作失败，先核对原任务状态，请勿重复提交。'});
  }
  update();
});
lines.on('close',()=>{app.close();process.exit(0)});
