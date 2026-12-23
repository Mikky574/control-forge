import {watch,project} from './engine.mjs';

export function registerDashboard(ctx, observe=watch, stream=null) {
  let worker, expiry=0, status='idle', snapshot=null;
  const events=[];
  function state(){
    return {status,snapshot,streaming:!!stream?.active(),events:[...events],remaining:Math.max(0,Math.ceil((expiry-Date.now())/1000))};
  }
  function log(text){
    events.unshift({at:Date.now(),text});
    events.splice(20);
  }
  function accept(frame){
    if(!frame?.controls)return;
    snapshot=Object.fromEntries(['sessions','messages','input','send_button'].map(k=>[k,project(k,frame)]));
    const d=frame.diff;
    if(frame.kind==='baseline')log('已读取可见控件');
    else if(d.chatChanged)log('对话已切换');
    else if(d.appendCandidates)log('列表末尾新增候选 '+d.appendCandidates+' 条');
    else if(d.messageListChanged)log('当前消息列表变化');
    else if(d.enteredView)log(d.enteredView+' 个会话进入可见区域');
    else if(d.sessionLabelChanges)log(d.sessionLabelChanges+' 个会话摘要变化');
    else log('界面控件变化');
  }
  function close(){
    const old=worker;
    worker=null;
    expiry=0;
    if(old){old.stop();status='stopped';log('本地观察已停止')}
    return state();
  }
  function start(seconds){
    if(worker)return state();
    snapshot=null;
    expiry=seconds?Date.now()+seconds*1000:0;
    status=seconds?'watching':'reading';
    const job=observe(seconds,frame=>{
      if(worker!==job)return;
      if(frame.kind==='end')log('完成 '+frame.reads+' 次读取，状态变化 '+frame.changes+' 次');
      else accept(frame);
    });
    worker=job;
    job.closed.then(code=>{
      if(worker!==job)return;
      worker=null;expiry=0;
      status=code===0&&snapshot?'ready':'unavailable';
      if(status==='unavailable')log('请显示微信主窗口并打开一个对话');
    });
    return state();
  }
  const tool=run=>({inputSchema:{type:'object',properties:{},additionalProperties:false},run});
  ctx.views.register('freecall',{entry:'dashboard.html',tools:{
    state:tool(state), refresh:tool(()=>start(0)), observe:tool(()=>start(90)), stop:tool(close),
    stream:tool(async()=>{
      if(!stream)return state();
      close();
      const wasOn=stream.active();
      await stream.toggle();
      log(stream.active()?'开始跟随当前对话':wasOn?'已停止跟随':'请打开已有对话并允许读取会话');
      return state();
    })
  }});
  ctx.commands.register('open',()=>ctx.views.open('freecall','app'));
  const names={sessions:'会话列表',messages:'消息列表',input:'输入框',send_button:'发送按钮',changes:'变化记录'};
  return {close,accept,record:r=>log((r.phase==='streaming'?'流式读取':'完成后读取')+' · '+names[r.verb])};
}
