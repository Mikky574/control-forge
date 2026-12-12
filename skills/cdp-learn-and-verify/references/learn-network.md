# 第二阶段：从前端动作定位接口

先确认当前前端输入、动作和结果，再解释它实际触发的请求。已有安全、明确的前端样本时，可在执行它之前启动本轮监听，先读动作回执再读请求。已有足够的同一动作证据时直接沿用。维护方文档、源码或接口约定可帮助解释字段，实际接口、身份与结果以本轮证据为准。

## 首选同一次动作的回执

使用新版项目运行器且本轮是同址只读动作时，用当前预检回执指纹和一个标注控件，随 `act` 给出结果判据与 `observeNetwork: true`。通过项目 CDP Skill 的 `scripts/run-job.ps1` 提交。示例路径、控件编号和文案均为虚构。

```json
{
  "schemaVersion": 1,
  "bundlePath": "C:/workspace/page-bundles/page-example/page-bundle.json",
  "operation": "act",
  "captureId": "cap-next-page",
  "action": "click",
  "purposeScope": "read-only",
  "expectedUrlHash": "上次工具结果中的完整指纹",
  "readback": {"containsText": "当前第 2 页"},
  "observeNetwork": true
}
```

先检查 `businessSuccessVerified`，证实前端结果后读同一回执里的 `evidence.network.requests`。监听包含有界响应结构。`waiting-frontend` 时只处理前端卡点；`unavailable` 时检查缺的证据，复用已有可归属的结果。已经派发的动作不因需要响应结构而重新操作。

## 独立监听

整页导航可使用独立监听。将 `bundleRef` 相对学习入口解析为绝对 `bundlePath`（旧包使用已给页面包路径），在本包 `learning/` 创建独立请求，再用项目 CDP Skill 提交。v2 运行器按完整包核对能力，较早的入口按它原有的 `runtime.networkOperations` 确认支持 `observe-network`，并沿用对应运行方式。

```json
{
  "schemaVersion": 1,
  "bundlePath": "C:/workspace/page-bundles/page-example/page-bundle.json",
  "operation": "observe-network",
  "readyPath": "C:/workspace/page-bundles/page-example/learning/observe-ready.json"
}
```

按[任务协议](../../cdp-browser-runtime/references/jobs.md)后台启动监听，等本轮独立 `readyPath` 出现，再从正常入口触发一次可安全执行的代表动作。就绪文件使用新路径。窗口默认 8000 毫秒，范围 250 至 20000；已有本页调用延迟证据时才延长。等待超时、动作可能已派发或窗口没捕获到请求时，先核对现状与具体原因。记录本轮前端问题及对应结果引用。

默认仅观察准确顶层页签的同源XHR/fetch，并要求监听结束时URL未变。已确认某次搜索/翻页会走整页GET导航时，显式加 `includeDocument: true`：额外观察同一附着页签、原顶层frame、原origin的Document请求元数据。它仍先核对起始页，不自动点击、不读取文档正文、不扩大业务范围。

启用文档观察的回执应含 `documentObservationRequested: true`；URL变化须有本轮完成的同源Document与稳定终页相符，证据写入 `evidence.navigation` 的start/end、完整URL指纹和frame核对结果。请求上的 `navigationUrlSha256` 去掉fragment，仅用于匹配导航；下次请求仍用回执 `page.urlSha256`。纯hash变化没有匹配Document、未稳定导航或跨源会阻断，不能改当“没有后台接口”。捕获同源跨path终页后，原包的 `inspect/read-page/act/query-json` 仍超范围；用终页自己的包，或独立研究页做允许的只读探索。

默认返回方法、路径模板、查询字段名、状态、类型与完成状态；`startedMs` 是相对本次监听起点的毫秒，只是关联线索。可得到时还包括：

- `requestBody`：JSON或表单的字段路径与类型，`required: "unknown"`；不返回请求体原值。
- `initiator`：发起方式与同源脚本路径模板/行号，用于追溯前端逻辑。
- `credentialKindsObserved`：观察到的凭据类别；不返回值，也不证明这些凭据必需。

`requestBody.status` 区分 `observed`、`unavailable`、`size-limit` 与 `unsupported-encoding`，multipart不检查。确需理解XHR/fetch结果字段时，显式加 `includeResponseSchema: true`：默认关闭，只输出有界JSON字段路径与类型，最多20条、每条64KiB；不读取Document正文。`responseSchemaStatus` 为 `observed`、`unavailable`、`not-finished` 或 `size-or-count-limit`，缺失不代表接口无此字段。`actionAssociation: "unverified"` 仍需前端对照；跨源、iframe、Worker、SSE与WebSocket不承诺覆盖。

## 关联并弄清每项输入

从一个能影响本轮结果的候选开始，按触发窗口、方法和路径、对象身份、业务输入与结果对照关联。时间相近或共享 URL 片段仍需证据。一个最小对照便能确定映射时就收束；确需第二样本时说明要区分的假设，避免轮流试所有页面、年份或参数。

每个必要业务字段保存以下小结：

| 需要明确 | 例子 |
|---|---|
| 名称、位置、类型 | query中的orderNo字符串；body中的filters.status字符串 |
| 是否必需及证据 | 文档/源码已定义，或适当测试证明；只见到字段时仍为unknown |
| 业务含义和范围 | 当前订单、当前项目或当前租户 |
| 从浏览器哪里取得 | 已核对的对象行、当前路由业务字段、已验证上游响应字段 |
| 下次获取方式 | 实际存在的locator/路由规则/响应字段映射，禁止把样本值写成常量 |

运行器故意不输出输入框原值，也不提供任意DOM取值或本地存储导出。如果缺少一个业务参数，用当前任务已有值、页面可读内容、项目契约或当前环境支持的受控浏览器工具补证；只读取该条请求或对应控件的必要业务字段。工具做不到就留 `unresolved`，不能编造“已从浏览器获取”。租户/项目也要核对当前对象归属，不能只因字段名为id就确定含义。

Cookie、Authorization、CSRF及签名值由站点正常机制在浏览器内使用。记录“当前登录会话”“站点正常获取CSRF”等依赖和获取机制，不把值写入job、skill、约定或日志；不导出HAR、Copy as cURL或storageState。

## 对照验证后复用

已确认为只读的同源 GET 可用 `query-json` 做一次最小对照。必须已有字段定义与业务参数来源，浏览器按当前会话携带同源Cookie。示例中的路径与数据均为虚构：

```json
{
  "schemaVersion": 1,
  "bundlePath": "C:/workspace/page-bundles/page-example/page-bundle.json",
  "operation": "query-json",
  "purposeScope": "read-only",
  "request": {
    "path": "/api/orders/detail",
    "query": {"orderNo": "DEMO-1042"},
    "fields": {"orderNo": "data.orderNo", "status": "data.status"}
  }
}
```

传上次回执的 `page.urlSha256` 为 `expectedUrlHash`。`query` 的值都是字符串，例如 `"page": "1"`；先对照请求约定再执行。一次运行只发一次 GET，字段选本轮所需的结果，最多 20 项；路径支持点分隔和一个数组通配符，每组最多 50 项。HTTP 200 后仍需核对对象身份、业务状态与前端结果，才标接口已验证。

现有入口不支持自定义认证头、跨源或POST重放；观察到POST不等于能直接调用。需要这些能力时说明缺口，保留前端路径；若当前任务另有正式接口与受支持工具，按其契约实现和验证。跳转、缺字段、登录失效或请求未知时先核对，不盲目重发。

在 `api-contract.json` 只保存方法/路径、必要输入及当前浏览器获取规则、结果投影、成功/失败判据、会话依赖和前端备用路径；状态与证据见[最小记录约定](learning-records.md)。后续复用已验证的最短入口。账号、租户、路由或接口版本变化时重新确认适用范围。
