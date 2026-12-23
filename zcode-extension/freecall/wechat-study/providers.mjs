import {spawn} from 'node:child_process';
import {join} from 'node:path';
import {freemem} from 'node:os';
import {LineReader} from './engine.mjs';

export async function streamSSE(chunks,run){
  const lines=new LineReader('WX? ',run);
  let buffer='',text='';
  for await(const chunk of chunks){
    buffer+=chunk;
    let i;
    while((i=buffer.indexOf('\n'))>=0){
      const s=buffer.slice(0,i).trim();buffer=buffer.slice(i+1);
      if(!s.startsWith('data:'))continue;
      const data=s.slice(5).trim();
      if(data==='[DONE]')return;
      const d=JSON.parse(data).choices?.[0]?.delta?.content;
      if(typeof d==='string'){
        text+=d;const state=lines.update(text);
        if(state==='blocked'||state==='stopped')throw Error('模型指令不合规');
        if(lines.ended)return;
      }
    }
    if(buffer.length>65536)throw Error('SSE');
  }
}
export async function deepseek(query,run){
  const key=process.env.DEEPSEEK_API_KEY,model=process.env.DEEPSEEK_MODEL;
  if(!key||!model)throw Error('请配置 DEEPSEEK_API_KEY 和 DEEPSEEK_MODEL');
  const r=await fetch('https://api.deepseek.com/chat/completions',{
    method:'POST',redirect:'error',signal:AbortSignal.timeout(30000),
    headers:{Authorization:'Bearer '+key,'Content-Type':'application/json'},
    body:JSON.stringify({model,stream:true,max_tokens:240,messages:[
      {role:'system',content:'Select read operations for WeChat. Only emit newline-terminated lines WX? sessions, WX? messages, WX? input, WX? send_button or WX? changes. End with WX? END. No prose. Never send or edit.'},
      {role:'user',content:query}
    ]})
  });
  if(!r.ok)throw Error('DeepSeek HTTP '+r.status);
  await streamSSE(r.body.pipeThrough(new TextDecoderStream()),run);
}

// Optional local Laya/OpenJev worker. It sees the instruction only.
export async function jev(text){
  if(freemem()<3*1024**3)throw Error('可用内存不足 3 GiB，跳过本地模型');
  const base=process.env.WX_JEV_ROOT;
  if(!base)throw Error('请将 WX_JEV_ROOT 设置为含本地权重的 zcode-gpt-consult 目录');
  const runtime=join(base,'runtime');
  const p=spawn(join(runtime,'python','python.exe'),['-I',join(base,'gpt-consult','review.py'),join(runtime,'weights')],
    {windowsHide:true,stdio:['pipe','pipe','ignore'],env:{SystemRoot:process.env.SystemRoot,TEMP:process.env.TEMP,TMP:process.env.TMP,CONSULT_PARENT_PID:String(process.pid)}});
  const queries={sessions:'Does the user want to inspect the conversation list?',messages:'Is this asking to read or detect chat messages?',input:'Is this about the message input field?',send_button:'Is this about identifying the Send button?',changes:'Is this about incoming messages or updates?'};
  const questions=Object.fromEntries(Object.entries(queries).map(([k,instructions])=>[k,{instructions,type:'noul',criteria:{false:'no',true:'yes'}}]));
  let raw='';
  p.stdout.setEncoding('utf8');p.stdout.on('data',d=>raw+=d);p.stdin.on('error',()=>{});
  const closed=new Promise(resolve=>{p.on('error',()=>resolve(-1));p.on('close',resolve)});
  const t=setTimeout(()=>p.kill(),35000);
  p.stdin.end(JSON.stringify({questions,text:text.slice(0,500)})+'\n');
  const code=await closed;clearTimeout(t);
  if(code!==0)throw Error('未找到本地 JEV，或加载失败');
  const answer=JSON.parse(raw);
  if(answer.error)throw Error('本地判别失败');
  return Object.keys(queries).map(k=>[k,answer[k]]).sort((a,b)=>b[1]-a[1]);
}
