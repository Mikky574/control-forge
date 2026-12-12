# v1.0.0 正式版验证记录

本版采用 `light-explore-v2` 与原生 ZCode 桌面扩展交接，内置 `observe-action.mjs` 统一动作抓包脚本与多页签并行学习状态跟踪。

| 验证层级 | 结果与范围 |
| --- | --- |
| Python 源码回归 | 全量 `tests/test_*.py` 回归通过（含多页签并行进度恢复、`pageNote` 后台接口意图推断、ZCode 0.18.0 只读 RPC 兼容与高 DPI 布局测试） |
| Node / 浏览器脚本回归 | 19 项通过，覆盖 `observe-action.mjs` 监听前置与脱敏、原生桥协议、DOM 命中层级、模态焦点、CSP、浮条隐藏与停止 |
| 真实 Chrome + ZCode 端到端实测 | 本地隔离模拟搜索页 + 独立无头 Chrome CDP + 本机真实 ZCode（`deepseek-flash`）一轮自动跑通 4/4 步骤（耗时 112.1s）：发出合规 `## 执行计划` → 调用 `observe-action.mjs` 抓出 `GET /api/search?q=...` → 实现无第三方依赖 Python HTTP 后端 → 通过 `service_library.py publish` 登记到服务库 |
| 独立服务复核 | 从 `%TEMP%` 独立启动登记后的 `antigravity-search 1.0.0`：`GET /health` 返回 200、`GET /search?q=FinalVerify` 返回 200、缺参返回结构化 400、上游断开返回结构化 502 |
| 冻结 EXE 与离线整包 | `build.py` 构建与 `--package-check` 通过；`scripts/package_release.py` 产出含官方 Chromium `Win_x64`（修订号 `1762220`）的独立离线部署整包与轻量便携包，全量 SHA-256 校验通过 |
| 真实站点边界 | 登录态周期刷新、网站验证码/风控、账号切换及长期运行稳定性仍按目标站点各自验收；iframe / Shadow DOM / Canvas 内部对象不承诺支持 |

原始浏览器资料、个人标注、模型会话、桥 token 与本机日志均保留在本地，不进入 Git 或发布包。
