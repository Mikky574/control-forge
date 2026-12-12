---
name: cdp-service-delivery
description: 将已验证的网页能力整理为独立本机HTTP后端、服务调用Skill和版本清单，登记到CDP-Service-Library。用于探索成熟后的服务交付与修订，不用于把采集包或前端复现笔记冒充成品服务。
---

# 把成熟能力交付成独立服务

只在用户要求产出独立服务时采用本流程。先确认前端动作、输入来源与结果关系已经复测，再整理固定后端。后端可以使用已验证的页面适配、浏览器同源请求或正式API。说明实际依赖，站点身份仍留在原专用Chrome。日常消费模型只读服务调用Skill并调用HTTP接口。

## 候选包只放运行所需内容

在独立候选目录准备后端源码、最小依赖清单、`skill/SKILL.md` 和 `service.json`。入口应能脱离采集资料目录和原仓库cwd运行。列出必要辅助模块，避免引用原页面包、临时job、ZCode会话或原仓库绝对路径。浏览器profile、Cookie/token、模型认证、虚拟环境和完整采集证据不进入候选包。

服务调用Skill写清固定base URL、启动所需的现有运行环境、请求字段/默认值、返回字段、业务成功判据、错误和恢复方式，给一个可执行的curl请求。使用已验证且装好依赖的解释器，不随PATH换环境。调用Skill不复制DOM定位、探索流水或整份接口研究。

## 用最小证据验收

从独立候选目录启动，验证固定HTTP输入/输出和一项代表性业务结果，再核对实际会影响调用的无效参数、会话失效/网站验证、繁忙、退出与恢复。健康检查与业务请求分别判断。业务失败用结构化错误说明code/message，保留对应HTTP状态与等待约定，网站拒绝或解析失败不能当空结果。

共享浏览器的并发请求应串行或明确返回繁忙及等待约定。退出时停止本服务的后台任务、释放自身连接，保留用户浏览器。恢复必须核对原站点与身份，登录或验证由本人处理。涉及写入或异步提交时，保留已存在的任务身份与未知结果查询，不能因超时就重复动作。简单只读服务无需额外引入队列系统。

只保留简短验收结论、适用条件和必要结果引用。新样本或隔离测试的结论注明范围。未验证的会话依赖、必需字段或稳定性继续留未知，不因要发布就补成成功。

## 版本清单与本机登记

默认服务库为 `~/Documents/CDP-Service-Library`，可用绝对 `--root` 覆盖。版本目录是 `services/<id>/<version>/`，根目录 `registry.json` 用于查找已登记版本。以下为Python候选的v1清单示例，文件名须替换为候选中实际存在的相对路径：

```json
{
  "schemaVersion": 1,
  "id": "example-search",
  "version": "1.0.0",
  "runtime": "python",
  "entrypoint": "search_service.py",
  "skill": "skill/SKILL.md",
  "requirements": "requirements.txt",
  "baseUrl": "http://127.0.0.1:18764",
  "healthPath": "/health",
  "files": ["search_service.py", "skill/SKILL.md", "requirements.txt"]
}
```

`entrypoint`、`skill`、`requirements` 都必填并列入 `files`。辅助模块和必要的小验收摘要也逐项列入。路径相对 `service.json` 所在目录，不使用绝对路径、越界引用或链接搬入外部文件。`files` 不含 `service.json`，清单由发布工具管理。Node服务使用 `runtime: "node"`，`requirements` 指向实际的 `package.json`。`baseUrl` 是成品服务地址，不能填Chrome的CDP地址。

通过采集器的轻量交接或 v2 学习包明确要求服务交付时，才从资料根目录的 `.capture-kit/cdp-browser-runtime/scripts/runtime.local.json` 读取采集器生成的可信 `command` 参数数组。在该数组后依次追加 `--service-library`、`publish`、`--candidate`、清单绝对路径、`--root` 和库绝对路径。旧入口已有 `runtime.command` 与 `runtime.serviceLibraryFlag` 时可按原约定使用。

源码环境也可用已验证的Python运行本项目发布工具。`--candidate` 传候选清单的绝对路径。PowerShell示例：

```powershell
python service_library.py publish --candidate 'C:\Service-Candidates\example-search\service.json' --root "$env:USERPROFILE\Documents\CDP-Service-Library"
```

发布后核对版本目录、登记项与调用Skill的实际位置。登记成功只证明文件已进入本机库。服务是否运行、浏览器是否可用与业务是否通过仍以实际回执为准。旧版本保留，修复使用新版本，不覆盖已交付版本或自动安装到Agent用户目录。

## 消费与最小修订

模型使用时从服务库找到所需版本，实际读取其服务调用Skill，按HTTP契约传入业务条件。采集包用于追溯，探索中生成的前端Skill用于必要复现，均不作为成品调用入口。

遇服务错误，先按该服务的健康、错误和恢复规则处理。只有契约、页面结构或业务行为确实变化时，回到[学习流程](../cdp-learn-and-verify/SKILL.md)读取相关证据，补一个最小验证并修正后端。通过后登记新版本，消费者切换到新调用Skill。保留原版本与真实未完成项，不让每次消费重新学习整个站点。

## 计划跑完后的自行收尾

立计划时就写明成品目录、预期 HTTP 结果和本轮授权的验收范围。实现后继续跑完这些收尾步骤。

1. 对照计划补齐成品。确认后端可独立启动，依赖、调用 Skill 和清单在同一候选目录。解决可复现的实现错误后重测。
2. 从独立目录验证启动、健康接口和一次业务请求。核对实际响应含预期业务字段。隔离样本和真实站点分别标注，跳过的验收写明原因。
3. 在任务授权的库目录登记版本，回读 `registry.json` 核对同一服务编号、版本、启动文件和调用 Skill。无控制台运行可追加 `--output <库外新建回执的绝对路径>`。如结果暂不明确，先查原版本登记再决定下一步。
4. 给出收尾回执。列出版本目录、启动命令、调用 Skill、健康和业务验收结果，以及仍需用户处理的实际阻断。如果任务包含启动，核对对应地址的进程和实际业务回执。仅在已达到本轮完成条件时说明完成。

可直接继续的本地校验、整理和登记由 ZCode 完成。遇到登录、验证或其他超出授权的外部动作时，先完成剩余独立工作，再说明准确的接手点。
