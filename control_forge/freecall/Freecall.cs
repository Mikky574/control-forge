using System;
using System.Windows;
using System.Windows.Input;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Threading;
using System.Threading;
using System.Web.Script.Serialization;
using Forms=System.Windows.Forms;

using System.Diagnostics;
using System.IO;
using System.Text;
using System.Linq;

class FreecallMouse {
    static readonly string[] Names={"标控件","录步骤"};
    static Brush Ink(string hex){return (Brush)new BrushConverter().ConvertFromString(hex);}
    static T Part<T>(Window w,string name) where T:FrameworkElement{
        return (T)((Grid)w.Content).FindName(name);
    }
    static Window Surface(string title,int width,int height,string body){
        const string header=@"<Grid xmlns='http://schemas.microsoft.com/winfx/2006/xaml/presentation'>
          <Grid.Resources><Style TargetType='Button'>
            <Setter Property='Template'><Setter.Value><ControlTemplate TargetType='Button'>
              <Border Name='frame' CornerRadius='9' Background='{TemplateBinding Background}' Padding='10,7'>
                <ContentPresenter HorizontalAlignment='Center' VerticalAlignment='Center'/>
              </Border>
              <ControlTemplate.Triggers>
                <Trigger Property='IsMouseOver' Value='True'><Setter TargetName='frame' Property='Opacity' Value='0.72'/></Trigger>
                <Trigger Property='IsEnabled' Value='False'><Setter TargetName='frame' Property='Opacity' Value='0.45'/></Trigger>
              </ControlTemplate.Triggers>
            </ControlTemplate></Setter.Value></Setter>
            <Setter Property='Cursor' Value='Hand'/><Setter Property='Margin' Value='2'/>
            <Setter Property='Background' Value='#EBF1EF'/><Setter Property='Foreground' Value='#173336'/>
          </Style></Grid.Resources>";
        return new Window{Title="Freecall · "+title,Width=width,Height=height,Topmost=true,
            WindowStyle=WindowStyle.None,ResizeMode=ResizeMode.NoResize,Background=Brushes.Transparent,
            AllowsTransparency=true,ShowActivated=false,ShowInTaskbar=false,
            FontFamily=new FontFamily("Microsoft YaHei UI"),FontSize=13,
            Content=XamlReader.Parse(header+body+"</Grid>")};
    }
    static DispatcherTimer Timer(int ms,Action tick){
        var timer=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(ms)};
        timer.Tick+=delegate{timer.Stop();tick();};
        return timer;
    }
    readonly Window orb=Surface("鼠标助手",58,58,@"
      <Grid Cursor='Hand' Margin='4' AutomationProperties.Name='Freecall 鼠标助手'>
        <Ellipse Fill='#11212A' Stroke='#537073'/>
        <Path Fill='#EFFFFA' Data='M 13,35 L 20,14 Q 20.6,12 23,12 L 39,12 L 33,18 L 25,18 L 19,35 Z'/>
        <Path Fill='#6CE8C4' Data='M 24,22 L 34,22 L 28,28 L 22,28 Z'/>
        <Ellipse Name='dot' Width='12' Height='12' HorizontalAlignment='Right' VerticalAlignment='Bottom'
            Margin='0,0,2,2' Stroke='#11212A' StrokeThickness='2'/>
      </Grid>");
    readonly Window menu=Surface("切换模式",164,112,@"
      <Border Background='#12222B' BorderBrush='#405458' BorderThickness='1' CornerRadius='17' Padding='5'>
        <StackPanel Name='rows'/>
      </Border>");

    readonly Window card=Surface("工作台",370,416,@"
      <Border Background='#FCFDFE' BorderBrush='#C9D2D7' BorderThickness='1' CornerRadius='21' Padding='16'>
       <StackPanel>
        <DockPanel>
          <Button DockPanel.Dock='Right' Name='hide' Content='×' ToolTip='收起'/>
          <TextBlock Name='title' VerticalAlignment='Center' FontWeight='SemiBold' FontSize='17' Foreground='#152C33'/>
        </DockPanel>
        <TextBlock Height='50' TextWrapping='Wrap' Margin='0,8,0,0' Name='note' FontSize='12' Foreground='#456262'/>
        <StackPanel Name='review'>
          <ListBox Name='steps' Height='135' Background='#F2F6F6' BorderThickness='0' ScrollViewer.HorizontalScrollBarVisibility='Disabled'
             AutomationProperties.Name='采集内容'>
            <ListBox.ItemTemplate><DataTemplate><TextBlock Width='290' TextWrapping='Wrap' Padding='3,6' Text='{Binding}'/></DataTemplate></ListBox.ItemTemplate>
          </ListBox>
          <Grid Margin='0,9,0,9'>
            <TextBox Name='purpose' MaxLength='500' Padding='6' BorderBrush='#BDCCCF' AutomationProperties.Name='用途'/>
            <TextBlock Name='placeholder' IsHitTestVisible='False' Margin='9,0' VerticalAlignment='Center' Foreground='#697C81' Text='补充用途（可选）'/>
          </Grid>
          <DockPanel>
           <Button Name='share' DockPanel.Dock='Right' Content='交给 Agent' Background='#164D4B' Foreground='White'/>
           <ComboBox Name='agent' Margin='0,2,6,2' AutomationProperties.Name='接收方'/>
          </DockPanel>
          <DockPanel Margin='0,9,0,0'>
           <Button Name='save' DockPanel.Dock='Right' Content='保存本机'/>
           <Button Name='remove' DockPanel.Dock='Left' Content='移除选中'/>
           <Button Name='clear' DockPanel.Dock='Left' Content='结束'/>
           <Border/>
          </DockPanel>
        </StackPanel>
        <StackPanel Name='settings'>
          <TextBlock Text='专用 Chrome 本机端口' Margin='0,4'/>
          <TextBox Name='port' Padding='6' MaxLength='5' AutomationProperties.Name='端口'/>
          <TextBlock Text='GPT Consult 项目（仅填写可信目录，可留空）' Margin='0,14,0,5'/>
          <TextBox Name='project' Padding='6' AutomationProperties.Name='咨询项目'/>
          <TextBlock Name='clients' TextWrapping='Wrap' Height='56' Margin='0,14,0,0' Foreground='#536875'/>
          <DockPanel>
           <Button Name='apply' DockPanel.Dock='Right' Content='保存设置' Background='#164D4B' Foreground='White'/>
           <Button Name='copy' DockPanel.Dock='Left' Content='复制 MCP 配置'/>
           <Border/>
          </DockPanel>
        </StackPanel>
        <StackPanel Name='consult'>
          <TextBox Name='question' Height='206' Background='#EFF5F4' IsReadOnly='True' TextWrapping='Wrap' Padding='9' VerticalScrollBarVisibility='Auto' BorderThickness='0' AutomationProperties.Name='咨询草稿'/>
          <DockPanel Margin='0,10,0,0'>
            <Button Name='confirm' DockPanel.Dock='Right' Background='#164D4B' Foreground='White'/>
            <Button Name='deny' DockPanel.Dock='Left' Content='取消请求'/><Border/>
          </DockPanel>
        </StackPanel>
        <Button Name='start' Background='#164D4B' Foreground='White' Content='展开工具'/>
       </StackPanel>
      </Border>");
    readonly Window strip=Surface("采集进度",338,48,@"
        <Border CornerRadius='19' Background='#132934' Padding='8,4'>
         <DockPanel>
          <Button Name='cancel' Content='取消' DockPanel.Dock='Right'/>
          <Button Name='stop' Content='停止' DockPanel.Dock='Right'/>
          <TextBlock Name='count' Foreground='White' Margin='6,0' VerticalAlignment='Center' FontSize='12'/>
         </DockPanel>
        </Border>");
    readonly Button[] rows=new Button[2];
    readonly DispatcherTimer hold,expire;
    bool pressed,dragged,expanded,exiting;
    Point origin,anchor;
    int mode;
    string page="";
    Process host;
    static readonly string Root=AppDomain.CurrentDomain.BaseDirectory;
    static readonly string HostPath=Path.Combine(Root,"runtime","FreecallHost.exe");
    readonly JavaScriptSerializer json=new JavaScriptSerializer();

    public class TaskInfo {
        public string agent {get;set;}
        public string id {get;set;}
        public string provider {get;set;}
        public string state {get;set;}
        public string action {get;set;}
        public bool attention {get;set;}
        public int revision {get;set;}
        public string text {get;set;}
        public string message {get;set;}
    }
    public class State {
        public string phase {get;set;}
        public string notice {get;set;}
        public string purpose {get;set;}
        public string[] rows {get;set;}
        public string[] agents {get;set;}
        public string project {get;set;}
        public int port {get;set;}
        public TaskInfo task {get;set;}
    }
    State state=new State{phase="loading",task=new TaskInfo(),agents=new string[0],rows=new string[0],notice="正在启动…"};
    Button B(string name){return Part<Button>(card,name);}
    TextBox T(string name){return Part<TextBox>(card,name);}
    TextBlock L(string name){return Part<TextBlock>(card,name);}
    static Visibility ShowIf(bool show){return show?Visibility.Visible:Visibility.Collapsed;}
    ListBox Steps {get{return Part<ListBox>(card,"steps");}}
    ComboBox Agents {get{return Part<ComboBox>(card,"agent");}}
    void Send(object data){
        try{
            var bytes=Encoding.UTF8.GetBytes(json.Serialize(data)+"\n");
            var stream=host.StandardInput.BaseStream;
            stream.Write(bytes,0,bytes.Length);stream.Flush();
        }catch{L("note").Text="后台连接已中断，请重新启动。";}
    }
    void StartHost(){
        host=new Process{StartInfo=new ProcessStartInfo(HostPath,"--desktop "+Process.GetCurrentProcess().Id){
            UseShellExecute=false,RedirectStandardInput=true,RedirectStandardOutput=true,
            StandardOutputEncoding=new UTF8Encoding(false),CreateNoWindow=true}};
        host.OutputDataReceived+=(s,e)=>{
            if(e.Data==null){
                orb.Dispatcher.BeginInvoke(new Action(delegate{
                    if(!exiting){MessageBox.Show("后台服务已退出，请检查运行目录和本机设置。","Freecall");Quit();}
                }));
                return;
            }
            var next=new JavaScriptSerializer().Deserialize<State>(e.Data);
            orb.Dispatcher.BeginInvoke(new Action<State>(Update),next);
        };
        host.Start();host.BeginOutputReadLine();
    }
    void Quit(){
        if(exiting)return;
        exiting=true;
        if(host!=null&&!host.HasExited)host.StandardInput.Close();
        Application.Current.Shutdown();
    }
    FreecallMouse(){
        foreach(var w in new[]{orb,card,menu,strip}){
            w.Closing+=(s,e)=>{if(!exiting){e.Cancel=true;((Window)s).Hide();if(s==orb)orb.Dispatcher.BeginInvoke(new Action(Quit));}};
        }
        B("hide").Click+=delegate{HideCard();};
        T("purpose").TextChanged+=delegate{Part<TextBlock>(card,"placeholder").Visibility=ShowIf(T("purpose").Text.Length==0);};
        B("start").Click+=delegate{OpenMenu();expire.Start();};
        card.PreviewKeyDown+=(s,e)=>{if(e.Key==Key.Escape)HideCard();};
        B("clear").Click+=delegate{Send(new{op="cancel"});HideCard();};
        B("remove").Click+=delegate{Send(new{op="delete",index=Steps.SelectedIndex});};
        B("save").Click+=delegate{Send(new{op="save",purpose=T("purpose").Text});};
        B("share").Click+=delegate{Send(new{op="share",purpose=T("purpose").Text,agent=Agents.SelectedItem});};
        Agents.SelectionChanged+=delegate{B("share").IsEnabled=Agents.SelectedIndex>=0;};
        B("apply").Click+=delegate{Send(new{op="settings",port=T("port").Text,project=T("project").Text});};
        B("copy").Click+=delegate{
            try{
                Clipboard.SetText(json.Serialize(new{mcpServers=new{freecall=new{command=HostPath,args=new[]{"--mcp","--name","Agent"}}}}));
                L("note").Text="已复制 MCP 配置。合并到客户端，保留已有条目。";
            }catch{L("note").Text="剪贴板忙，请稍后再试。";}
        };
        B("deny").Click+=delegate{Decide("deny");};
        B("confirm").Click+=delegate{Decide(state.task.state=="review"?"confirm":"prepare");};
        Part<Button>(strip,"stop").Click+=delegate{Send(new{op="stop"});};
        Part<Button>(strip,"cancel").Click+=delegate{Send(new{op="cancel"});};
        hold=Timer(360,()=>{expanded=true;OpenMenu();});
        expire=Timer(6000,()=>menu.Hide());
        for(int i=0;i<2;i++){
            int index=i;
            var b=rows[i]=new Button{Height=46,FontSize=15,Foreground=Ink("#CEFFF3")};
            var row=new StackPanel{Orientation=Orientation.Horizontal};
            var icon=new System.Windows.Shapes.Path{
                Stroke=Ink("#85EAD2"),StrokeThickness=1.6,Width=24,Height=24,
                StrokeLineJoin=PenLineJoin.Round,StrokeStartLineCap=PenLineCap.Round,StrokeEndLineCap=PenLineCap.Round,
                Data=Geometry.Parse(i==0?
                  "M3 8 V4 Q3 3 4 3 H8 M16 3 H20 Q21 3 21 4 V8 M21 16 V20 Q21 21 20 21 H16 M8 21 H4 Q3 21 3 20 V16 M8 8 L12 18 13 13 18 12 Z":
                  "M9 6 A3 3 0 1 1 3 6 A3 3 0 1 1 9 6 M15 18 A3 3 0 1 0 21 18 A3 3 0 1 0 15 18 M10 6 H17 A3 3 0 0 1 17 12 H7 A3 3 0 0 0 7 18 H14")};
            row.Children.Add(icon);
            row.Children.Add(new TextBlock{Text=Names[i],Margin=new Thickness(13,0,0,0),VerticalAlignment=VerticalAlignment.Center});
            b.Content=row;
            System.Windows.Automation.AutomationProperties.SetName(b,Names[i]);
            b.Click+=delegate{Choose(index);};
            Part<StackPanel>(menu,"rows").Children.Add(b);
        }
        var area=SystemParameters.WorkArea;
        orb.Left=area.Right-94;orb.Top=Math.Max(area.Top+146,area.Bottom-210);
        orb.MouseLeftButtonDown+=delegate{
            if(pressed)return;
            origin=Cursor();anchor=new Point(orb.Left,orb.Top);
            pressed=true;dragged=expanded=false;
            menu.Hide();expire.Stop();orb.CaptureMouse();hold.Start();
        };
        orb.MouseMove+=delegate{
            if(!pressed)return;
            if(expanded){Highlight(Hit());return;}
            var delta=Cursor()-origin;
            if(!dragged&&delta.Length<=5)return;
            dragged=true;hold.Stop();HideCard();
            var p=anchor+delta;
            Place(orb,p.X,p.Y,Area(Cursor()),146);PositionStrip();
        };
        orb.MouseLeftButtonUp+=delegate{
            if(!pressed)return;
            pressed=false;hold.Stop();orb.ReleaseMouseCapture();
            if(dragged)return;
            if(expanded){
                int hit=Hit();
                if(hit>=0)Choose(hit);
                else if((Cursor()-origin).Length>30)menu.Hide();
                else expire.Start();
            }else Tap();
        };
        orb.LostMouseCapture+=delegate{pressed=false;hold.Stop();};

        var ctx=new ContextMenu();
        Action<string,Action> add=(label,fn)=>{var item=new MenuItem{Header=label};item.Click+=delegate{fn();};ctx.Items.Add(item);};
        add("我的采集",()=>Open(state.phase=="review"?"review":"home"));
        add("打开已保存的采集",delegate{
            if(state.phase!="idle"){Tap();return;}
            var picker=new Microsoft.Win32.OpenFileDialog();
            picker.InitialDirectory=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Freecall","captures");
            picker.Filter="Freecall 记录|*.json";
            if(picker.ShowDialog(orb)==true){Open("home");Send(new{op="load",file=picker.FileName});}
        });
        add("AI 咨询",()=>Open("consult"));
        add("连接与设置",()=>Open("settings"));
        add("打开记录目录",()=>Process.Start("explorer.exe","\""+Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Freecall","captures")+"\""));
        add("退出 Freecall",Quit);
        orb.ContextMenu=ctx;
        orb.ShowInTaskbar=true;
        orb.PreviewKeyDown+=(s,e)=>{if(e.Key==Key.Space||e.Key==Key.Enter)Tap();};
        orb.Show();
        menu.Owner=orb;card.Owner=orb;strip.Owner=orb;
        Mark();StartHost();
    }
    Matrix Scale(){return PresentationSource.FromVisual(orb).CompositionTarget.TransformFromDevice;}
    Point Cursor(){var p=Forms.Cursor.Position;return Scale().Transform(new Point(p.X,p.Y));}
    Rect Area(Point position){
        var m=Scale();var inv=m;inv.Invert();var p=inv.Transform(position);
        var r=Forms.Screen.FromPoint(new System.Drawing.Point((int)p.X,(int)p.Y)).WorkingArea;
        return new Rect(m.Transform(new Point(r.Left,r.Top)),m.Transform(new Point(r.Right,r.Bottom)));
    }
    static void Place(Window w,double x,double y,Rect area,double inset){
        w.Left=Math.Max(area.Left,Math.Min(x,area.Right-w.Width));
        w.Top=Math.Max(area.Top+inset,Math.Min(y,area.Bottom-w.Height));
    }

    Rect AreaHere(){return Area(new Point(orb.Left+29,orb.Top+29));}
    void Mark(){
        var dot=Part<System.Windows.Shapes.Ellipse>(orb,"dot");
        dot.Fill=Ink(state.task.attention?"#FFCC79":state.phase=="idle"&&state.task.id==null?"#82989D":"#80EAD3");
        ((Grid)orb.Content).ToolTip="Freecall  ·  长按切换  ·  右键设置\n"+state.notice+
            (state.task.id==null?"":"\nAI 咨询 · "+state.task.state);
    }
    void Highlight(int hit){
        for(int i=0;i<2;i++){
            rows[i].Background=Ink(hit==i?"#40605F":mode==i?"#243D43":"#12222B");
        }
    }
    int Hit(){
        var p=Cursor();
        if(p.X<menu.Left||p.X>menu.Left+menu.Width||p.Y<menu.Top+6||p.Y>=menu.Top+106)return -1;
        return (int)((p.Y-menu.Top-6)/50);
    }
    void HideCard(){page="";card.Hide();}
    void OpenMenu(){
        HideCard();expire.Stop();Highlight(-1);
        Place(menu,orb.Left+29-menu.Width/2,orb.Top-menu.Height-6,AreaHere(),0);
        menu.Show();
    }
    void Choose(int index){
        expire.Stop();menu.Hide();
        if(state.phase=="review"){Open("review");return;}
        if(state.phase!="idle")return;
        mode=index;HideCard();
        Send(new{op=index==0?"single":"multi"});
    }
    void Tap(){
        if(card.IsVisible){HideCard();return;}
        if(state.task.attention){Open("consult");return;}
        if(state.phase=="review"){Open("review");return;}
        if(state.phase=="record"||state.phase=="pick"){Send(new{op="stop"});return;}
        if(state.task.id!=null){Open("consult");return;}
        OpenMenu();expire.Start();
    }
    void PositionStrip(){
        var a=AreaHere();
        Place(strip,a.Left+(a.Width-strip.Width)/2,a.Bottom-strip.Height-22,a,0);
    }
    void Update(State next){
        string prev=state.phase;
        state=next;
        Mark();
        if(new[]{"pick","record","closing","starting"}.Contains(next.phase)){
            PositionStrip();
            var label=Part<TextBlock>(strip,"count");
            label.Text=next.phase=="record"?"已录 "+next.rows.Length+" 步 · 仅网页":next.notice;
            label.ToolTip=next.notice;label.TextTrimming=TextTrimming.CharacterEllipsis;
            Part<Button>(strip,"stop").Visibility=ShowIf(next.phase=="record");
            strip.Show();
        }else strip.Hide();
        if(next.phase=="review"&&prev!="review"){
            T("purpose").Text=next.purpose??"";
            if(page!="consult"){Open("review");return;}
        }
        if(next.phase=="idle"&&(prev=="starting"||prev=="closing")){Open("home");return;}
        if(next.phase=="idle"&&page=="review")HideCard();
        if(card.IsVisible)Render();
    }
    void Open(string target){
        menu.Hide();page=target;
        if(page=="settings"){
            T("port").Text=state.port.ToString();
            T("project").Text=state.project;
        }
        card.Height=target=="home"?202:416;
        Render();
        var a=AreaHere();var x=orb.Left-card.Width-10;
        Place(card,x<a.Left?orb.Left+68:x,orb.Top+58-card.Height,a,0);
        card.Show();card.Activate();
    }
    void Decide(string op){
        var t=state.task;
        B("confirm").IsEnabled=false;
        Send(new{op,id=t.id,revision=t.revision});
    }
    void Render(){
        foreach(string part in new[]{"review","settings","consult"})
            Part<StackPanel>(card,part).Visibility=ShowIf(page==part);
        B("start").Visibility=ShowIf(page=="home");
        L("note").Text=state.notice;
        L("title").Text="Freecall";
        if(page=="review"){
            L("title").Text="检查采集   ·   "+state.rows.Length;
            if(!Steps.Items.Cast<string>().SequenceEqual(state.rows)){
                Steps.ItemsSource=state.rows;Steps.SelectedIndex=0;
            }
            if(!Agents.Items.Cast<string>().SequenceEqual(state.agents)){
                var old=Agents.SelectedItem;
                Agents.ItemsSource=state.agents;
                if(old!=null)Agents.SelectedItem=old;
                if(state.agents.Length==1)Agents.SelectedIndex=0;
            }
            B("share").IsEnabled=Agents.SelectedIndex>=0;
            Agents.ToolTip="只交给选中的连接。尚无连接时可先保存本机。";
            if(state.agents.Length==0&&state.notice.StartsWith("请检查全部"))L("note").Text="检查记录并填写用途。当前没有 Agent 连接，可先保存到本机。";
        }else if(page=="settings"){
            L("title").Text="连接与设置";
            L("clients").Text=state.agents.Length==0?"还没有 Agent 连接。可复制配置接入 MCP。":"已连接   "+String.Join("、",state.agents);
        }else if(page=="consult"){
            var j=state.task;
            L("title").Text="AI 咨询   ·   "+(j.provider??"").ToUpperInvariant();
            L("note").Text=j.id==null?"等待 Agent 发起咨询。":j.agent+"  ·  "+j.message;
            L("note").ToolTip=L("note").Text;
            T("question").Text=j.text??"";
            B("deny").Visibility=ShowIf(j.attention);
            B("confirm").Visibility=ShowIf(j.state=="review"||j.state=="setup_required");
            B("confirm").IsEnabled=true;
            B("confirm").Content=j.state=="review"?"确认发送":j.action=="install_component"?"安装组件":
                j.action=="bind"?"绑定本机服务":j.action=="start_backend"?"启动后端":"重新检测";
        }
    }
    [STAThread] public static void Main(){
        bool first;
        using(var gate=new Mutex(true,@"Local\Freecall.Mouse.04",out first)){
            if(!first){MessageBox.Show("Freecall 已在运行。请查看桌面悬浮图标。","Freecall");return;}
            try{
                var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
                new FreecallMouse();
                app.Run();
            }catch(Exception e){MessageBox.Show("无法运行，请完整解压程序包。\n"+e.Message,"Freecall");}
        }
    }
}
