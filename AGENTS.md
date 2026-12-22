# 维护约定

本仓库包含网页与 Windows 桌面控件采集器。根目录保留启动、构建、服务库和兼容入口。实现位于 `control_forge/`，浏览器、Windows 桌面与 ZCode 接入分别位于 `browser/`、`desktop/`、`zcode/`，使用 `control_forge` 包内导入。不要依赖其他知识库的 `tools/`、HTML 或绝对路径。

- 悬浮球和侧边面板是 CDP 和 Win 共用的采集入口。CDP 开启后监听已配置的专用 Chrome，按实际前台页签与可信用户事件记录网页导航和标注，用户在 Chrome 里自由切页签。Win 显示所有应用。停录后可切换采集模式。展开标注可查看和编辑，ZCode 进度和打开原会话的入口沿用同一面板。设置按需单独打开，旧主窗口仅保留控制器和兼容操作所需的隐藏控件。
- 浮窗按字体尺寸缩放，标注放在可滚动区域。保留采集和高亮的按钮反馈。侧边面板在 Windows 不抢目标应用焦点。
- 发送有独立持久状态区，明确显示准备、处理中与计时/不定进度、完成、已发过、失败、未知以及公开回复回执。进度不伪造百分比或等待；快速去重如实立即显示。同份成功或未知资料在UI缓存中禁发，标注/集合/顺序、任务意图/动作策略或实际连接范围变化才视为新内容；index_failed只补登记。UI缓存不是最终去重保证，后台原有OS工作区锁与内容去重必须保留。“复制交接说明”只复制，不调用模型。
- 启动/复用Chrome后只按指定CDP监听端口的真实owner匹配窗口，读取实际前台状态；系统拒绝激活、未找到窗口或归属不明须明确提示，不激活其他Chrome、不重启共享浏览器，不把端点可达说成窗口已显示。
- 使用本人先登录的固定专用 Google Chrome 与 profile，复用指定 CDP 端点。不要替换为匿名浏览器，不重启共享 Chrome，不导出 Cookie、token 或浏览器资料。
- 系统无 Chrome 时整包可回退到随附的开源桌面 Chromium，保留上游浏览器目录和许可证。源码和普通便携包保留 Google Chrome 准备入口。浏览器全目录与登录资料分开。绑定本机、原端口占用时显式切换并保存。设置持久化可选的回环 `cdpEndpoint`，旧配置缺省 9222。
- 固定验证运行器把 `ensure-page` 写为可复用入口。仅通过原 CDP 端点恢复同一学习包的已知 HTTP(S) 网址，核对实际页面和路由后绑定。已有原页签时按原身份核对。普通只读查询可以恢复缺失页签，动作仍须已有页签且按原校验及防重规则处理。原生 CDP 探索通过已选 `targetId` 读取实时页面，并可在同源合理的状态变化中重新定位。
- 浏览器会话采集覆盖配置端点内 HTTP(S) 顶层页面与 iframe 的普通 DOM。Alt+右键保存手动标注，可信左键按事件保留 JEV 卡片。会话时间线结合前台切换、前台导航、关闭和实际操作证据。iframe 标注逐层保留定位、来源和路径。旧页面包仍只合并同一 origin/path 的主文档标注卡，并保留显式声明顺序的兼容语义。
- 网页悬停显示 Alt+右键时将采集的真实 DOM 边框和层级，可显式切换内外层。预览层不拦截命中，右键按下时确认目标，可处理网站拦截 contextmenu。桌面悬浮球负责启停，无须网页采集控制条。停止时等已接收的标注保存完成，移除采集监听并释放 CDP 连接，保留 Chrome 页签。研究页签以当前学习包和研究编号绑定。不同路由发现候选控件后使用该页的实际标注验证动作。
- Win 拾取按顶层应用归属和实际鼠标命中区域区分网页与桌面。独立浏览器内容区由 CDP 负责。Electron 和 WebView 桌面应用公开的控件走 Win UIA。悬浮球的高亮开关只控制预览边框，Alt＋右键仍可标注。
- 标注框使用原生模态弹层，打开时自动聚焦用途字段，保存、取消或停止后交还原页面焦点。保持网页已有的搜索弹窗状态。包含网页先注册的聚焦监听与原生弹窗两种浏览器回归。
- 本页列表支持行内编辑说明及“⋯”菜单中的删除、上移/下移；移动即启用用户声明次序。编辑界面只提供annotation名称/说明/前置条件/预期结果等，不展示动作勾选；旧allowedActions字段可为兼容保留，人写名称不是AX名称；page/control及定位证据只读。删除只移入本地回收区，旧交接包和已发会话保留快照，不回写或销毁。资料/顺序改动必须随最新包发送并正确参与交接去重。
- 「本页控件」标题旁的「＋」可打开本页说明或进入网页采集；「−」可移除选中控件、经确认清空本页控件或单独移除页面说明。一页按 origin/path 保存一份纯文字说明，供了解用途和条件；有控件时随学习包的 `pageNote` 交接并参与去重。清空只将当前页控件批量移入本地回收区，保留页面说明和既有快照。
- 0.3.1新包使用taskIntent.mode=learn-and-verify、actionPolicy=infer-from-purpose。人说明用途、前置和预期，ZCode 结合实际控件推断动作，先 inspect，再自行准备样本、执行、回读、修复和复测。可能改变真实业务状态的步骤转到沙箱、预览或本地虚构页面。报告分别记真实页面与隔离测试结果。旧 allowedActions 仅保留兼容语义，已明确要求的真实业务操作仍按具体任务执行。
- 旧包无taskIntent或context-only仍只接收资料；旧learn-and-verify包没有actionPolicy时仍按原allowedActions约定。新推断策略只作用于显式新包，不静默升级旧包；意图、策略和连接范围必须进入后台与UI去重身份，不能误命中旧确认回执。交接请求号仅留内部日志/协议 inputId，不拼进给人看的任务正文，不解释成网页DOM id、targetId或ZCode会话ID。
- 发送给 ZCode 后，任务必须出现在用户指定的可见对话中并能继续。后台 CLI 的独立会话、命令结束或产物存在不能替代该验收；核实实际接入能力，不虚构产品命令或界面行为。
- 技能以本仓库 `skills/` 中的文件交付，不自动安装进 Agent 用户目录或修改默认模型。采集器准备工作区的 CDP Skill 副本和可信本机运行绑定；单轮轻量交接只引用该 Skill，由启动脚本读取绑定并交给运行器，不从任务资料选择要执行的程序。
- 自由探索与独立服务按 `skills/cdp-service-delivery/SKILL.md` 衔接。探索证据留原包，用户明确要求收敛后才构建独立候选。成品含启动入口、依赖、HTTP 契约和调用 Skill，按绝对服务库 `services/<id>/<version>/` 登记。登记保留旧版本，无自动启动或全局技能安装。调用方从 `registry.json` 找成品入口。服务行为或页面出错时按证据回到探索，复测后发布新版本。
- 新学习包默认使用light-explore-v2。learning-input.json交接本轮目标、taskIntent.aspects验收范围、精简控件索引、安全的原始起始地址、选中CDP端点与targetId及原生探索Skill。页面说明可单列「验收范围」，缺省按用户的控件标注意图推断。autoLinkStages在同一轮串联所选阶段，按业务动作组关联前端结果、请求和身份依赖。单控件最多留一个候选，定位按实时页面判断。起始地址含原业务查询和片段；无法完整保存时使用live-tab-only。只记录当前结论和新增证据引用。计划及验收范围参与UI与后台去重；v1和固定验证的旧流程保留原语义。
- 不提交 `.local/`、profile、captures、页面包、日志、模型认证、私钥、Cookie、token、EXE 或构建环境。示例使用虚构数据。
- 默认“桌面接入”用随包“网页能力学习”扩展连接Extension Host，由App owner创建/发送/打开/等待原生会话并广播消息，不直写索引，不让独立CLI冒充GUI。首次sessions.write/sessions.fullAccess必须由用户在ZCode原生界面批准；不代点、不绕过。按能力检查，不按版本号白名单，不自动升级/降级；桥未就绪明确失败。
- 扩展health返回稳定native workspace（ctx.extension.dataPath/workspace）。资料目录可独立放Documents，也可“使用 ZCode 学习空间”对齐；不同则prompt绝对引用context，不能把资料目录当项目cwd。资料内captures、包内learning、.handoffs与原生SID/operation关联，原生聊天存储仍由ZCode管理。推荐固定集中管理，移动程序、资料和原生项目分别处理，不复制数据库或改路径冒充迁移。
- 模型目录来自同一ctx.models.list，不临时建session读目录；每次native发送输入传所选精确modelID，属于会话请求覆盖，不改全局provider/模型/凭据。配置只持久非秘密选择。桥发现文件只由本地连接器读取，token不进prompt、文档、日志、部署记录或Git。
- 本机配置位于%LOCALAPPDATA%/CDP-Control-Picker/settings.json，只存路径（含独立chromeProfileDir）和modelSelection{providerId,modelId}或null；坏配置不自动覆盖，须设置“保存并完成”明确确认。chromeProfileDir 有已保存的绝对目录时优先使用，留空或缺失时按当前程序位置计算，源码用仓库 .local/CDP-Chrome-Profile，冻结EXE用同级 CDP-Chrome-Profile。打开、保存和移动程序不复制或搬移旧资料，不强制切换Default子profile，复用CDP不冒称实际资料身份已核对。资料目录优先当前--workspace、已保存、已有旧目录，最后Documents/CDP-Picker-Learning；“使用 ZCode 学习空间”只显式切换到health目录，不搬旧资料/profile。默认“跟随后端当前模型”，目录只从真实Composer catalog取。
- 原生createSession创建并单次首发，返回真实SID/operation立即持久native-processing，再openSession并wait精确operation；处理中/完成/失败持续保留。会话创建、受理、导航回执、GUI可见与实时广播各自核实，不凭记录已写承诺直播。unknown保留SID/operation查询，不造新会话重发，不用别轮消息代替本轮结果；模型完成但导航未确认仍明确失败，重复只回原回执，不重新首发或擅自重新打开。
- 部署任务读`skills/cdp-picker-deploy/SKILL.md`与其desktop-connection参考；给人看`docs/deployment.html`。首次设置“安装连接桥”后须在ZCode命令中心“重新加载扩展”一次，再“连接并授权”；不重启App、不代原生授权，日常不重复。外部CLI文件变更不被GUI自动监听，不承诺首次零App配置。下载与依赖核对官方来源及对应commit；不把截图占位伪装真实验收。
- 独立CLI/app-server stdio、旧索引适配仅保留兼容诊断/历史。CLI留空优先PATH zcode-cli/zcode，再回退捆绑CLI；安全解析shell=False，仅捆绑入口用Electron Node。版本用于记录，--version不识别仍实际检查协议/session/list；不保存异常原始stdout/stderr。该诊断不发模型/建会话/写索引，不能代替原生桌面直播。
- 仅显式CLI/index兼容路线使用CDP_PICKER_DESKTOP_EXE、CDP_PICKER_DESKTOP_INDEX、CDP_PICKER_CLI_DATABASE等当前进程覆盖，最后一项只供核对不改变CLI写库。按必要字段/约束和真实身份检查，写前备份；只改本工具ownership对应记录，不影响外来任务。默认原生路线不要求用户配置索引路径。
- 用户保留本工具任务的完全访问授权，模式不扩大业务范围；不改其他项目、Plaza角色或全局模型/认证。恢复保留真实SID与原生项目身份，不新建会话冒充续聊。
- 源码修改先运行相关纯单元测试与语法检查。GUI、浏览器、冻结 EXE 与模型实测分别报告；自动审批拒绝后不得换入口绕过。新学习链路可在虚构的隔离本地页面进行运行器及后台模型验收，不把本地演示当作用户真实业务已通过；不重启共享Chrome、不擅自测试生产业务写入。
- 构建使用 `scripts/build.py`，打包图标、采集与任务JS、skills/中配套技能（含独立CDP执行与分阶段学习）及无GUI CDP任务入口；采集器自身无需用户另装运行环境，外部CLI依所选发行形态准备。源码与图标入 Git，二进制和便携包进入明确授权的发布流程；不把旧仓发布误报为新仓新版已验证。
