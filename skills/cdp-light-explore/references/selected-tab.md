# 单次只读起点检查

有原生 CDP 工具时，读取 `/json/list` 按 `cdp.targetId` 精确匹配，再用 `Runtime.evaluate` 观察实时地址和一处业务状态。需要终端时直接运行下面的命令，用实际路径替换占位符。可在末尾加一个已知业务区域的 selector。

```text
node "<Skill 目录>/scripts/read-selected-tab.mjs" "<本次 learning-input.json>" [区域选择器]
```

[脚本](../scripts/read-selected-tab.mjs)只对所选页签做一次只读检查。输出查询是否存在、查询和片段是否匹配、页面加载状态及至多 420 字可见文本。结合页面文案区分等待输入与明确零结果。Node 须支持 `fetch` 和 `WebSocket`。

## 通用动作与后台接口同步观测（推荐）

需要执行输入、表单提交、回车搜索、点击翻页/筛选并同步抓包时，直接使用 [动作观测脚本](../scripts/observe-action.mjs)。它在动作前先等待 `Network.enable` 确认，再执行 DOM 填值（兼容受控输入框）、点击或回车，最后返回动作前后文本与同次同源请求摘要（含 `method`、`path`、`queryKeys`、`publicQuerySample`、`status`、`jsonKeys`、`matchesVisibleFields`、`sentCookies`、`authHeaderHints`，凭据值自动脱敏）。

```text
# 搜索/查询场景（填词 + 回车 + 捕获 XHR/Fetch/整页导航）
node "<Skill 目录>/scripts/observe-action.mjs" --input "<learning-input.json>" --fill "<输入框CSS>" --value "<搜索词>" --enter --result "<结果区CSS>" --include-document

# 填词 + 点击按钮提交
node "<Skill 目录>/scripts/observe-action.mjs" --input "<learning-input.json>" --fill "<输入框CSS>" --value "<搜索词>" --click "<按钮CSS>" --result "<结果区CSS>"

# 仅点击按钮/链接/筛选器
node "<Skill 目录>/scripts/observe-action.mjs" --input "<learning-input.json>" --click "<按钮CSS>" --result "<结果区CSS>"
```

常用参数：
- `--wait-ms <毫秒>`：最长等待结果变化的时间（默认 `3500`，上限 `10000`）。
- `--include-document`：同时记录同源 `Document` 导航请求（适用于服务端渲染或整页跳转型搜索，如 Google Search）。

## 一次观测普通只读按钮

仅针对不触发表单提交的普通 `<button type="button">` 时，也可使用 [按钮观测脚本](../scripts/observe-read-click.mjs)：

```text
node "<Skill 目录>/scripts/observe-read-click.mjs" "<本次 learning-input.json>" "<实时按钮选择器>" "<结果区域选择器>"
```

## 在脚本里复用连接

需要自定义探查或多次交互时，用 [连接模块](../scripts/selected-tab.mjs)省去 WebSocket 样板。把以下内容写入临时 `.mjs`，用 `node <临时脚本> <selected-tab.mjs 实际路径> <learning-input.json 实际路径>` 执行。回调内直接发原生 CDP 命令。监听、获准动作与读回放在同一个回调内完成。

```js
import {pathToFileURL} from 'node:url';
const [, , helper, input] = process.argv;
const {withSelectedTab} = await import(pathToFileURL(helper).href);
await withSelectedTab(input, async ({call, onEvent}) => {
  const events = [];
  onEvent((method, params) => {
    if (method === 'Network.responseReceived') {
      events.push({id: params.requestId, type: params.type,
        status: params.response.status, path: new URL(params.response.url).pathname});
    }
  });
  await call('Network.enable');
  // 接上本轮实际控件的操作和读回，只留下必要业务证据。
});
```
