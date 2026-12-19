# 金十数据接口接入引导

这份文档只解决一件事：**把金十的授权快讯接进本项目**。不接也能跑——仓库自带合成演示库，`python -m zhiyu_finance --demo` 全程离线。接真实数据需要你自己的金十 MCP Token。

## 1. 接口长什么样

金十对外提供的是一个标准 MCP 远程服务，不是普通的 REST API。

| 项 | 值 |
|---|---|
| 端点 | `https://mcp.jin10.com/mcp` |
| 传输 | HTTP POST，JSON-RPC 2.0；响应可能是 `application/json`，也可能是 `text/event-stream` |
| 鉴权 | 请求头 `Authorization: Bearer <TOKEN>` |
| 协议版本 | `2025-11-25`（本项目同时接受 `2025-06-18`、`2025-03-26`） |
| 会话 | 服务端若返回 `MCP-Session-Id`，后续请求需带上 |
| 本项目用到的工具 | `list_flash`（快讯）、`list_news`（资讯） |

一次完整交互是四步：`initialize` → `notifications/initialized` → `tools/list` → `tools/call`。[`jin10_ingest.py`](../zhiyu_finance/jin10_ingest.py) 里的 `Jin10` 类就是按这个顺序实现的，没有引入 MCP SDK，只依赖 `httpx`。

## 2. 申请 Token

1. 打开 <https://mcp.jin10.com/app>，点「立即体验」。
2. 用金十账号登录。登录后按钮会变成「管理TOKEN」。
3. 点「激活」，生成 Token 后一键复制。

Token 形如 `sk-...`，等同于账号在该平台的调用凭证。**不要贴进聊天、Issue、日志或提交记录**；需要再次查看时回到「管理TOKEN」页面。额度、限流与计费以平台页面为准，本项目只处理 `429`（限流/额度不足）。

## 3. 把 Token 交给程序

三种方式优先级从高到低：环境变量 → 界面保存的 DPAPI 文件 → `scripts/setup_jin10.ps1` 写的 CLIXML。程序启动时按这个顺序取第一个非空值，读到 CLIXML 会自动转存成 DPAPI 文件，之后不再调用 PowerShell。

### 3.1 界面里点几下（推荐给日常使用）

```bash
python -m zhiyu_finance
```

第一次运行、还没凭证时会自动弹出「接入金十数据」；也可以随时从右上角 **同步 ▾ → 金十授权设置…** 打开。填 Token 后点「测试并保存」，程序先握手、各取一页验证，**通过才落盘**，失败会在对话框里说明原因（401／缺接口／连接超时）。

保存成功后会**立刻自动同步服务端可用历史并重建索引**。已配置时桌面启动会增量补拉，设 `ZHIYU_AUTO_SYNC_DAYS=0` 可关闭启动同步。也可以按需手动更新。

| 菜单项 | 等价命令 |
|---|---|
| 更新 1 日数据 | `python -m zhiyu_finance --ingest sync --days 1` |
| 更新近 3 日数据 | `python -m zhiyu_finance --ingest sync --days 3` |
| 更新近 7 日数据 | `python -m zhiyu_finance --ingest sync --days 7` |

界面保存的位置是 `%LOCALAPPDATA%\ZhiyuRag\Jin10\token.bin`（Windows DPAPI，仅当前账户可解）。它和下面 `scripts/setup_jin10.ps1` 的 `token.clixml` 是两份独立文件，能同时存在，读取时以 `token.bin` 为先。

### 3.2 用 `scripts/setup_jin10.ps1`（需要每天定时同步时）

```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup_jin10.ps1
```

脚本会依次做四件事：

1. `Read-Host -AsSecureString` 隐藏输入（不进 PowerShell 历史、不回显）；
2. 先跑一次 `probe`，**连通且能读到两个工具才继续**，避免存下一个错 Token 后定时任务天天失败；
3. 用 Windows DPAPI 加密后写入 `%LOCALAPPDATA%\ZhiyuRag\Jin10\token.clixml`——只有当前 Windows 用户能解开；
4. 注册计划任务 `ZhiyuRag-Jin10-Daily`，默认每天 **07:10 本地时间**增量同步，并立刻先跑一次。

之后日常只用这三个模式：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup_jin10.ps1 -Mode Probe    # 只测连通
powershell -ExecutionPolicy Bypass -File scripts/setup_jin10.ps1 -Mode Run      # 手动同步一次
powershell -ExecutionPolicy Bypass -File scripts/setup_jin10.ps1 -Mode Status   # 看凭证/库/计划任务/上次结果
```

常用参数：

| 参数 | 作用 |
|---|---|
| `-Python "D:\envs\py312\python.exe"` | 指定解释器；不传则用 PATH 上的 `python`，并在注册任务时存成绝对路径 |
| `-At 07:10` | 计划任务时间（24 小时制，本地时区） |
| `-MaxPages 500` | 每路独立的安全分页上限，命令行对应 `--max-pages` |
| `-Direct` | 默认直连，忽略系统代理。使用系统代理可运行 Python 命令并指定 `--proxy` |
| `-Date 2026-11-29` | 配合 `-Mode Run` 补指定日期 |
| `-Days 7` | 配合 `-Mode Run` 重取最近 N 天（含今天）；与 `-Date` 互斥 |

日志在 `%LOCALAPPDATA%\ZhiyuRag\Jin10\sync.log`，每次运行追加一段带时间戳的输出。

如果旧版已经注册了计划任务，在 Windows「任务计划程序」中打开 `ZhiyuRag-Jin10-Daily`，编辑「操作」，把 `-File` 指向现在的 `scripts/setup_jin10.ps1` 的绝对路径，保留其余参数。也可以重新运行上面的配置命令注册任务。

### 3.3 手动：环境变量

不想用计划任务，就把 [`config/.env.example`](../config/.env.example) 复制到同目录并命名为 `config/.env`：

```
JIN10_MCP_TOKEN=sk-你的token
```

旧版已在根目录保存 `.env` 的用户，更新后请把它移到 `config/.env`。新路径由 Git 忽略。

或者只对当前终端生效：

```powershell
$env:JIN10_MCP_TOKEN = "sk-你的token"
```

`config/.env` 由 [`config.py`](../zhiyu_finance/config.py) 里的 `load_dotenv()` 读取。Token 只走环境变量或加密文件，不接受命令行参数——这样它不会出现在进程列表、shell 历史和 Git 提交里。

## 4. 先 probe，再 sync

```bash
python -m zhiyu_finance --ingest probe
```

`probe` 做的事比“ping 一下”多：

- 完成 MCP 握手并核对协议版本；
- 拉全量 `tools/list`（含分页），确认账号至少有 `list_flash` 和 `list_news`；
- 各取一页，逐条跑 `normalize()` 校验——时间必须带时区、原文链接必须是 `jin10.com` 或其子域的 HTTPS。

成功时输出类似：

```
list_flash 可读，首批 20 条。
list_news 可读，首批 20 条。
```

确认无误后再同步：

```bash
python -m zhiyu_finance --ingest sync                    # 首次扫描可用历史，之后按各路进度补拉
python -m zhiyu_finance --ingest sync --date 2026-11-29  # 只同步某一天
python -m zhiyu_finance --ingest sync --date 2026-11-30  # 同步当天，写入的是当日快照
python -m zhiyu_finance --ingest export --date 2026-11-29 # 把某天导出成 JSON 行，便于核对
```

同步结果会打印起点、终点、两个源各取了多少条、翻了几页、为什么停，以及写了几个文本文件。

今天按 UTC+8 记录截至扫描开始时的覆盖。快讯与资讯分别计算，较早的截止时间决定本轮共同终点。返回条数含重叠记录，和数据库净增量可能不同。命令行结果的 `days_marked` 只计本轮整日共同覆盖，`total_articles` 为本地累计条数。升级后请先安装当前 `config/requirements-core.txt` 中的依赖，包含用于保护分页断点的 cryptography。

## 5. 数据落在哪、怎么增量

| 产物 | 位置 | 说明 |
|---|---|---|
| 新闻库 | `data/jin10.sqlite3` | 保留 `articles`、`sync_days`，增设扫描进度、区间和断点表 |
| 索引库 | `data/jin10_rag_events.sqlite3` | 由新闻库编码生成，可随时删除重建 |
| 按日文本 | `data/jin10_flash_text/YYYY-MM-DD.txt` | 快讯原文，方便肉眼核对 |

几条容易踩错的规则：

- **自动更新**。首次为每路逐页取到服务端末页。成功后将各路开始扫描的时刻记入 `jin10_heads`，后续从该时刻回退 5 分钟。按 ID 去重，翻到严格早于下界的记录才提前停止，避免漏掉同秒跨页条目。手动 `--days N` 含今天，`--date` 只取指定日，两者都不推进自动进度。
- **历史与覆盖**。库中已有记录长期保留。`sync_days` 用于按日期查询，旧记录继续可读。`jin10_spans` 只合并相接或重叠的可证区间，按 UTC+8 切日。同一凭据下两路共同区间覆盖整个自然日才算完整，允许中间整天没有新闻。首尾不足一天、其中一路没有证据、导入记录或旧库记录单独存在时只算部分。没有记录也没有可证区间则为缺失。
- **末页**。若触及 `has_more=false`，最早只能证明到该路最后一条的发布时间。空列表且没有任何时间边界时不推定整天无新闻。请求范围外更早的记录可以证明已越过下界。
- **断点**。每页校验后将暂存记录与游标用 AES-GCM 加密存入 `jin10_pending`。由当前凭据和库内随机盐派生密钥，绑定库路径、窗口、自动进度和上限。断线或限流时从中断起算 10 分钟，强制退出按最后一次成功暂存计时。恢复沿用原扫描截止时间，新消息留给下次增量。过期、损坏、跨日窗口变化或换凭据均安全回退。下次同步时清理过期断点。加密仅保护暂存数据，正式库和归档请自行保管。
- **安全上限**。默认每路 500 页，触顶且仍需翻页时整轮失败。两路都成功才将记录、覆盖区间和进度在同一事务中提交。HTTP 或 MCP 限流和读取中断均不会推进进度。正常 SSE 应答读到结束以便复用连接，最长等待匹配事件 90 秒，匹配后再等至多 0.5 秒收尾。
- **合并**。官方记录以来源、类别和 ID 为键。导入记录与官方记录的时间、类别、标题和正文都相同时优先保留官方 ID 和原文链接。[授权历史导入](import.md#追加到现有新闻库)不会把断档标成完整。
- 时间一律转成 UTC+8 存储，`market_date` 就是转换后的自然日。

## 6. 接口契约与代码的对应关系

| 工具 | 入参 | 返回 | 本项目怎么用 |
|---|---|---|---|
| `list_flash` | `cursor`（可选） | `data.items[]`：`id`、`title`、`content`、`time`、`url` | `content` → 正文；`title` 常为空 |
| `list_news` | `cursor`（可选） | `data.items[]`：`id`、`title`、`introduction`、`time`、`url` | `introduction` → 正文 |
| 两者共有 | — | `data.has_more`、`data.next_offset` | 翻页依据 |
| `tools/call` 外层 | — | `structuredContent.status == "200"` | 非 200 视为业务失败 |

几个实现细节，改代码前值得知道：

- **游标字段名**官方文档示例写的是 `next_offset`，部分客户端文档写作 `next_cursor`，本项目的 `collect()` 两个都认。
- **缺 `url` 时**按 `id` 拼：快讯 `https://flash.jin10.com/detail/{id}`，资讯 `https://xnews.jin10.com/details/{id}`。
- **链接域名校验**是硬的：非 `jin10.com` / `*.jin10.com` 的 HTTPS 链接直接报错。这是为了防止第三方内容混进证据链，别轻易放宽。
- **顺序校验**是硬的：接口必须按发布时间倒序返回，一旦发现时间回跳就报错，否则无法确认“已经翻过了目标区间”。
- `normalize()` 校验时间与原文链接，错误消息不回显接口内容或分页游标。

## 7. 已知边界

- **上游回溯范围会变化**。例如快讯 118 页和资讯 4 页都到末页，跨 3 个日期时仍可能只有中间一天完整。页数和日期数都不能推算固定保留时长。请求近 7 天不保证能取回 7 天。
- 关机期间的缺口会在启动时尝试补拉。已超出列表范围的缺口会保留。较晚补发且早于重叠区间的新闻需要手动重扫或导入有权使用的历史文件。
- **计划任务不会自动重建索引。** 同步只写新闻库，索引在下次问答/建库时按指纹增量更新；也可以手动 `python -m zhiyu_finance --index-only`。
- **限流。** 触发 `429` 时本次同步不提交任何数据，退出码非 0，`sync.log` 里有记录。等一会儿再跑，别用循环硬重试。

## 8. 故障对照

| 现象 | 原因 | 处理 |
|---|---|---|
| `401` / `403`，提示核对 Token | Token 错、过期、被重置，或账号没有该工具权限 | 回平台重新复制 Token，重跑 `-Mode Setup` |
| `429` | 限流或额度不足 | 降低同步频率 / 等额度恢复 |
| `连接失败`（已重试三次） | DNS、代理、防火墙 | 加 `-Direct` 试直连；仍失败就检查网络出口 |
| `等待金十响应超时` | 网络慢或服务端拥塞 | 稍后重试；不要缩短 timeout |
| `当前账号缺少接口：list_flash` | 账号权限不含快讯 | 在平台确认已开通对应数据 |
| `缺少有效的下一页游标` | 接口翻页字段改版 | 看第 6 节，补上新的游标字段名 |
| `接口返回了非金十 HTTPS 原文链接` | 返回了第三方链接 | 不要放宽校验，先确认数据来源 |
| `接口返回了没有时区的新闻时间` | 时间字段格式变化 | 按实际返回修正 `normalize()`，不要本地补时区 |
| 计划任务显示上次结果非 0 | 见 `sync.log` 最后一段 | 先 `-Mode Probe` 定位是凭证还是网络 |

退出码约定：成功 `0`，任何失败 `1`。脚本刻意不在错误信息里打印响应体，避免把 Token 或授权内容带进日志。

## 9. 合规提醒

- 同步下来的 `data/*.sqlite3`、`data/jin10_flash_text/*.txt` 都属于**授权内容**，不要提交、不要公开分发、不要打包进 Release。`.gitignore` 已经排除，但换目录或用 `--source` 指到别处时自己要留意。
- 每条证据都保留 `source_url`，答案里逐条列出——这既是产品特性，也是使用授权数据时应有的可追溯性。
- Token 如果曾经出现在聊天记录、截图或旧日志里，去平台重置一次，然后重跑 `-Mode Setup`。

## 10. 接入自检清单

- [ ] 平台已激活 Token，且账号能看到 `list_flash`、`list_news`
- [ ] `python -m zhiyu_finance --ingest probe` 两个源都返回「可读」
- [ ] `python -m zhiyu_finance --ingest sync` 输出里有合理的条数与停止原因
- [ ] `python -m zhiyu_finance --index-only` 正常完成，分块数大于 0
- [ ] 问一个昨天的问题，答案抬头写明同步日期范围，结尾有原文链接
- [ ] 问一个没同步过的日期，得到「所问日期没有已同步的新闻」而不是编造
- [ ] `git status` 里看不到 `config/.env`、`data/*.sqlite3`、`data/jin10_flash_text/`
