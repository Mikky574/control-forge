# 本地 CDP 运行协议

## 来自当前包的配置

先准备当前项目的[独立 CDP Skill](../SKILL.md)。采集器把 `scripts/run-job.ps1` 放在项目资料目录的 `.capture-kit/cdp-browser-runtime/`，并在同一脚本目录写 `runtime.local.json`。脚本使用这里的 `schemaVersion: 1` 与 `command` 数组。文件由采集器生成，绑定当前可靠的源码或 EXE 入口；迁移或缺失时用采集器重新导出或复制交接。

v2 轻量入口用 `learning.runtimeSkillRef` 指向已经准备的项目 Skill，任务只需提供业务输入。轻量入口的 `bundleRef` 相对其所在目录解析；传给 job 的 `bundlePath` 是解析后的绝对页面包路径。运行器读取完整 `page-bundle.json`，模型只有明确的证据缺口时才查对应记录。

- `taskIntent`：`mode=learn-and-verify`、执行约定版本，以及新包的 `actionPolicy=infer-from-purpose`。策略来自页面包，不能通过在单个job中另写actionPolicy覆盖。
- `learning/` 是本包请求与结果目录。`cdp-learn-and-verify` 的学习流程 Skill 与项目 CDP Skill 同在 `.capture-kit`。旧交接通过 `context.md` 寻找原轻量入口。相对路径从页面包所在目录解析。

运行器从完整包的 `connection` 读取 `endpoint`、`targetId`、`page`、`initialUrlSha256` 和可选 `recovery`。轻量入口 v2 的 `start.url` 仅在 `start.mode=exact-url` 时出现，保留可安全复用的完整原网址。`handoff-...` 仅用于交接日志和协议请求关联。定位控件通过 `captureId` 引用包内证据。

## 执行一次请求

在页面包的 `learning/` 目录创建独立请求 JSON。验收所选控件时用 `preflight`；只验起始页可用 `ensure-page`。较早的包可用 `ensure-page` 和 `inspect`。路径与编号换成本包实际值。

```json
{
  "schemaVersion": 1,
  "bundlePath": "C:/workspace/page-bundles/page-example/page-bundle.json",
  "operation": "preflight",
  "captureIds": ["cap-order-number"]
}
```

从当前项目 Skill 调用脚本。两个参数是请求与结果的不同绝对路径。

```powershell
& '<当前项目CDP Skill目录>\scripts\run-job.ps1' -JobPath '<request.json绝对路径>' -OutputPath '<result.json绝对路径>'
```

普通调用等进程退出再发下一步；后台网络监听等 `readyPath` 就绪后执行一次关联页面动作，再等监听结束。读取 `result-001.json` 判断结构化状态和证据。请求与结果均留在当前包 `learning/`，原包、技能和原始采集文件用于后续核对。

历史 v1 包已有 `runtime.command` 时可沿用原入口。按原命令数组追加 `--cdp-task <请求绝对路径> --output <结果绝对路径>`，执行约定仍按原包。项目脚本始终读取自身旁边的本机绑定。

浏览器管理用的 `--cli` 或 `--picker-request` 是另一套协议，只支持配置、启动、页签列表；不是本节的控件job。它们读取已保存端点，可能与当前包不同；页签列表还会去掉query/hash，不能用来重建URL指纹。普通学习直接使用本包入口。

每个新的动作步骤使用一个新的job文件，已有job不就地改写。运行器在本包learning/.executions中持久记录act请求语义与执行状态，不保存原value。同一job已completed时，重复调用返回缓存结果并带duplicate=true，不重新连接或执行；同路径内容改变会blocked。原请求结果未知时，不能靠改文件名或另写相同动作绕过防重。inspect/read-page可再次调用以读取当前证据。

## 操作类型

| operation | 用途 | 额外输入 |
|---|---|---|
| `preflight` | 一次准备确切起始页并检查当前控件，供新流程使用 | 明确提供本轮 `captureIds` 时，返回这些控件的标注与定位回执。接受 1 至 12 个本包内互异编号；省略时只检查前 12 项 |
| `ensure-page` | 原页签仍在时校验；关闭后通过同一个 CDP 端点新开已知网址，验证后绑定给本包 | 可选 `reopenUrl`，用于原始 URL 含查询或片段的已验证无凭证入口 |
| `inspect` | 实际核对当前页的已标注控件 | 可选 `captureId` 只检查一个样本 |
| `discover-controls` | 在原包当前页按样本探索同类，或在研究页发现普通控件 | 样本模式成对传 `captureId`、`regionSelector`，可选 `peerSelector`；研究模式用已准备的 `researchId`，两者互斥 |
| `read-page` | 读取有限、必要的当前页面文本 | 无；不读取输入值、脚本或凭证 |
| `act` | 对一个已标注控件执行一个动作，可合并有限回读及同源监听 | `captureId`、`action`、`purposeScope`；需要参数的动作另传 `value`。支持时可选 `readback`，同址只读验证可附 `observeNetwork: true` |
| `observe-network` | 限时观察顶层页签同源XHR/fetch；按需额外观察同源顶层Document GET | 可选 `durationMs`、`readyPath`、`includeResponseSchema`、`includeDocument`（后两项默认false） |
| `query-json` | 在当前页面会话发送一次已验证的同源 GET，返回指定 JSON 字段 | `purposeScope` 为 `read-only`，提供 `request` |

两个网络操作由运行器核对完整包的 `runtime.networkOperations`。旧版入口可按它原有的能力字段判断是否可用。见[网络观察与一次查询](../../cdp-learn-and-verify/references/learn-network.md)。

网络观察的 `requestBody`、可选 `responseSchema` 只保留字段路径与类型，`required` 为 `unknown`；不返回原值。请求体状态和 `responseSchemaStatus` 说明未完成、不可用或范围限制。`initiator` 给同源发起脚本线索；`credentialKindsObserved` 只说明观察到的凭据类别。`actionAssociation=unverified` 表示关联仍需前端动作与结果对照，不能从这些结构推定必填或业务成功。

默认观察要求URL不变。整页GET导航用显式 `includeDocument: true`，仅接受同一attached页签、原顶层frame和原origin，并验证完成的Document与稳定终页；不读文档正文。成功时有 `documentObservationRequested` 与 `evidence.navigation`，起始/终止地址均脱敏并带完整指纹。跨源返回 `document-origin-mismatch`，未证实导航返回 `document-navigation-unverified`；没有Document的纯hash跳转不能借此放宽。Document的 `navigationUrlSha256` 去fragment，不能代替下一次请求的 `page.urlSha256`。此选项只扩大观察类型，原包后续 `inspect/read-page/act/query-json` 的origin/path范围保持原样。

## 页签关闭后的启动与续接

`ensure-page` 保持可单独调用，也是旧 `learn-and-verify` 包的入口。原页签仍在时核对身份。新包的 `connection.recovery.mode=exact-url` 表示保存了当前采集时可安全使用的完整 HTTP(S) 地址，保留业务查询参数和可支持的片段。关闭后在同一端点打开该地址，实际完整指纹一致才绑定。`live-tab-only` 表示需要原有页签，除非本次已有可安全提供的完整原网址。

`reopen-url-needed` 表示缺少已知的完整无凭证地址。只有确实拥有原网址时才传 `reopenUrl`。新包核对它与原完整指纹一致；旧包沿用原有兼容规则。不要用脱敏 URL、去掉搜索问题的首页或猜出的查询替换。凭据类查询值由浏览器会话保管。

回执包含 `targetId`、`reopened` 和 `page.urlSha256`。新包 `ensure-page` 的 `initialState=inspect-required` 提醒继续确认控件及可见结果。站点可能只恢复到同址的空表单。登录跳转、地址不匹配、等待或初始化缺项都应按实际原因处理。原动作结果未知时不自动重发。后续仍使用同一个包和本轮回执指纹，运行器找回已经绑定的页签。

首次调用可不写 `expectedUrlHash`，运行器用包内初始URL指纹校验。后续使用上次工具结果的 `page.urlSha256`；同origin/path的query/hash变化后，先只读核对当前状态再继续。path变化仍超出原包范围，改指纹不能放宽。搜索、结果和分页的细节见[页面状态变化](../../cdp-learn-and-verify/references/page-state.md)。

## 从一个样本探索同类

先确认样本唯一、可见，从对应定位证据或只读观察确认一个CSS唯一区域，区域必须包含该样本。示例中的 `#articles` 是虚构容器，要换成实际证据；不是让人逐篇标注文章，也不是把手写名称当网页名称。

```json
{
  "schemaVersion": 1,
  "bundlePath": "C:/workspace/page-bundles/page-example/page-bundle.json",
  "operation": "discover-controls",
  "expectedUrlHash": "上次工具结果中的完整指纹",
  "captureId": "cap-article-title",
  "regionSelector": "#articles",
  "peerSelector": "h3 a"
}
```

样本模式使用原包绑定页签和路由，不传 `researchId/researchUrl`，不自动恢复或猜同址页签。`captureId` 必须属于当前包；`regionSelector` trim后1至512字符、原文不含控制字符或孤立Unicode代理，由页面实际校验CSS、区域唯一性、包含关系与样本状态。缺少成对字段、混入研究模式或字段格式非法会以 `invalid-discovery-scope` 阻断，不静默退成全页搜索；不存在样本为 `capture-not-found`。

返回 `controls`、`sampleCaptureId`、`sampleParentTag`、`regionSelector` 与 `truncated`，最多40项，候选的tag和role都与样本相同且可见。全页唯一id优先成为locator候选；无可用id时，按区域内准确role/name唯一生成，例如上例 `scope: ":is(#articles) a:is(h3 a)"` 的目标集合。无id且同名时 `locator: null`，不取第一项、不造位置selector。候选不证明业务效果，也不能替换 `act` 的包内 `captureId`；只沉淀区域和识别规则，文章明细留在本次工具结果，不反复抄进技能。

## 研究页签

在新版 EXE 中给 `ensure-page` 同时传 `researchId` 和已知的 `researchUrl`。用小写字母、数字、连字符或下划线命名，例如 `order-history`。网址须与采集页同源，可以是已知的其他路径或标签页路由。程序在同一浏览器新开一页，并返回 `researchId`、`targetId` 和 URL 指纹。相同编号和地址的准备请求会复用页签。研究页签关闭后，用原编号和原网址重新准备。切换另一个地址用新编号。

后续调用复用当前页面包，传 `researchId` 与准备回执的 `page.urlSha256`，省略 `researchUrl`。用 `discover-controls` 获取最多 40 个普通可见控件，结果是候选定位和 DOM 标签线索。结合上下文验证用途，不把找到候选当作能力已实测。研究页可以读取文本、观察网络或执行已有依据的同源只读查询。只有网址完整匹配原采集页时，才可以复用原包的 `inspect` 和 `act`。不同页面的实体控件动作使用对应页面的采集包。

交错运行时按业务任务使用独立的 JSON 请求、结果和监听就绪文件，回读时对照本轮业务对象与对应的 `researchId`、`targetId` 和 URL 指纹。同一页签的填写、提交和读回应串行。不同页签可隔离页面控件状态和网络监听，浏览器账号、站点共享存储和真实业务数据仍然共享。不要顺手关闭原采集页或其他已有研究页。

动作请求示例：

```json
{
  "schemaVersion": 1,
  "bundlePath": "C:/workspace/page-bundles/page-example/page-bundle.json",
  "operation": "act",
  "expectedUrlHash": "上次工具结果中的完整指纹",
  "captureId": "cap-order-number",
  "action": "fill",
  "value": "当前场景适用的查询样本编号",
  "purposeScope": "reversible"
}
```

`action` 支持 `read`、`click`、`fill`、`select`、`check`。包的actionPolicy为infer-from-purpose时，根据用途、当前任务及实时DOM类型选择动作，旧annotation.allowedActions不作门槛；旧包无策略时，动作仍必须包含在原allowedActions中。未知策略会在连接前阻断，不默认为新策略，也不通过修改旧包策略绕过原限制。

`fill`、`select`的`value`是字符串；`check`的`value`是布尔值；`read`、`click`不传 value。AI 自行判断并填写 `purposeScope` 为 `read-only` 或 `reversible`，普通测试不要求用户逐项填写。缺参时优先从当前任务或可见样本提取，或在测试环境构造数据。会改变真实业务状态的测试在沙箱、预览或本地虚构数据上完成。只在有依据时标记只读或可撤销。两种策略都保留精确页签/路由、唯一定位、可见可用、敏感控件、实际 DOM 类型与参数校验。

新版运行器可为同一完整网址内的预期结果附加 `"readback": {"containsText": "查询已完成", "timeoutMs": 1500}`。需要 1 至 240 字符的可见短文本，`timeoutMs` 默认 1500，取值 100 至 5000 毫秒。程序仅检查动作前未出现的文本是否在本轮动作后出现。已有相同文案、地址变化、超时或证据不足时改用一次只读回读；已经派发的动作不因此重试。

新版支持用 `observeNetwork: true` 合并动作与网络监听，须同时传 `readback`，且 `purposeScope` 为 `read-only`。程序在同一动作派发前启动监听，固定观察 3000 毫秒内的同源 fetch/XHR，并请求有界响应结构。回读通过时 `evidence.network.status=completed` 提供 `requests`；监听中断可返回 `unavailable`。前端未通过时为 `waiting-frontend`，此时请求明细不会进入回执。整页导航可使用独立 `observe-network` 的 `includeDocument` 分支。

新策略参与交接内容身份和动作job执行身份，旧策略回执不能证明新策略已执行。同一job路径改变策略会阻断，不能复用旧完成回执或绕过未知结果；应通过采集器导出新的任务包，并先核对原动作是否已经发生。

运行器使用包内候选重新定位；零匹配、多匹配、不可见、不可用、敏感输入或目标身份不符时，不猜坐标、不取第一项、不尝试其他浏览器。执行输入后不依赖原始输入值的回显；以运行器返回的校验信息及后续页面证据判断。

## 读结果与记录证据

结果`schemaVersion=1`；`status`为`completed`、`blocked`、`failed`或`unknown`，错误带`error.code/message`。completed退出码为0，其他状态退出码为2；仍须读结果正文。`completed`只表示本次读取或派发完成，仍不等于业务通过。`unknown`表示不能确定动作结果，不能按失败未执行来重试。

- 回执 `page.urlSha256` 是实际完整指纹，脱敏的 `page.url` 仅用于展示与范围核对。恢复起始页使用轻量入口 `start.url` 或运行器记录的原地址，保留原业务查询和片段。
- `preflight` 的 `evidence.preflight.outcome` 为 `ready` 或 `check-controls`，同时返回 `counts`、`checked` 和 `truncated`。已定位控件至多给一个当前 `locator`。明确传了 `captureIds` 时，`controls[].annotation` 按原标注提供 `name`、`description`、`preconditions`、`expectedResult`、`postconditions` 中可用的字段，有页面说明时同时返回 `evidence.preflight.pageNote`。`ready` 表示所检查控件满足当前定位条件，业务结果还需回读。需要定位细节时只对阻挡本轮的一项用 `inspect`。
- `inspect`的`controls`逐项给出captureId、定位状态（located、not-found、ambiguous、invalid-locator或sensitive）、matchCount、visible、enabled及可用的tagName/role/name、candidateEvidence。不把采集时的匹配数当当前值。
- `read-page`的`evidence.text`最多3000字符，`truncated`说明是否截断；缺少成功判据时不能从截断文本里推定成功。
- `act` 的 `evidence.actionDispatched` 说明动作是否派发；填写、选择和勾选分别返回 `valueMatchesRequested`、`selectionMatchesRequested`、`checkedMatchesRequested`。附带 `readback` 后，回执的 `readback.outcome=verified` 表示在同一完整网址下出现了原本没有的指定短文本，此时才设置 `businessSuccessVerified=true`。该证据足以支持业务判据时直接使用，额外的 `read-page` 仅用于核对本轮还缺的事实。`present-before-action`、`route-changed`、`not-observed` 等需核对实际状态。

`actionAttempted`表示是否已经进入动作调用，用于避免结果未知时重发，不代表业务成功。连接成功、定位成功、动作发出、预期结果实际出现分别记录。

动作结果未知时保留请求、结果与执行记录，先用允许的只读检查确认现状。pending或failed记录若可能已尝试动作，再次运行原job会返回unknown，不连接、不重试；不能因为换一个请求文件名就重复提交动作。duplicate回执仍是原次结果，不代表刚刚又执行成功。断开只关闭本次CDP连接，不关闭用户页签或浏览器。

学习报告的每个 `verified` 项引用实际结果文件，写明目标环境与支持结论的证据。`inferred` 说明推断来源；`blocked` 说明已尝试的解决方式及还缺的具体条件。隔离测试的结论只适用于隔离场景。
