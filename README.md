# ControlForge 控件采集器

在自己已登录的 Chrome 里标注控件用途，交给 ZCode 在选中的页签做原生 CDP 探索。Alt＋右键手动标注，左键照常操作网页并自动记录 JEV 匹配草稿。Alt＋滚轮或 Alt＋↑/↓ 可切换手动标注的内外层。

**当前正式版本为 v1.1.1。** 提供含便携 Chromium 的 Windows 整包与不含浏览器的 Windows 便携包，两者均包含 EXE、源码与技能。[更新说明](docs/releases/v1.1.1.md)

## 仓库结构

| 位置 | 内容 |
| --- | --- |
| `app.py`、`scripts/build.py` | 源码启动和 Windows EXE 构建入口 |
| `control_forge/` | 应用与共享模块。浏览器、Windows 控件采集、ZCode 接入分别放在 `browser/`、`desktop/`、`zcode/` |
| `assets/`、`skills/`、`zcode-extension/` | 图标、配套技能和桌面扩展 |
| [Freecall 独立桌面版](docs/freecall-desktop.md) | 长按选择控件标注、网页录制。通过 MCP 交给指定 Agent，支持独立的 GPT 和 Gemini 咨询适配器 |
| [微信只读实验](docs/freecall.md) | 原有可选 ZCode 控件诊断插件，和 Freecall 独立桌面版分别安装 |
| `tests/`、`examples/` | 回归测试和示例 |
| `scripts/`、`docs/` | 构建辅助脚本和使用文档。[历史发行资料](docs/archive/releases/) |
| `dist/`、`_build/`、`.local/` | 本机成品、构建缓存和源码运行时资料 |

## Windows x64 下载与初始化

- [含浏览器整包](https://github.com/Mikky574/control-forge/releases/download/v1.1.1/ControlForge-v1.1.1-full-windows-x64.zip)：解压后直接打开 `ControlForge-v1.1.1.exe`。随包的便携 Chromium 可在系统未安装 Chrome 时使用。
- [不含浏览器便携包](https://github.com/Mikky574/control-forge/releases/download/v1.1.1/ControlForge-v1.1.1-windows-x64.zip)：软件、完整源码、技能与连接桥齐全。有系统 Chrome 时即可使用；缺少浏览器可运行 `Prepare-Chrome.cmd` 从 Google 官方下载 Chrome for Testing。
- [单独 EXE](https://github.com/Mikky574/control-forge/releases/download/v1.1.1/ControlForge-v1.1.1.exe)：已有环境时可单独更新程序。

解压后可打开 `Deployment-Guide.html`，也可让 Agent 阅读同目录的 `SKILL.md` 帮助初始化。

## 第一次怎样接入

1. 设置中点“安装连接桥”，只安装随包“网页能力学习”插件；不会安装/升级ZCode或代你授权。
2. 首次到ZCode按 `Ctrl+K` 打开命令中心执行“重新加载扩展”一次，无需重启App；再点“连接并授权”，在ZCode原生界面批准会话写入/完全访问。日常不重复安装、重载或重启。
3. 连接成功后，扩展会报告自己的固定学习项目。资料可选Documents等长期目录，也可点“使用 ZCode 学习空间”统一放置；旧资料不自动搬迁。
4. 设置“ZCode 桌面与模型”中点“刷新模型”，选择服务商/本会话模型，或保留“跟随后端当前模型”；最后“保存并完成”。只保存路径与选择，不保存Key/token、不改全局模型。
5. 点悬浮球打开侧边面板。在「设置 → 学习工作区」填写本机 CDP 地址（默认 http://127.0.0.1:9222），点「检测 CDP 连接」验证连接并查看普通网页数量。若浏览器未启动，点「打开或复用 Chrome」。保存并完成后，选择 CDP 并点「开始采集」。可直接在 Chrome 浏览、切页签或开新页，左键交互由 JEV 记录，Alt＋右键可补充标注。开着采集时可独立关高亮。Win 模式悬停拾取桌面控件。停止后可切换采集模式。「展开标注」查看和编辑记录，提交 ZCode 时把同一次会话的时间线一起交接。
6. 点「提交 ZCode」冻结本次网页采集会话，把点击、页面变化和关联控件卡一起交给 ZCode。它按时间线梳理、复测获准的只读操作，再输出技能与验证记录。历史单页资料仍可单页交接。

缺少浏览器或 CDP 时，见 [Chrome 与 CDP 部署说明](skills/cdp-picker-deploy/references/chrome-cdp.md)。已有可用端点直接复用，没端点可点「启动 Chrome」为专用窗口建立端点。9222 被其他程序占用时，可改用并保存 9223 等空闲本机端口。

在「设置 → 学习工作区 → Chrome 资料目录」可指定专用浏览器数据根。已保存的绝对路径优先。留空时每次按实际程序位置计算，源码用仓库内的 `.local/CDP-Chrome-Profile`，便携版用 EXE 同级的 `CDP-Chrome-Profile`。程序运行位置和学习目录各自独立。移动程序后可在设置选择原专用目录继续使用已有登录，旧资料会保留在原处。网站登录由本人在专用 Chrome 窗口完成。

细致说明：[人用部署图解](docs/deployment.html)。给AI部署：[部署技能](skills/cdp-picker-deploy/SKILL.md)。原生桥能力不足时明确提示，不自动升级桌面、不静默改走CLI或写索引。

## 发送后，到哪里找对话

到 ZCode 的扩展专属项目打开本次任务。本机 4.0.0 的任务列表显示项目名为 `cdp-picker-bridge`。发送受理后，采集器请求 ZCode 打开原生会话；模型运行期间可查看首条消息和进度。

首条可见消息给出控件数量和 `learning-input.json` 的实际位置，与“复制交接说明”的正文一致。轻量入口提供 `cdp.endpoint`、`cdp.targetId`、可安全提供的完整 `start.url`、任务和短控件选择表。ZCode 用本机端点连接精确页签。[原生 CDP 探索 Skill](skills/cdp-light-explore/SKILL.md)

为页面填写的说明会随下一份控件合集一起交接，作为阅读背景。删除控件会移入本地回收区，过去导出的合集和已发送对话保留原来的内容。

采集器持久显示处理中、用时、完成/失败/未知和公开回执。原生已接纳并确认会话后，可点“在 ZCode 查看”打开原对话，不重新发送、不改历史回执。原生会话创建、发送受理、导航回执、GUI实际可见及实时消息同步分别验证；没有回执不显示“已打开”，没有观察不承诺该build实时直播。未知结果保留原会话和操作，不再造会话重发。

原生已接纳且本机处理中回执保存后，可以关闭采集器；任务仍由ZCode继续，只释放本地采集连接，Chrome保留。保持ZCode和Chrome运行；安装中或未接纳发送仍需等待，关闭采集器不是中断任务。

## 一个学习项目，两个可能不同的目录

推荐长期使用一个学习项目和一个资料目录，方便集中管理。“学习工作区”页签中的学习/记录目录就是资料目录；新默认是Documents/CDP-Picker-Learning，已有旧目录会保留，设置可保存下次沿用。扩展的专属原生项目有稳定目录；资料目录可相同，也可独立放置。不同也能交接，任务用绝对路径读取实际context，不能把资料目录当作会话cwd。

资料目录保存captures、page-bundles（每包内learning）、.capture-kit、.handoffs和.logs。原生聊天正文由ZCode管理，不保证全部在资料目录。切换资料目录不搬旧资料；搬程序、搬资料和迁移原生项目/会话是三件事。具体迁移边界见部署说明。

## AI怎样理解控件

新交接默认用 `light-explore-v2`。可在页面说明单列一行「验收范围：定位、动作、接口」。没有范围声明时，从标注意图确定要验证的阶段。ZCode 先公开计划，再按动作组串联本轮验收。`start.url` 保留原问题、查询参数和片段，即使多个页签地址相同也按 `targetId` 连接。采集时的 selector 用作线索，定位以实时页面为准。

历史 `frontend-then-backend-v1`、`frontend-then-backend-v2` 沿用原约定。明确需要可复现验收时，另按[结构化验收 Skill](skills/cdp-browser-runtime/SKILL.md)使用项目运行器，验收证据留在本地。`context-only` 和旧无意图任务只接收资料。

## 用命令管理采集器浏览器

源码版可从终端查看或修改浏览器设置、启动浏览器和列出当前页签。修改使用与浮窗相同的设置文件，已打开的浮窗在未连接网页时，下次点「刷新」或「启动 Chrome」就会读取新值。

```powershell
python app.py --cli config show
python app.py --cli config set --chrome 'C:\Path\To\Chrome\chrome.exe' --profile 'D:\Picker\CDP-Chrome-Profile' --endpoint 'http://127.0.0.1:9224'
python app.py --cli browser start
python app.py --cli browser tabs
```

程序可启动 `python app.py --cli serve`，通过该子进程的标准输入和输出交换 UTF-8 JSON，每行一个请求和回执。无需开 HTTP 端口。方法是 `config.get`、`config.set`、`browser.start` 和 `browser.tabs`。配置更新只接受 `chromeExe`、`chromeProfileDir` 和 `cdpEndpoint`，页签 URL 只返回脱敏后的地址。

`config show` 的 `chromeProfileDir` 为空表示自动选择，`effectiveChromeProfileDir` 是当前计算出来的实际路径。用 `python app.py --cli config set --profile=` 恢复自动模式。

```json
{"id":1,"method":"browser.tabs","params":{}}
```

无控制台的 Windows EXE 可以用 `ControlForge-v1.1.1.exe --picker-request request.json --output result.json` 执行同样的一次请求。回执含 `id` 和 `ok`，成功时返回 `result`，失败时返回 `error`。`browser.start` 在已有 CDP 的端口上会复用实例；切换到不同浏览器或资料目录时给它设置另一个空闲端口。具体窗口状态以回执为准。

## 从采集验证到独立服务

探索时，ZCode 使用原生 CDP 查看实时页签，在采集包里保存最小证据和结论。需要交付独立服务时，由已验证的前端结果及关联接口进入后端交付，准备专用进程、固定 HTTP 接口和调用技能。日常调用从服务库查入口，直接请求 HTTP。[网页学习技能](skills/cdp-learn-and-verify/SKILL.md) · [后端交付技能](skills/cdp-service-delivery/SKILL.md)

本机服务库默认在用户 Documents 下的 `CDP-Service-Library`。每个成品存放到 `services/<id>/<version>/`，从 `registry.json` 查询入口、依赖和调用技能的实际位置。更新要先复测再登记新版本。项目源码的通用入口为 `python service_library.py publish --candidate <服务清单绝对路径>`，可加 `--root` 指定绝对库路径。

本轮用隔离查询样例验证了同一 ZCode 对话从原生 CDP 四轮学习到独立服务的实现、登记和启动。独立进程连续业务调用、参数错误和上游故障恢复均通过。真实站点的登录态刷新和长期稳定性继续按目标站点验收。[验证记录](docs/cdp-picker-validation.md)

## ZCode 的 CLI 兼容诊断

CLI用于首次插件管理安装，独立CLI也保留兼容诊断；默认留空时优先PATH的zcode-cli/zcode，再回退捆绑CLI，也可指定入口。检测实际app-server stdio/session/list，不发模型、不建会话、不改索引。版本只作记录，真实协议决定连通；版本文字未知不单独拒绝。

桌面ZCode.exe的Electron Node方式仅是捆绑CLI兼容入口，独立CLI不需要它。CLI连通和历史索引登记不能代替原生桌面接入、打开对话或实时同步；这条路线的旧验收单独保留在验证记录。

| 版本 | 主要变化 |
|---|---|
| 0.2.3 | 单行/隐藏动作，首轮只接收上下文 |
| 0.3.0 | 保留单行、Chrome和持续反馈，增加实际学习；动作可选，默认桌面捆绑CLI |
| 0.3.1 | 保留学习、隐藏动作，默认原生桌面扩展接入；独立CLI保留诊断兼容 |

技能按职责分开：[部署](skills/cdp-picker-deploy/SKILL.md)、[交接](skills/cdp-picker-handoff/SKILL.md)、[原生 CDP 探索](skills/cdp-light-explore/SKILL.md)、[结构化验收](skills/cdp-browser-runtime/SKILL.md)、[网页探索与按需验收](skills/cdp-learn-and-verify/SKILL.md)。原理见[学习图解](docs/cdp-learning.html)，范围见[当前限制](docs/known-issues.md)。

选中页签主文档和 HTTP(S) iframe 中的普通 DOM 控件支持 Alt+右键标注和 JEV 左键识别。会话包按顺序保留 iframe 控件的标注和外层到内层的定位，复测时逐层核对唯一定位、来源和路径。Excel 功能区标签可按 DOM 状态复测。Canvas 绘制的单元格需要专门的采集方式。Chrome与登录由本人维护。标注、profile、认证、桥token、完整会话和日志留本地，不进Git或发布包。原始证据、旧包和旧会话保留快照。未知动作不自动重发。
