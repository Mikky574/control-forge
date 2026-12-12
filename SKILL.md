---
name: control-forge
description: CDP 控件采集器项目总入口技能。按当前任务自动路由到新环境部署、控件交接、原生 CDP 探索抓包（light-explore-v2）或独立 HTTP 后端服务交付。
---

# CDP 控件采集器 — 总入口技能

本文件是整个项目的统一入口。收到用户请求后，先判断当前处于哪一个阶段，再**按需读取对应的子技能**并执行（不要一次性把所有子技能全读完）。

## 按任务路由到子技能

| 用户意图 / 当前阶段 | 读取的子技能（相对本目录） | 核心产出 |
| --- | --- | --- |
| **1. 新环境部署 / 初始化 / 连接排错**<br>（无 Chrome、端口占用、ZCode 桥接/授权、模型目录检查） | [skills/cdp-picker-deploy/SKILL.md](skills/cdp-picker-deploy/SKILL.md) | 准备便携 Chrome 或现有 CDP、安装/重载扩展、完成原生授权与 `--desktop-check` 验收 |
| **2. 控件标注与交接协议**<br>（页面包格式、`taskIntent`、`sequence`、原生桌面交接） | [skills/cdp-picker-handoff/SKILL.md](skills/cdp-picker-handoff/SKILL.md) | 理解标注上下文、区分 `learn-and-verify` 与 `context-only` |
| **3. 原生 CDP 探索前端与后台接口（默认主路线）**<br>（收到 `learning-input.json`，需列计划、实测搜索/点击、抓包分析接口与身份依赖） | [skills/cdp-light-explore/SKILL.md](skills/cdp-light-explore/SKILL.md) | 先发 `## 执行计划` 4 列表格并立即执行；用 `read-selected-tab.mjs` 与 `observe-action.mjs` 产出实测动作与接口证据 |
| **4. 交付独立稳定的 HTTP 后端服务**<br>（探索通过后，要求封装独立服务、登记服务库并启动验收） | [skills/cdp-service-delivery/SKILL.md](skills/cdp-service-delivery/SKILL.md)<br>（配合 [skills/cdp-light-explore/references/end-to-end.md](skills/cdp-light-explore/references/end-to-end.md)） | 独立后端（`/health` + 业务接口 + 结构化错误）、`service.json`、调用 `SKILL.md`、`service_library.py publish` 登记与实测 |
| **5. 结构化复现验收 / 旧版兼容**<br>（`frontend-then-backend-v1/v2` 或固定页面契约） | [skills/cdp-learn-and-verify/SKILL.md](skills/cdp-learn-and-verify/SKILL.md) · [skills/cdp-browser-runtime/SKILL.md](skills/cdp-browser-runtime/SKILL.md) · [skills/cdp-page-contract/SKILL.md](skills/cdp-page-contract/SKILL.md) | 按旧协议或可复现运行器执行 |

---

## 目录速查与组件直链（v1.0.0）

- **各独立发布包直链（供新环境按需下载）**：
  - **完整离线整合包**（Chrome + EXE + 源码 + 全套 Skills + ZCode 桥）：
    https://github.com/Mikky574/control-forge/releases/download/v1.0.0/CDP-Control-Picker-v1.0.0-full-windows-x64.zip
  - **独立采集器软件本体 EXE**：
    https://github.com/Mikky574/control-forge/releases/download/v1.0.0/CDP-Control-Picker-v1.0.0.exe
  - **独立 Chrome 浏览器包**（Windows x64 Chrome for Testing Stable `158.0.8127.107`，解压到 `optional-dependencies/chrome-win64/`）：
    https://github.com/Mikky574/control-forge/releases/download/v1.0.0/chrome-win64-158.0.8127.107.zip
  - **轻量开发/技能包**（不含 Chrome 与 EXE，含 `SKILL.md`、`skills/`、`source/`、`ZCode-Bridge/`、`Prepare-Chrome.cmd`）：
    https://github.com/Mikky574/control-forge/releases/download/v1.0.0/CDP-Control-Picker-v1.0.0-lite-kit.zip
- **本地目录结构**：
  - `SKILL.md`：本入口文件
  - `CDP-Control-Picker-v1.0.0.exe`：Windows 桌面采集器主程序（支持多页签并行学习与切回实时状态恢复；若使用轻量包缺失本体，先双击或运行 `Download-Picker-EXE.bat` 自动下载）
  - `Download-Picker-EXE.bat`：轻量包专用，一键从发布直链自动下载 `CDP-Control-Picker-v1.0.0.exe` 到当前目录
  - `Download-Chrome.bat`：轻量包专用，一键下载独立 `chrome-win64-158.0.8127.107.zip` 并解压到 `optional-dependencies/chrome-win64/`
  - `Prepare-Chrome.cmd`：已有 EXE 时也可通过它自动从 Google 官方源下载校验便携版 Chrome for Testing 到 `optional-dependencies/chrome-win64/`
  - `ZCode-Bridge/`：ZCode 原生桌面扩展插件（首次在 ZCode 按 `Ctrl+K` 执行“重新加载扩展”一次）
  - `skills/`：全部子技能与原生 CDP 脚本（含 `skills/cdp-light-explore/scripts/observe-action.mjs`）
  - `source/`：完整项目源码（可直接 `python app.py` 或执行 `python service_library.py publish ...`）
- **纯源码目录**：上述 `source/` 中的内容位于根目录，`skills/` 同级存在。

---

## 全局硬规则（所有阶段通用）

1. **绝不绕过原生授权**：ZCode 的 `sessions.write` / `sessions.fullAccess` 必须由用户在 ZCode 原生界面亲自批准，禁止代点或改写私有索引冒充接入。
2. **凭据与个人资料留本地**：Cookie、Authorization、token、Chrome profile、个人标注与日志不得写入 Git、发布包、公开回执或服务候选包。
3. **只报告实测证据**：未抓到的接口、未验证的参数/身份依赖一律标为「未知」，禁止编造 URL、响应字段或成功结论。
4. **不干扰共享环境**：不重启用户日常 Chrome，不擅自在生产站点执行真实写入测试（写操作须用隔离/沙箱环境或先获明确确认）。
