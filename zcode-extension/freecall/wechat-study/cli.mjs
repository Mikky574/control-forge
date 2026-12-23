import {inspect,watch,verbs,project,LineReader} from './engine.mjs';
import {deepseek,jev} from './providers.mjs';
import {setTimeout as delay} from 'node:timers/promises';
const labels={sessions:'会话列表',messages:'当前消息',input:'聊天输入框',send_button:'发送按钮',changes:'最近变化'};
function display(x){
  if(x.controls){
    const w=x.view,c=x.controls,d=x.diff;
    console.log('可见会话 '+w.sessionRows+'   消息行 '+w.messageRows+'   可读气泡 '+w.readable+'   文字项 '+w.textItems);
    console.log('输入框 '+c.input+'   发送按钮 '+c.sendMatches+' 个   只读观察');
    if(x.kind==='change')console.log('  '+(d.chatChanged?'切换对话':d.appendCandidates?'末尾新增候选 '+d.appendCandidates:d.messageListChanged?'消息区变化':'会话列表变化')+'   摘要变化 '+d.sessionLabelChanges+'   进入列表 '+d.enteredView);
  }else if(x.kind==='end')console.log('观察结束   读取 '+x.reads+' 次   UIA 通知 '+x.total+' 次   状态变化 '+x.changes+' 次');
  else console.log('请显示已登录的微信主窗口并打开一个对话。');
}
async function main(){
  const [mode='watch',...args]=process.argv.slice(2);
  if(mode==='watch'){
    const w=watch(Number(args[0]||90),display);
    process.once('SIGINT',()=>w.stop());
    if(await w.closed!==0)process.exitCode=1;
    return;
  }
  if(mode==='inspect'){display(await inspect());return}
  const query=args.join(' ')||'检查会话列表、消息、输入框和发送按钮';
  const start=performance.now(),tasks=[];
  const print=(...a)=>console.log(Math.round(performance.now()-start)+'ms',...a);
  function run(v){
    if(!verbs.includes(v))return;
    print('开始读取',labels[v]);
    tasks.push(inspect().then(x=>print(labels[v],JSON.stringify(project(v,x)))).catch(()=>{print('窗口读取失败');process.exitCode=1}));
  }
  if(mode==='demo'){
    const r=new LineReader('WX? ',run);let s='';
    for(const v of ['sessions','messages','input','send_button']){
      s+='WX? '+v+'\n';r.update(s);await delay(450);
    }
    print('模拟输出结束');
  }else if(mode==='deepseek'){await deepseek(query,run);print('模型输出结束')}
  else if(mode==='jev'){
    const ranks=await jev(query);print('本地模型候选',JSON.stringify(ranks));
    const names={sessions:/会话|对话列表/,messages:/消息|气泡|聊天记录/,input:/输入框|编辑框/,send_button:/发送按钮|发送键/};
    const exact=Object.keys(names).filter(k=>names[k].test(query));
    for(const [v,p] of ranks)if(exact.length?exact.includes(v):p>=0.8&&v!=='changes')run(v);
    if(!tasks.length)print('没有高分的单次读取项。持续变化请用 watch。');
  }else throw Error('可选 watch / inspect / demo / jev / deepseek');
  await Promise.all(tasks);
}
main().catch(e=>{console.error(e.message);process.exitCode=1});
