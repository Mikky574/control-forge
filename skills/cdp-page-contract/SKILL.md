---
name: cdp-page-contract
description: 为已标注网页控件维护最小且可验证的定位约定：业务含义、唯一locator、输入来源与结果判据。用于前端定位歧义和复用，浏览器连接及执行协议由独立CDP技能负责。
---

# 最小页面约定

页面约定回答“哪个控件、做什么、需要什么、怎样证明完成”。从轻量学习入口和当前 `inspect` 结果开始；缺少原始定位证据时再按对应 `captureId` 读取包内记录。不要为一个确定按钮复制整页 DOM。

## 一个控件保留什么

- `captureId` 与人的用途；手写名称不是 AX 名称。
- 一个经过实时验证的主 locator；只有实测需要才留备用。候选尚未验证时明确标记。
- 必要的父区域或业务键、输入参数来源、前置条件和可观察结果。页面就绪标志仅在影响使用时保留。

优先实际存在的稳定 id、业务属性、role/可访问名称。限定“订单号对应行中的详情”比全页同名按钮更可靠。动作前要求唯一、可见且可用；零匹配检查路由/加载/筛选，多匹配补父区域或业务键，不用第一项、行号或坐标代替身份。重渲染后重新定位，不保留旧 NodeId/ElementHandle。人标注外层 div 时也要确认实际事件入口和预期结果。

## 与执行、学习分工

实际连接与 `ensure-page/inspect/act/read-page` 用[独立 CDP 技能](../cdp-browser-runtime/SKILL.md)。采集器运行器只覆盖普通主 frame DOM；未支持 iframe/Shadow DOM/Canvas 内部对象时明确说明，不在约定中冒充可执行。role locator 是定位语义，不是 CSS selector 或 CDP 原生命令。

`act` 通过当前包的 `captureId` 使用原定位证据；单独修改学习约定不能改变原包或运行器行为。新增定位需在实际页面核对，必要时由采集器重新标注导出。

学习流程用[学习验证技能](../cdp-learn-and-verify/SKILL.md)。默认排列不代表流程；仅 `sequence.ordered=true` 为用户声明先后，原 `executionValidated=false` 保留未实测含义。新策略按用途推断动作，旧学习包无策略仍守原 `allowedActions`；`context-only` 或无意图旧包只接收。

成功依据预期页面结果，不以已连接、已定位或点击已派发代替。真实写入测试用沙箱、预览或虚构数据；动作未知先检查，不自动重发。只更新本轮学习结论，旧采集、旧包、旧会话不改写。

## 按需参考

- 需要约定结构示例：读[页面约定示例](references/page-contract.example.json)，只选任务需要的字段；它是本工具的教学格式，不是运行器 schema。
- 缺少既有运行器、确需手工配置专用 Chrome 或核对已有 Playwright 工具时：读[连接参考](references/connect-and-inspect.md)，其中示例地址和业务数据均为虚构；不要因阅读技能安装另一套环境。
