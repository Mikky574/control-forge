import {spawn} from 'node:child_process';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';

export const verbs=['sessions','messages','input','send_button','changes'];
export function project(v,frame) {
  if(!frame?.controls)return {state:'no_window'};
  const {controls:c,view:w,diff:d}=frame;
  switch(v) {
    case 'sessions':return {role:c.sessions,rows:w.sessionRows,multiline:w.multilineSessions};
    case 'messages':return {role:c.messages,rows:w.messageRows,bubbles:w.bubbles,readable:w.readable};
    case 'input':return {role:c.input,qt:c.inputClass,value:c.inputValuePattern,text:c.inputTextPattern};
    case 'send_button':return {role:c.send,matches:c.sendMatches,qt:c.sendClass,invoke:c.sendInvokePattern};
    case 'changes':return {seq:frame.seq,events:frame.eventCount,...d};
    default:throw Error('unknown read');
  }
}
export function watch(seconds,onFrame) {
  if(!Number.isInteger(seconds)||seconds<0||seconds>600)throw Error('duration');
  const bin=fileURLToPath(new URL('./Observer.exe',import.meta.url));
  const child=spawn(bin,[String(seconds)],{windowsHide:true,stdio:['ignore','pipe','ignore']});
  const timer=setTimeout(()=>child.kill(),10000+seconds*1000);
  const closed=new Promise(resolve=>{
    child.on('error',()=>resolve(-1));
    child.on('close',code=>{clearTimeout(timer);resolve(code)});
  });
  createInterface({input:child.stdout}).on('line',line=>{
    let j;try{j=JSON.parse(line)}catch{return}
    onFrame(j);
  });
  return {closed,stop(){child.kill()}};
}
export async function inspect(){
  let view;
  const w=watch(0,x=>{if(x.controls)view=x});
  if(await w.closed!==0||!view)throw Error('微信窗口不可读，请显示主窗口并打开一个对话');
  return view;
}

// One stream per response. ZCode supplies cumulative snapshots; SSE supplies deltas.
export class LineReader {
  constructor(prefix,run){this.prefix=prefix;this.run=run;this.text='';this.pos=0;this.seen=new Set();this.ended=false}
  update(text,state='streaming'){
    if(this.ended)return;
    if(!['streaming','complete'].includes(state)||typeof text!=='string'||!text.startsWith(this.text)||text.length>8192){
      this.ended=true;return 'stopped';
    }
    this.text=text;
    for(;;){
      let n=text.indexOf('\n',this.pos);
      if(n===-1)break;
      const line=text.slice(this.pos,n).trimEnd();
      this.pos=n+1;
      if(line===this.prefix+'END'){this.ended=true;return 'end'}
      if(!line.startsWith(this.prefix))continue;
      const v=line.slice(this.prefix.length);
      if(!verbs.includes(v)){this.ended=true;return 'blocked'}
      if(!this.seen.has(v)){this.seen.add(v);this.run(v,state)}
    }
    if(state==='complete')this.ended=true;
  }
}
