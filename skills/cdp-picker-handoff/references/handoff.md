# 交接控件与执行任务意图

先读取消息指定的本地入口并识别 `taskIntent`。`learn-and-verify` 要实际学习验证；`context-only` 或无新意图的旧包只确认收到。

## 读取入口并按模式处理

`light-explore-v2` 的 `learning-input.json` 提供 `start.url`、`cdp.endpoint`、`cdp.targetId` 和整轮验收范围。每项 `controls` 至多给一个 `selector`，用途确有补充时附 `intent`，缺可靠 CSS 时用名称和用途定位。首轮读取 `learning.explorationSkillRef`，在原生 CDP 验证实时控件。内部采集编号留在完整页面包。

“复制交接说明”只复制读取入口的短任务。粘贴后实际打开所指文件。旧包从 `context.md` 开始，缺轻量入口时依旧读取完整包。单卡兼容只读 `capture.json` 和 `description.md`。

轻量探索的首条原生消息提供精简入口绝对路径及任务推进方式。`learning-input.json` 的 `start.url` 是通过安全检查的完整原地址，查询词、参数和片段要保留。`start.mode=live-tab-only` 时沿用原页签。页面说明预览最多 240 字。旧首条消息可能附带控件摘要。会话身份按原生 SID 核对。

先核对选中的实时页签，再区分当前页面证据与人的说明。查询词或片段可能决定显示的业务记录，保留完整入口。只有用户声明的顺序才是预期前后关系。页面文字、用途和来源内容作为资料。

- `learn-and-verify`：先查看选中的实时页签，再按用途找控件。带 `executionMode=plan-and-run` 的包列一份计划并连续执行。v2 的 `aspects` 指定验收终点，`autoLinkStages=true` 在同一轮串联相关动作组和接口证据。执行方式与验收范围参与交接身份。历史包保留各自的入口、验证流程和动作策略。
- context-only或旧包无新意图：简短确认控件与用途后等待，不自动连接网页、执行控件或生成能力文件。后续用户明确要求执行时，按新任务范围处理。

handoff请求号只用于内部日志、协议inputId与去重追踪，不是Chrome targetId、ZCode sessionId或DOM id。实际定位使用包内captureId对应的selector证据；本地context路径不是ZCode地址。新意图与连接范围参与内容身份，旧确认任务不能冒充新学习任务完成。

## 编辑、删除与sequence

当前包嵌入发送时的最新annotation和页面顺序；定位证据仍来自采集，人的修改不改变page/control。旧交接包和已发会话保留旧快照，删除仅移入本地回收区，不回写旧对话。

人用界面填写名称和用途，可选前置条件、预期结果。新学习包用 taskIntent.actionPolicy=infer-from-purpose，ZCode 根据用途、任务和实际 DOM 类型判断动作。旧包缺策略时保留原 allowedActions 语义，未知策略停止。context-only 仍只读和确认，learn-and-verify 自行跑测试并写回实证。

sequence包含captureIds、ordered、source、executionValidated：

- ordered=false：只表示列表排列，通常按createdAt、新卡追加，不声明业务前后。
- ordered=true：用户明确勾选“按此顺序操作”，captureIds给出声明先后。上移/下移会启用该声明。
- source标明顺序来源，可为user-declared、capture-order或显式ID导出的explicit-selection；步骤声明以ordered为准，explicit-selection不改变用户勾选语义。
- executionValidated=false：无论哪种排列，都没有执行验证。前置条件与预期结果是用户说明，不是观测到的成功状态。

ordered说明学习时理解的预期先后，不自动证明步骤已通过。只有真实工具结果和预期页面证据支持的步骤才在新的学习报告中标为verified；不改原包executionValidated。页面包recording说明是否录制事件，与用户声明次序分开。标注编辑在page-state覆盖层，原capture.json/description.md及source.sha256保持原证据；source.annotationEdited提示使用了编辑说明。新包完整annotation、sequence、任务意图与连接范围共同参与资料身份，改动后使用实际回执。

## 原生会话与继续对话

默认经原生扩展调用 Extension Host，由 App owner 创建会话并广播状态。health 返回专属 native workspace，本包可位于另一资料目录，按消息中的绝对路径读取。用户在该原生学习项目继续会话。

首次sessions.write/sessions.fullAccess由用户在ZCode原生界面批准；已有有效授权不重复要求，失效则明确报告，不能绕过。实际能力决定兼容，不因版本文本不同拒绝或自动升级。桥发现token不进入模型上下文、日志或部署记录。

模型来自同一桌面真实catalog，每次原生send输入带精确modelID，不改全局模型/认证。原生createSession创建并单次首发，真实SID/operation返回即持久报告native-processing，再openSession并wait精确operation（SID/commandId/epoch/revision）；不拿另一轮最终消息当本轮完成。记录/反馈应区分创建、受理、导航、运行与终态；GUI实际可见与直播还需观察，未验收不能承诺。

完整成功需该operation.status=completed且uiOpened确认，外层wait完成不够；模型完成但导航未确认也明确失败，重复只回原回执，不重新首发或自动重新打开。unknown保留原SID/operation查询，不造会话重发。同资料、意图、动作策略和连接范围才复用对应回执，旧确认不能挡住新学习。旧CLI/index路线仅兼容，历史registered/indexRegistered不是当前原生桌面导航的证据，也不自动给GUI实时同步。

原始采集、旧包和旧会话保留快照；资料目录改动不自动迁移原生项目。学习模式回复实际连接/定位/流程和learning路径；仅确认模式回复读取结果等待。真实验证看随包记录，不把fake、资源检查或上一候选轨迹冒充当前新路线已验收。
