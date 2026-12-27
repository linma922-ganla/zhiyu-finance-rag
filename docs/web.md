# 本地 Web 服务

在仓库根目录使用 Python 3.12，推荐独立虚拟环境。

```sh
python -m pip install ".[web]"
zhiyu-web
```

服务默认监听 [127.0.0.1:8000](http://127.0.0.1:8000)。源码开发时可以安装 `config/requirements-core.txt` 与 `config/requirements-web.txt`，执行 `python -m zhiyu_finance.web`。命令行离线体验可运行 `python -m zhiyu_finance --demo --lightweight --cli "美油和布油收盘价是多少？"`。[开发环境与测试](CONTRIBUTING.md#调试浏览器与接口)

## 人工标注

进入「人工标注 → 五级评分练习」可体验 [V2 评分页](http://127.0.0.1:8000/annotate/v2)。[V2 操作指南](annotation-v2.md) 说明双人标注、第三人复核、质量看板、冻结与模型比对。

本机运行网页后，点击侧栏「人工标注」或访问 [四道练习题](http://127.0.0.1:8000/annotate)。新标签页不会清空问答历史。练习仅对本机回环连接开放，需要用户主目录可写。只读容器或公开代理请单独运行标注服务。

邀请志愿者时，用[独立服务与回收步骤](annotation.md#维护者启动独立批次)生成每人专属的链接。独立服务没有问答、同步或结果查询管理接口，不需要模型、金十授权或 GitHub 登录。

## 首次启动向导

从 GitHub 克隆后，在仓库根目录激活 Python 3.12 虚拟环境。只用快照或 API 时安装第一组依赖即可。用本地模型时改用第二组。

```sh
python -m pip install -e ".[web]"
# 或
python -m pip install -e ".[web,local-models]"
python -m zhiyu_finance.web_setup
```

安装后也可运行 `zhiyu-web-setup`，Windows 用户可双击 `scripts\start_web.bat`。向导只监听本机，每次启动重新选择，按 Ctrl+C 停止。选择和输入的密钥只用于当前进程。

| 输入 | 用途 | 启动时的操作 |
| --- | --- | --- |
| 1 或回车 | 本机快照 | 无模型，可管理本机新闻库 |
| 2 | 默认本地模型 | 列出缺失目录和下载来源，输入 `DOWNLOAD` 才从 Hugging Face 下载。已有目录不会被覆盖 |
| 3 | 自备本地模型 | 依次输入生成和嵌入模型目录，回车使用配置值。只读取本地文件 |
| 4 | 兼容 API | 输入基址和模型 ID，核对主机，输入 `YES` 后按提示隐藏输入密钥。本机免密服务可留空 |
| 5 | 离线演示 | 使用合成新闻，关闭同步 |

默认模型是 `Qwen/Qwen2.5-0.5B-Instruct` 和 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`，源码目录分别为 `models/qwen-05b` 和 `models/multilingual-minilm`。下载前请预留数 GB 空间。已有目录不完整时，可另备完整目录并选 3。自备模型需来自可信来源，生成端需兼容 Transformers 的因果语言模型、聊天模板和 safetensors，嵌入端需兼容 Sentence Transformers 和快速分词器。两者均不执行远端自定义代码。换嵌入模型后首次检索将重建对应向量。

兼容服务须先启动，基址示例为 `http://127.0.0.1:11434/v1`。仅回环地址允许 HTTP。外部服务必须使用 HTTPS，并会收到开放问题和检索到的证据。确认授权与费用后再使用。自检发送一次合成请求，开放问答还可能调用生成和审核各一次。[接口配置](#可选的兼容模型接口)

**网页切换**　使用向导选 1、2 或 3 启动本机同步工作台后，在顶栏下拉框选择「快照问答」或「Qwen2.5-0.5B」。如果默认模型目录缺失，网页会列出待下载的仓库。安装本地依赖后，点击「下载并切换到 Qwen」并确认流量和磁盘用量即可下载。取消后保留原模式。已有但不完整的目录不会被覆盖，请用向导选 3 指定其他完整目录。此时下拉框显示「自定义本地模型」。

切换前会试跑模型，失败会保留原模式。切换对同一进程的各标签页生效，其他标签页需刷新以更新显示。已有回答不自动重算。切回快照不卸载驻留权重，需释放显存时请重启服务。自定义路径和 API 凭据只在本机启动向导中处理。演示、只读部署和兼容 API 服务固定使用启动模式。

**如何确认启动成功**

1. 选 2 或 3 时向导实际编码一条短文本并生成回复。选 4 时检查聊天接口能否返回非空完整回复。通过后再打开 [工作台](http://127.0.0.1:8000)，在「数据概览」或 `/api/status` 查看模式和自检结果。直接运行 `zhiyu-web` 不触发推理自检。
2. 仓库不带真实新闻。空库可先在「数据概览」同步或导入有权使用的新闻。健康检查需有数据才能通过。选择库中存在的主题问「这条原油快讯提到了什么行情？」并核对引用。结构化查询可直接走规则，证据不足或复核失败时仍会拒答。
3. 向导默认允许本机同步。要保持只读，请在启动前设 `ZHIYU_WEB_SYNC=0` 并指定已有的 `ZHIYU_SOURCE_DB`。也可直接设置 `ZHIYU_WEB_MODE=snapshot` 和 `ZHIYU_WEB_SYNC=0` 后运行 `python -m zhiyu_finance.web`，跳过向导。只读指新闻库，本地向量检索仍需可写的独立 `ZHIYU_INDEX_DB`。

**启动失败时**　用同一环境运行 `python -m zhiyu_finance.doctor --mode local --web`，按需替换为 `compatible` 或 `snapshot`。该命令只读取环境变量和本机配置，无法读取上次向导的临时输入。可在环境中指定 `ZHIYU_GEN_DIR`、`ZHIYU_EMBED_DIR` 或 [API 配置](#可选的兼容模型接口)。显存不足可同时设 `ZHIYU_GEN_DEVICE=cpu` 和 `ZHIYU_EMBED_DEVICE=cpu` 后重启。API 失败先核对服务是否运行、基址、模型 ID、密钥和额度。端口 8000 被占用时先关闭此前的工作台进程。请勿上传本机 `config/.env`、密钥、新闻库、索引或模型权重。

## 本机金十同步

### 待解决：直连同步偶发读取超时

- [ ] 在同一网络和日期范围内复测直连与系统代理的「今天」「近 7 天」，记录超时发生在哪一路、哪一页，并验证重启后能续传、无重复入库，覆盖统计与实际扫描区间一致。

一次 Windows 实测中，直连同步「今天」出现读取超时。随后两种连接方式都能取回快讯和资讯首页，系统代理完成了当天同步。原因尚未确定，首页取回成功不能证明整段同步完成。

如果遇到超时，先查看任务报告和自动重试时间。已有可用代理时，可在「连接方式」选择「系统代理」并用「今天」重试，完成后核对日期覆盖。请在 [直连超时 #9](https://github.com/linma922-ganla/zhiyu-finance-rag/issues/9) 提供提交号、操作系统、连接方式、时间范围和脱敏错误提示。其他使用意见可发到 [网页试用反馈 #8](https://github.com/linma922-ganla/zhiyu-finance-rag/issues/8)。请勿上传 Token、代理地址、新闻原文或数据库。

### 同步操作

启动向导选择 1 至 4，打开 [工作台](http://127.0.0.1:8000) 的「数据概览 → 金十数据」。选择 1 无需下载模型。默认写入 `data/jin10.sqlite3`。如已指定 `ZHIYU_SOURCE_DB`，请先确认它指向专用金十库，避免将新闻写入个人导入的快照。

- 从「同步设置」配置或更换 Token。验证成功后使用当前 Windows 账户的 DPAPI 加密保存，与桌面端共用。验证失败保留原配置。网页只读取配置状态。如果环境变量或配置文件指定了 `JIN10_MCP_TOKEN`，请在原处更换并重启服务。非 Windows 系统请通过环境变量提供凭据。
- 金十新闻与授权验证默认直连。需要代理时在「连接方式」中切换，命令行用 `--ingest sync --proxy`。连接超时 20 秒，读取超时 90 秒，连接失败后间隔 1、2 秒重试。网页端连接或读取中断后再等 60 秒补试一次，限流时不立即重试。[加密断点](jin10-setup.md#5-数据落在哪怎么增量)可跨进程恢复。
- 手动同步可选今天、近 3 天或近 7 天。同步期间概览只显示进度条。结束后，任务报告显示本轮按 ID 去重的取回量，包含重叠扫描的旧记录。概览显示数据库累计条数与完整、部分覆盖的天数。按周翻页，点日期查看两路各自区间、共同区间与导入数量。今天显示共同扫描的最新截止时间，日内断档保留为多个区间。
- 自动同步默认关闭。启用时先逐路扫描服务端可用历史，每路默认最多 500 页。此后每次启动及每隔 15、30、60 或 180 分钟按两路各自的扫描进度回退 5 分钟补拉，跨午夜或关机多天也按同一规则尝试。设置按库保存在当前用户目录，最近任务结果仅在本次服务运行期间保留。关网页不会停止服务，停止服务即停止定时任务。
- 「授权历史补缺」可从本机追加 [CSV 或 JSONL](import.md#追加到现有新闻库)。仅上传有权使用的文件。导入不要求金十凭证，不推进扫描进度。
- 手动部署时仅在单用户、单进程、本机回环地址上设置 `ZHIYU_WEB_SYNC=1`，并选择非 demo 模式。默认只读部署、演示库和监听所有网卡的服务不开放同步管理。管理接口不应通过反向代理转发。首次建库前可以先打开设置，健康检查将在有可检索数据后通过。

## 数据和模型

如已有 CSV 或 JSONL 格式的资讯，可[先创建独立新闻快照](import.md)，再选用 snapshot 模式。

| ZHIYU_WEB_MODE | 数据来源 | 行为 |
| --- | --- | --- |
| demo（默认） | 进程私有的临时合成库 | 13 条手写记录，锚点 2026-11-30，退出即清理。无需密钥、模型或联网 |
| snapshot | ZHIYU_SOURCE_DB | 只读已有 SQLite 新闻库，规则和原文问答 |
| compatible | ZHIYU_SOURCE_DB | BM25 与显式配置的兼容模型服务，详见文末 |
| local | ZHIYU_SOURCE_DB | 在原有问答管线上使用向量索引与本地模型，另需安装 local-models 依赖和权重 |

非演示模式沿用桌面版的 CPI 快照配置。仅当主动设置 `ZHIYU_CPI_LIVE=1` 并配置授权后才会查询在线行情。新闻问答默认检索最近同步日向前 7 个自然日，明确的日期优先。详见[事实核验](fact-verification.md)。

服务面向单人本地使用，不含身份认证。请勿直接暴露到公网。服务端进程独占一个问答实例，串行执行检索与生成。问答请求不能指定数据库路径、模型地址或密钥。默认接受 localhost 和回环地址的 Host 头。使用可信反向代理时可通过 `ZHIYU_WEB_HOSTS` 指定逗号分隔的主机名，并配置访问控制、TLS 和限流。

## HTTP 接口

本机管理面板使用 `GET /api/sync` 读取状态，使用 `POST /api/sync/token`、`POST /api/sync/settings` 和 `POST /api/sync` 分别验证保存凭据、设置自动同步和发起手动同步。管理请求需要 `X-Zhiyu-Client: workbench`，写入还要求同源 Origin 和 JSON 请求体。同步返回 202 后轮询状态，同一时间只执行一项同步。

`POST /api/sync/import` 同样受本机管理权限保护，接收 `format`（`csv` 或 `jsonl`）和 `content`（UTF-8 文件文本），禁止指定服务器路径。同步、导入和验证互斥。

非演示库的 `GET /api/status` 在库表存在时返回 `coverage`。按日的 `status` 为 `complete`、`partial` 或 `missing`，`flash`、`news`、`intervals` 分别为两路与双路共同的左闭右开时间区间。最近一周显式列出缺失日，更早未列出的日期视为缺失。旧库记录和授权导入只提供单条证据。

```sh
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/api/status
curl -H 'Content-Type: application/json' -d '{"question":"美油和布油收盘价是多少？"}' http://127.0.0.1:8000/api/ask
curl -N -H 'Content-Type: application/json' -d '{"question":"贵金属最近行情怎么样"}' http://127.0.0.1:8000/api/ask/stream
```

- `GET /openapi.json` 提供接口契约。问题去除首尾空白后允许 1 到 512 字符，非法输入返回 422。
- `POST /api/ask` 返回原始答案、路由、证据、处理耗时、是否合成以及结构化事实或 CPI 事件。状态 `verified` 代表已逐项核对，`sourced` 代表有引用，`partial` 代表缺少部分证据，`refused` 代表拒答。拒答仍是正常结果。
- `POST /api/ask/stream` 使用 SSE。收到 `progress` 后等待一次 `result` 或 `error`，只传送经过核对的最终答案。普通请求的后端不可用错误返回 503。
- 问题和答案不会由 Web 服务持久化。返回来源采用字段白名单，不包含原始链接的查询参数。

### 宏观差值示例

在默认演示服务中询问市场预期与前值之差。

```sh
curl -H 'Content-Type: application/json' -d '{"question":"美国11月CPI同比市场预期比前值差多少个基点？"}' http://127.0.0.1:8000/api/ask
```

回答的 `route` 为 `release`，`status` 为 `sourced`。网页展示减法和原文入口。普通请求与 SSE 结果的 `comparisons` 数组均包含下列计算。

```json
{
  "left_field": "市场预期", "left_value": "3.20%",
  "right_field": "前值", "right_value": "3.00%",
  "difference": "20", "unit": "基点", "ref": 1
}
```

两侧数值保留原文精度和单位。`difference` 是左值减右值后按输出单位表示的十进制字符串，负数表示左侧较低，持平时为 `"0"`。`ref` 指向同一响应中对应的 `sources[].ref`。未计算差值或拒答时数组为空。详见[前值修正与换算](fact-verification.md#宏观发布)。

## 评测中心

网页读取随包分发的 [evaluation.json](../zhiyu_finance/web_assets/evaluation.json)。切换到个人新闻库不会改变这里展示的合成快讯，也不会自动评测个人数据。选择「只读规则」并在「基线错、本版对」中搜索 `F024`，可以对照各版的答案、引用与独立检索排序。要测量自己的代码改动，请按[本地回归步骤](CONTRIBUTING.md#本地回归)另存结果。

## 浏览器回归

使用另一个终端，在仓库根目录执行以下命令。需要先启动默认演示服务。脚本分别在 1440、1080 和 390 像素宽度下检查引用、差值算式、重新提问、日期选择、回到问答、拒答、复盘缺口以及 HTML 文本安全。可传入 --chromium 指定本机浏览器路径，或用 --screenshots 指定截图目录。

    python -m pip install playwright
    python -m playwright install chromium
    python tests/web_smoke.py

## Docker Compose

在仓库根目录运行以下命令，等待服务通过健康检查，打开 http://127.0.0.1:8000 。停止时使用最后一条命令。

    docker compose up --build -d --wait
    docker compose ps
    docker compose down

首次构建需要访问 Docker Hub 和 PyPI。运行时不需要网络、GPU、权重或授权密钥。默认只发布到宿主机回环地址。端口冲突时可在启动前设置 ZHIYU_PORT。生产镜像只安装核心依赖与 Web 依赖，进程使用 UID 10001，文件系统只读，合成数据在临时目录内生成。

GitHub Actions 为容器回归任务创建临时 `DOCKER_CONFIG`，匿名拉取公开的 Python 基础镜像，避免复用运行器上失效的登录信息。该配置仅用于当前任务，不修改开发机的登录状态。容器健康检查通过后，CI 会在容器内确认进程以非 root 用户运行且根文件系统只读，再执行浏览器测试。若日志在获取镜像令牌时出现 HTTP 429，仍可能受到 Docker Hub 的匿名请求限流。

如需使用自己的新闻库，可在本机创建以下覆盖文件，放在仓库外，替换为只读快照的绝对路径。确保快照已合并 WAL，且容器用户具有只读权限。使用 docker compose -f compose.yaml -f /path/to/override.yaml up -d --build --wait 启动。

```yaml
services:
  web:
    environment:
      ZHIYU_WEB_MODE: snapshot
      ZHIYU_SOURCE_DB: /app/news.sqlite3
    volumes:
      - type: bind
        source: /absolute/path/to/news.sqlite3
        target: /app/news.sqlite3
        read_only: true
        bind:
          create_host_path: false
```

构建上下文只包含打包必需文件。使用组织代理时，构建配置支持可选的 BuildKit secret `pip_ca`，值为组织信任的 PEM 格式 CA 包，仅在安装依赖时挂载。无需关闭 HTTPS 证书校验。

## 可选的兼容模型接口

如果本机已经运行支持 Chat Completions 的推理服务，可以用只读 SQLite、BM25 和已有模型进行开放问答。结构化查询、事件复盘等本地规则仍然优先。此模式无需安装 PyTorch 和 MiniLM。

```sh
export ZHIYU_CHAT_BASE_URL=http://127.0.0.1:11434/v1
export ZHIYU_CHAT_MODEL=your-local-model
python -m zhiyu_finance --demo --compatible --cli "WTI 原油的快讯里提到了什么行情？"
```

模型名需改为本地服务已加载的名称。Web 端另设 `ZHIYU_SOURCE_DB` 为已有新闻库的完整路径，设置 `ZHIYU_WEB_MODE=compatible` 后执行 `zhiyu-web`。演示模式、只读模式和本地 Qwen 模式均不自动启用兼容接口。容器内 127.0.0.1 指向容器自身。

- 服务地址填写到版本前缀，程序追加 `/chat/completions`。可按需设置 `ZHIYU_CHAT_API_KEY`，请勿在 URL 或仓库内写密钥。
- 使用外部地址时，**问题、召回的新闻原文和候选回答会发送到所配置的服务**。需要 HTTPS 和 `ZHIYU_ALLOW_REMOTE_MODEL=1` 同时满足。请确认具有材料传输授权，并自行确认服务费用。客户端关闭环境代理和跳转，服务出错不转发响应正文。
- 每次开放问答至多请求两次。先生成，再通过本地数字、单位、引用和可解析事实检查，最后请求审核。审核失败或输出被截断时不展示未经核对的草稿。

## 环境自检

安装后可用以下命令排查启动失败。源码目录下也可把 zhiyu-doctor 替换为 python -m zhiyu_finance.doctor 。

    zhiyu-doctor --mode demo --web
    zhiyu-doctor --mode snapshot --source personal.sqlite3 --json
    zhiyu-doctor --mode local --web
    zhiyu-doctor --mode compatible

未指定模式时读取 ZHIYU_WEB_MODE，默认为 demo。通过时退出码为 0，有未通过的检查时为 1。演示模式实际执行一次双来源查询和事件复盘。其他模式只检查数据库可读性、依赖、文件和必要配置，不下载权重、不写索引、不调用远程端点，也不验证密钥、模型推理或硬件容量。
