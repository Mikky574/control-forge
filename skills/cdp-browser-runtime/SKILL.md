---
name: cdp-browser-runtime
description: 使用项目本地运行器复现旧页面包，或按明确要求完成结构化验收。
---

# 页面包的结构化验收

本技能用于历史 `frontend-then-backend-v1`、`frontend-then-backend-v2` 任务或明确要求的结构化验收。`light-explore-v1` 和 `light-explore-v2` 交接直接引用原生 CDP 探索 Skill。

项目初次准备时读取采集器为该项目生成的 `.capture-kit/cdp-browser-runtime/SKILL.md`，以后复用同目录下的 `scripts/run-job.ps1`。采集器写入脚本旁的 `scripts/runtime.local.json`，保存 `schemaVersion: 1` 和本机可信的 `command` 参数数组。脚本自行读这份绑定。收到绑定缺失或无效的提示时，请通过采集器重新导出或复制本页交接。

这是项目资料目录内的可复用 Skill；随程序交付的模板位于仓库 `skills/`。当前流程直接使用项目副本。安装到 Agent 用户目录是另外的显式操作。每个任务的轻量入口只需给 `bundleRef`、可安全复用的 `start.url` 和业务信息。运行器从完整页面包读取端点、页签和原网址校验信息。

## 一次调用

1. 将 `bundleRef` 相对轻量入口所在目录解析为绝对 `bundlePath`。在本包 `learning/` 写独立的请求 JSON。以下为预检示例，使用本包的实际绝对路径与控件编号。

   ```json
   { "schemaVersion": 1, "bundlePath": "C:/example/page-bundle.json", "operation": "preflight", "captureIds": ["cap-order"] }
   ```
2. 用实际项目 Skill 目录下的脚本传入请求与结果的两个绝对路径。普通调用等进程结束再读结构化结果。独立网络监听等就绪后执行对应的一次页面动作，再收结果。

   ```powershell
   & 'C:\Example\Project\.capture-kit\cdp-browser-runtime\scripts\run-job.ps1' `
     -JobPath 'C:\Example\Project\page-bundles\page-example\learning\request-001.json' `
     -OutputPath 'C:\Example\Project\page-bundles\page-example\learning\result-001.json'
   ```

3. 按本轮验收目标执行到对应证据。只验入口用 `ensure-page`；验控件时用 `preflight` 和明确的 `captureIds`。后续请求带上次结果的 `page.urlSha256` 为 `expectedUrlHash`，范围仍限原包的 origin/path。搜索或翻页后使用本轮动作回读，必要时再只读核对新状态，见[页面状态变化](../cdp-learn-and-verify/references/page-state.md)。

`captureId` 关联已标注控件，`targetId` 选择真实页签，locator 才定位 DOM；本地路径与交接请求号不能互换使用。人的名称不一定是真实 AX 名称。单个控件动作只需引用 `captureId`，不重复抄 DOM、全部候选定位和说明。

已通过预检的同址只读动作需要核对相关请求时，新版项目运行器支持在同一次 `act` 增加 `observeNetwork: true` 与 `readback.containsText`。前端回读成功才返回该动作的简要网络证据，详见[操作协议](references/jobs.md#操作类型)。

已标注样本的说明涉及同类项时，可在原包当前页用 `discover-controls` 加 `captureId`、`regionSelector` 做[只读样本探索](references/jobs.md#从一个样本探索同类)。它返回候选，不新增采集卡、不派发点击，也不让 `act` 改用未标注的locator。

需要当前步骤的特殊参数、失败分支或 v1 历史入口时再查[任务协议](references/jobs.md)。浏览器管理的 `--cli` 和 `--picker-request` 按已保存配置工作，当前任务的控件执行用项目 Skill 入口。

## 执行边界

- `taskIntent.mode` 为 `learn-and-verify` 才按包执行学习；`context-only` 与无意图旧包只接收资料。新 `actionPolicy=infer-from-purpose` 根据用途、实际 DOM 与当前任务选择动作；旧学习包没有策略时保留 `allowedActions`，未知策略停止。单个 job 不能改策略。
- 动作前要求精确页签和路由、唯一目标、可见且可用；定位歧义不能取第一项或猜坐标。当前运行器覆盖普通主 frame DOM。
- 每个新动作使用独立 job；原 job 完成后的 `duplicate` 是旧回执。结果 `unknown` 或可能已派发时先只读核对，不能改文件名重发。`completed` 只证明一次工具调用完成，业务成功还需预期结果。
- 普通只读学习可恢复缺失页签；动作仍需已有、通过原校验的页签。研究页签用独立 `researchId`，见[协议](references/jobs.md#研究页签)，保留原页。
- 起始网址按包内原始指纹核对，搜索问题与业务查询值不能从脱敏 URL 推测。网址身份通过后，动态结果仍须用本轮可见证据确认。
- 可能更改真实记录的测试转到已有沙箱、预览或虚构本地页面；用户明确要求的真实操作按该任务范围执行。报告分别标明真实页面和隔离结果。

## 按需要扩展读取

- 需要唯一 locator、业务键与前后条件：读[页面约定技能](../cdp-page-contract/SKILL.md)。
- 需要从操作关联接口：先完成对应前端步骤的学习，再读[接口探索](../cdp-learn-and-verify/references/learn-network.md)。
- 需要学习与修正的记录方式：读[学习验证技能](../cdp-learn-and-verify/SKILL.md)。执行层不重新生成一套学习资料。
