# v1.1.1 连接验证

在 Windows 上运行打包后的 EXE，打开悬浮球设置并检测已运行的 Chrome，确认读取到两个普通网页。另用隔离 Chrome 和本地测试页验证启动采集、记录点击和停止采集。未在真实业务网页执行采集或提交模型任务。

# v1.1.0 正式版验证记录

Windows 上通过 550 项 Python 测试和 25 项 Node.js 测试，另有 2 项符号链接测试因本机权限跳过。已验证打包程序启动、显示悬浮球和点击展开面板。未使用真实业务账号或在线模型进行端到端验收。

# v1.0.0 正式版验证记录

本版采用 `light-explore-v2` 与原生 ZCode 桌面扩展交接，内置 `observe-action.mjs` 统一动作抓包脚本与多页签并行学习状态跟踪。

| 验证层级 | 结果与范围 |
| --- | --- |
| Python 源码回归 | 本次全量运行 539 项，537 项通过、2 项跳过，耗时 159.167 秒，覆盖网页、Windows 桌面与核心模块。 |
| Node / 浏览器脚本回归 | 本次构建 21 项通过，覆盖 `observe-action.mjs` 监听前置与脱敏、原生桥协议、DOM 命中层级、模态焦点、CSP、浮条隐藏与停止 |
| 初始版本记录的 Chrome + ZCode 端到端实测 | 本地隔离模拟搜索页 + 独立无头 Chrome CDP + 本机真实 ZCode（`deepseek-flash`）一轮自动跑通 4/4 步骤（耗时 112.1s）：发出合规 `## 执行计划` → 调用 `observe-action.mjs` 抓出 `GET /api/search?q=...` → 实现无第三方依赖 Python HTTP 后端 → 通过 `service_library.py publish` 登记到服务库 |
| 初始版本记录的独立服务复核 | 从 `%TEMP%` 独立启动登记后的 `antigravity-search 1.0.0`：`GET /health` 返回 200、`GET /search?q=FinalVerify` 返回 200、缺参返回结构化 400、上游断开返回结构化 502 |
| 冻结 EXE 与离线整包 | 本次 `scripts/build.py`、`--package-check`、置顶窗口启动、服务库查询入口及文件式配置入口通过。发布器按对应源码提交校验归档内容与 SHA-256。含浏览器包采用 Chromium `Win_x64` 修订号 `1755475`。 |
| 真实站点边界 | 登录态周期刷新、网站验证码/风控、账号切换及长期运行稳定性仍按目标站点各自验收；iframe / Shadow DOM / Canvas 内部对象不承诺支持 |

原始浏览器资料、个人标注、模型会话、桥 token 与本机日志均保留在本地，不进入 Git 或发布包。
