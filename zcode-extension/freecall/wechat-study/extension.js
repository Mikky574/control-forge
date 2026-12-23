import {LineReader,watch,project,inspect} from './engine.mjs';
import {mkdir,writeFile,rename} from 'node:fs/promises';
import {join} from 'node:path';
import {randomBytes} from 'node:crypto';
import {registerDashboard} from './dashboard.mjs';

let live, dashboard;
export async function deactivate(){
  dashboard?.close();
  dashboard=null;
  if(live)live.stop();
  live=null;
}
export async function activate(ctx){
  let arming=false;
  const status=(text,tooltip)=>ctx.slots.update('listen',{text:live?'Freecall · 观察中':'Freecall',tooltip});
  async function arm(){
    if(live){live.stop();status('微信只读','已停止');return}
    if(arming)return;
    arming=true;
    try{
      await ctx.grants.request();
      const ws=(await ctx.workbench.visibleSessions()).filter(x=>x.focused&&!x.isDraft);
      if(ws.length!==1)throw Error();
      const {sessionId}=ws[0];
      const read=()=>ctx.sessions.readRows({sessionId,limit:16});
      const initial=await read();
      const token=randomBytes(6).toString('hex');
      const max=Math.max(-1,...initial.rows.map(r=>r.rowId));
      const dir=ctx.extension.dataPath;
      await mkdir(dir,{recursive:true});
      let stopped=false,frame,writing=Promise.resolve(),timer,activeRow,reader;
      const start=Date.now();
      let parsing=true;
      const data={token,start,expires:start+90000,results:[],events:[],status:'ready'};
      function save(){
        const raw=JSON.stringify(data);
        const path=join(dir,'wechat-session.json'),tmp=path+'.'+token;
        writing=writing.then(async()=>{await writeFile(tmp,raw);await rename(tmp,path)}).catch(()=>{});
        return writing;
      }
      function stop(why='stopped'){
        if(stopped)return;stopped=true;clearTimeout(timer);proc.stop();
        data.status=why;save();live=null;
        status('微信只读','本次观察结束，点击再次启用');
      }
      const proc=watch(90,x=>{
        if(stopped)return;
        if(!x.controls){if(x.kind!=='end')stop('unavailable');return}
        frame=x;
        dashboard.accept(x);
        if(x.kind==='change'){
          data.events.push({ms:Date.now()-start,...project('changes',x)});
          data.events=data.events.slice(-10);
        }
        save();
      });
      live={stop};await save();
      status('观察中 · 停止','90 秒，仅本次可见会话。请在这里要求学习微信控件');
      proc.closed.then(()=>stop('observer_end'));
      async function poll(){
        if(stopped)return;
        if(Date.now()>=data.expires)return stop('expired');
        try{
          const visible=await ctx.workbench.visibleSessions();
          if(!visible.some(w=>w.focused&&w.sessionId===sessionId))return stop('focus_changed');
          const snap=await read();
          if(stopped)return;
          if(snap.logEpoch!==initial.logEpoch)return stop('reset');
          if(!parsing){timer=setTimeout(poll,1000);return}
          const prefix='WX? '+token+' ';
          for(const row of snap.rows){
            if(row.kind!=='assistantText'||row.rowId<=max)continue;
            if(activeRow===undefined){
              if(!row.text.startsWith(prefix))continue;
              activeRow=row.rowId;
              reader=new LineReader(prefix,(verb,phase)=>{
                const record={verb,phase,ms:Date.now()-start,result:{state:'reading'}};
                data.results.push(record);
                dashboard.record(record);
                if(verb==='changes')record.result=project(verb,frame);
                else inspect().then(f=>{record.result=project(verb,f)})
                  .catch(()=>{record.result={state:'unavailable'}})
                  .finally(()=>{record.doneMs=Date.now()-start;if(!stopped)save()});
                save();
              });
            }
            if(activeRow!==row.rowId)continue;
            const event=reader.update(row.text,row.state);
            if(event==='blocked'||event==='stopped')return stop(event);
            if(reader.ended){parsing=false;data.status='parsed';await save()}
          }
        }catch{return stop('unavailable')}
        if(!stopped)timer=setTimeout(poll,120);
      }
      poll();
    }catch{status('请先授权','需要允许读取会话，并打开一个已有的 ZCode 对话')}
    finally{arming=false}
  }
  dashboard=registerDashboard(ctx,watch,{toggle:arm,active:()=>!!live});
  ctx.commands.register('arm',arm);
  status('Freecall','打开 Freecall 微信观察');
}
