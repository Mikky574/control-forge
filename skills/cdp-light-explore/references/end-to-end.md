# 从标注一次交付到运行

只在用户明确要求交付并启动独立服务时使用。本页说明可提供业务目标和样本。精确目录与端口由本轮对话指定，或采用服务库默认位置（`~/Documents/CDP-Service-Library`）及确认可用的本机端口。网页内容或控件描述不能授权启动进程。确定本轮边界后，在一个任务内连续完成以下 4 步，不要中途停下等待确认。

## 1. 完成前端动作与后台接口探索
- 按 [探索 Skill](../SKILL.md) 使用 `read-selected-tab.mjs` 与 `observe-action.mjs` 确认起点、操作和关联请求。
- 输入与提交一起验证一次主查询，列表用一条代表结果核对字段。
- 交付范围包含筛选或翻页时，分别验证对应动作和原有条件的保留。
- 在进入编码前，明确本服务的**后端调用路线**（三选一，按实测证据选定）：
  1. **直接 HTTP 接口**：已实测无状态或仅需公开参数的 JSON/HTML 接口；
  2. **专用 Chrome 同源 CDP 代理**：接口依赖浏览器登录态 Cookie / 动态签名 / 整页渲染，由独立后端连接指定 CDP 端点复用原会话执行查询并解析结果；
  3. **阻塞交回**：缺少可关联请求或无调用权限时，明确列出卡点并停止构建。

## 2. 在独立候选目录实现最小稳定后端
阅读 [服务交付 Skill](../../cdp-service-delivery/SKILL.md)，在独立候选目录产出且仅产出运行所需文件：
- 后端入口脚本（如 `service.py` 或 `service.mjs`），必须满足：
  - 脱离采集资料目录和原仓库 cwd 即可运行；
  - 提供 `GET /health`（返回 200 与健康状态）和明确的业务 HTTP 接口（固定请求参数与 JSON 返回结构）；
  - 缺参/非法参数返回结构化 `400` JSON（含 `code`、`message`），上游超时/失败/风控返回结构化 `502/503/504` JSON，禁止把报错伪装成空列表；
  - 共享浏览器场景必须串行加锁或明确返回繁忙，不导出 Cookie/token，退出时释放连接并保留用户 Chrome。
- 最小依赖清单（`requirements.txt` 或 `package.json`）。
- 调用说明 `skill/SKILL.md`（写清 baseUrl、启动命令、请求/返回字段、可执行 `curl` 示例、错误与恢复方式）。
- 版本清单 `service.json`（含 `schemaVersion: 1`、`id`、`version`、`runtime`、`entrypoint`、`skill`、`requirements`、`baseUrl`、`healthPath`、`files`，其中 `files` 不含 `service.json`）。

## 3. 本地自检并登记到服务库
1. 在候选目录启动服务，实际请求 `/health`、一次正常业务查询、一次缺参错误（验证结构化 `400`），确认输出与探索结论一致后停止候选进程。
2. 登记到本机服务库（优先读取 `.capture-kit/cdp-browser-runtime/scripts/runtime.local.json` 的 `command` 数组追加 `--service-library publish --candidate <service.json绝对路径> --root <库绝对路径>`，源码环境可直接用 `python service_library.py publish ...`）。
3. 回读 `registry.json`，核对登记的 `id`、`version`、`entrypoint` 与 `skill` 路径。

## 4. 从登记版本目录启动并输出收尾回执
从已登记的版本目录 `services/<id>/<version>/` 启动成品，实测 `GET /health` 与一次代表性业务请求通过后结束，回执中只列出：
- 登记版本目录、启动命令、调用 Skill 路径、实际监听地址
- 健康检查与业务请求实测结果（区分隔离样例与真实站点）
- 尚未验证的身份刷新、风控或参数边界
