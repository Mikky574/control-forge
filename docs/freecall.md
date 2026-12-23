# Freecall 微信观察

Freecall 是可独立运行的 ZCode 插件。它从 Windows 微信的 UI Automation 控件树获取状态，模型不需要视觉能力。观察期间不截屏、不输入、不发送。插件 ID 沿用 `wechat-study@wechat-study-local`。

## 安装和使用

Windows x64、桌面微信、ZCode Desktop、Node.js 22 或更高版本。源码安装还需要 Python 3.11+ 和 Windows .NET Framework 4.x 编译器。插件不依赖常驻的 ControlForge 进程。

1. 在仓库根目录运行 `py -3.11 scripts/install_freecall.py`。可用 `--cli` 指定 ZCode.exe。另一种方式是本次集成版 ControlForge 的「悬浮球 → Win → 微信观察 → 安装或更新 ZCode 插件」。旧版 v1.1.1 下载包没有这个入口。
2. 在 ZCode 按 Ctrl+K 执行「重新加载扩展」。打开微信主窗口并选择一个对话。在 ZCode 对话输入栏点击 **Freecall**。
3. 点击「读取一次」检查会话和气泡数量、输入框及发送按钮。选择「观察 90 秒」查看变化，可提前停止。关闭侧栏不等于停止，计时到期自动结束。
4. 对话中可输入“请用 wechat-study 检查微信输入框和发送按钮，只报告结构”。工具未出现时新建对话。MCP 的 `wx_structure` 读取一次，`wx_changes` 观察 12 秒。
5. 要测试边生成边读，在已有对话中展开侧栏底部说明，点击「开启流式读取」，按 ZCode 提示授权读取会话，再于 90 秒内提问。选择「停止流式读取」即可中止。切换对话可能自动结束。此功能和无需模型的本地观察分开启动。

不需要在插件里填写第二份 ZCode 密钥。卸载时在 ZCode 插件管理中卸载 wechat-study，按需移除本地市场 wechat-study-local。首次安装会在本机应用数据目录下创建独立的插件副本。

## 结构与数据流

- [微信读取器](../zcode-extension/freecall/wechat-study/Observer.cs) 只接受一个可识别的微信窗口。它订阅控件结构和名称变化，同时约每 1.4 秒复查。对话切换、可见会话变化和末尾新增候选分别报告。历史尾部与新列表开头存在重叠且聊天标识未变时才推断追加。滚动、重复文本、撤回、控件复用都可能影响结果。没有完整历史，也不能凭列表变化确认收到对方发来的新消息。
- [ZCode 扩展](../zcode-extension/freecall/wechat-study/extension.js) 由用户开启后每约 120 毫秒检查目标对话最近 16 行。只处理新出现、带本次识别码的助手文本。一次观察只接受一条助手回复。[执行器](../zcode-extension/freecall/wechat-study/engine.mjs) 按完整换行解析、去重，同一回复只允许读取会话、消息、输入框、发送按钮和变化五类信息。流中断、已处理前缀被改写或未知操作会停止解析。
- `wx_stream` 提供识别码与执行回执。只有 `phase=streaming` 表示生成过程中开始读取。宿主只提供最终文本时会在完成后读取。结果通过后续工具调用返回模型，无法修改同一轮正在生成的上下文。
- 聊天和会话文字仅在本地读取器进程内比较。侧栏和工具只返回匿名结构、计数和状态。扩展数据目录中的 `wechat-session.json` 保留最近一次观察码、时间和匿名回执，下次覆盖。MCP 返回值会进入当前模型上下文。不会把聊天原文、微信身份、截图写入仓库。
- [ControlForge Win 入口](../control_forge/desktop/freecall_panel.py) 和 ZCode 共用同一读取器源码。面板独立计时，不会更改 CDP 连接、采集记录或全局模型。构建脚本会编译并打包读取器，无须提交二进制文件。

## 可选命令行

在 `zcode-extension/freecall/wechat-study` 运行 `.\build.cmd` 生成本机 Observer.exe。普通 ZCode 安装流程会单独构建，用户不需要手动做这一步。

| 命令 | 用途 |
| --- | --- |
| `node cli.mjs inspect` | 本地读取一次 |
| `node cli.mjs watch 90` | 观察 90 秒 |
| `node cli.mjs demo` | 模拟文字流，实际读取可见的微信窗口 |
| `node cli.mjs jev "检查输入框和发送按钮"` | 用本地 OpenJev 兼容的 Laya 模型排序。设置 WX_JEV_ROOT 指向含运行环境和权重的 zcode-gpt-consult 目录，权重不随仓库分发 |
| `node cli.mjs deepseek "检查输入框"` | 独立 DeepSeek SSE 入口。使用环境变量 DEEPSEEK_API_KEY 和 DEEPSEEK_MODEL。会把用户输入的这条指令交给服务商，不要在指令中填写个人信息 |

## 验证范围

在仓库根目录运行 `py -3.11 -m unittest tests.desktop.test_freecall tests.zcode.test_bridge_setup`、`node --test tests/zcode/test_freecall.mjs` 和 `node zcode-extension/freecall/wechat-study/verify.mjs`。它们无需真实模型。要联测已打开的微信，先在插件源码目录构建读取器，再运行 `node verify.mjs <专用临时目录>`。模拟会话文件仅用于测试，勿指向现有 ZCode 数据目录。

在 Windows 微信 4.2.1.11 和 ZCode 4.1.2.11125 上验证了侧栏、单次读取、启动和停止观察。另用模拟模型行流与真实微信验证了指令未全部生成时已经开始读取。真实模型流式时序、DeepSeek 在线端点和真实新消息到达尚未验收。此前文件传输助手的一次性授权测试使用独立执行器，常规插件没有发送工具。

设计借鉴了 [Freefall](https://github.com/walidboulanouar/freefall) 的逐行执行方式。这里使用文本和系统控件事件，未引入其语音或截屏运行时。
