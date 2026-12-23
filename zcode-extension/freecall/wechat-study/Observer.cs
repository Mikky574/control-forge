using System;
using System.Linq;
using System.Text;
using System.Collections.Generic;
using System.Threading;
using System.Diagnostics;
using System.Windows.Automation;
using System.Web.Script.Serialization;

// No input APIs, screenshots, network, clipboard, chat database or text export.
class Observer {
    static JavaScriptSerializer json=new JavaScriptSerializer();
    static AutoResetEvent wake=new AutoResetEvent(false);
    static int signals;
    static void Signal(){Interlocked.Increment(ref signals);wake.Set();}
    static void Emit(object data){Console.WriteLine(json.Serialize(data));Console.Out.Flush();}
    static AutomationElement Root(){
        var roots=AutomationElement.RootElement.FindAll(TreeScope.Children,
            new OrCondition(new PropertyCondition(AutomationElement.NameProperty,"微信"),
                new PropertyCondition(AutomationElement.NameProperty,"Weixin"),
                new PropertyCondition(AutomationElement.NameProperty,"WeChat")));
        var ok=new List<AutomationElement>();
        foreach(AutomationElement root in roots){
            var p=Process.GetProcessById(root.Current.ProcessId);
            if(!new[]{"Weixin","WeChat"}.Contains(p.ProcessName)||root.Current.IsOffscreen) continue;
            if(Find(root,"session_list")!=null)ok.Add(root);
        }
        if(ok.Count!=1)throw new Exception("window");
        return ok[0];
    }
    static AutomationElement Find(AutomationElement e,string id){
        return e.FindFirst(TreeScope.Descendants,new PropertyCondition(AutomationElement.AutomationIdProperty,id));
    }
    static string Role(AutomationElement e){return e==null?"absent":e.Current.ControlType.ProgrammaticName.Replace("ControlType.","");}
    static string SafeClass(AutomationElement e){
        var s=e.Current.ClassName??"";
        return System.Text.RegularExpressions.Regex.IsMatch(s,@"^(mmui::|Qt)[A-Za-z0-9_:]{1,72}$")?s:"other";
    }
    static AutomationElement[] Rows(AutomationElement list){
        if(list==null)return new AutomationElement[0];
        return list.FindAll(TreeScope.Children,new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.ListItem)).Cast<AutomationElement>().Take(120).ToArray();
    }
    static string[] oldMsgs=new string[0];
    static Dictionary<string,string> oldSessions=new Dictionary<string,string>();
    static string oldChat=null, last="";
    static int seq;
    static void Read(AutomationElement root,int eventCount,bool hooked){
        var sessions=Find(root,"session_list");
        if(sessions==null)throw new Exception("target");
        var ml=Find(root,"chat_message_list");
        var input=Find(root,"chat_input_field");
        var panel=Find(root,"chat_message_page");
        var buttons=(panel??root).FindAll(TreeScope.Descendants,new AndCondition(
            new PropertyCondition(AutomationElement.ControlTypeProperty,ControlType.Button),
            new OrCondition(new PropertyCondition(AutomationElement.NameProperty,"发送"),new PropertyCondition(AutomationElement.NameProperty,"Send"))))
            .Cast<AutomationElement>().Where(b=>!b.Current.IsOffscreen).ToArray();
        var ss=Rows(sessions);var mm=Rows(ml);
        var seen=new Dictionary<string,string>();
        int updated=0,newRows=0,previews=0;
        string chat="";
        foreach(var e in ss){
            var id=e.Current.AutomationId??"";
            var name=e.Current.Name??"";
            if(name.IndexOf('\n')>=0)previews++;
            object sel=e.GetCurrentPropertyValue(SelectionItemPattern.IsSelectedProperty,true);
            if(id.Length==0||seen.ContainsKey(id))continue;
            if(sel is bool && (bool)sel)chat=id;
            seen[id]=name;
            if(oldSessions.ContainsKey(id)){if(oldSessions[id]!=name)updated++;}
            else if(seq>0)newRows++;
        }
        if(chat==""&&input!=null)chat=input.Current.Name??"";
        var bubbles=mm.Where(e=>(e.Current.AutomationId??"").Contains("chat_bubble")||SafeClass(e).Contains("ChatTextItem")).ToArray();
        var texts=bubbles.Select(e=>e.Current.Name??"").ToArray();
        var plain=mm.Where(e=>SafeClass(e)=="mmui::ChatTextItemView")
            .Select(e=>e.Current.Name??"").Where(s=>!String.IsNullOrWhiteSpace(s)).ToArray();
        bool previewMatch=plain.Any(s=>s.Length>=3 && seen.Values.Any(v=>v.Contains(s)));
        bool sameChat=seq>0 && chat!="" && chat==oldChat;
        bool changed=seq>0 && !texts.SequenceEqual(oldMsgs);
        int overlap=0;
        if(sameChat&&changed){
            for(int n=Math.Min(oldMsgs.Length,texts.Length);n>0;n--){
                if(oldMsgs.Skip(oldMsgs.Length-n).SequenceEqual(texts.Take(n))){overlap=n;break;}
            }
        }
        int possible=overlap>0?texts.Length-overlap:0;
        var controls=new {
            sessions=Role(sessions),messages=Role(ml),input=Role(input),
            sendMatches=buttons.Length, send=buttons.Length==1?Role(buttons[0]):"absent_or_ambiguous",
            inputClass=input==null?"":SafeClass(input),
            sendClass=buttons.Length==1?SafeClass(buttons[0]):"",
            inputValuePattern=input!=null && (bool)input.GetCurrentPropertyValue(AutomationElement.IsValuePatternAvailableProperty),
            inputTextPattern=input!=null && (bool)input.GetCurrentPropertyValue(AutomationElement.IsTextPatternAvailableProperty),
            sendInvokePattern=buttons.Length==1 && (bool)buttons[0].GetCurrentPropertyValue(AutomationElement.IsInvokePatternAvailableProperty)
        };
        var view=new {sessionRows=ss.Length,identifiedSessions=seen.Count,multilineSessions=previews,
            messageRows=mm.Length,bubbles=texts.Length,readable=texts.Count(x=>x.Trim().Length>0),
            textItems=plain.Length,anyPreviewMatchesText=previewMatch,
            itemClasses=mm.Select(SafeClass).Distinct().Take(12).ToArray(),
            chatAnchor=chat!=""};
        string sig=json.Serialize(new{controls,view});
        var diff=new{sessionLabelChanges=updated,enteredView=newRows,chatChanged=seq>0 && chat!=oldChat,
            messageListChanged=changed,appendCandidates=possible,overlap=overlap};
        if(seq==0 || last!=sig || changed || updated>0 || newRows>0 || chat!=oldChat)
            Emit(new{kind=seq==0?"baseline":"change",seq=++seq,hooked,eventCount,controls,view,diff});
        oldSessions=seen;oldChat=chat;oldMsgs=texts;last=sig;
    }
    [MTAThread] static int Main(string[] args){
        Console.OutputEncoding=new UTF8Encoding(false);
        int seconds=0;
        if(args.Length>0&&(!int.TryParse(args[0],out seconds)||seconds<0||seconds>600))return 2;
        bool hooked=false;
        try{
            var root=Root();
            if(seconds>0){
                try{
                    Automation.AddStructureChangedEventHandler(root,TreeScope.Subtree,(s,e)=>Signal());
                    Automation.AddAutomationPropertyChangedEventHandler(root,TreeScope.Subtree,(s,e)=>Signal(),AutomationElement.NameProperty,SelectionItemPattern.IsSelectedProperty);
                    hooked=true;
                }catch{}
            }
            var timer=Stopwatch.StartNew();int total=0,reads=0;
            do{
                int n=Interlocked.Exchange(ref signals,0);total+=n;
                try{
                    if(root.Current.IsOffscreen){Emit(new{kind="hidden"});return 3;}
                    Read(root,n,hooked);reads++;
                }catch(ElementNotAvailableException){if(seconds==0)throw;}
                if(seconds==0)break;
                wake.WaitOne(1250);Thread.Sleep(160);
            }while(timer.Elapsed.TotalSeconds<seconds);
            if(seconds>0)Emit(new{kind="end",reads,total,changes=Math.Max(0,seq-1)});
            return reads>0?0:3;
        }catch(Exception e){Emit(new{kind="unavailable",error=e.GetType().Name});return 3;}
        finally{if(seconds>0)Automation.RemoveAllEventHandlers();}
    }
}
