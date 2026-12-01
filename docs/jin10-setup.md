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

保存成功后会**立刻自动同步最近 7 天并重建索引**。之后日常只用菜单里的两项：

| 菜单项 | 等价命令 |
|---|---|
| 更新 1 日数据 | `python -m zhiyu_finance --ingest sync --days 1` |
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
| `-MaxPages 100` | 单次同步的分页上限 |
| `-Direct` | 忽略系统代理直连；公司网络有透明代理或抓包工具时用得上 |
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
python -m zhiyu_finance --ingest sync                    # 同步到「昨天」（UTC+8），并重取昨天整日
python -m zhiyu_finance --ingest sync --date 2026-11-29  # 只同步某一天
python -m zhiyu_finance --ingest sync --date 2026-11-30  # 同步当天，写入的是当日快照
python -m zhiyu_finance --ingest export --date 2026-11-29 # 把某天导出成 JSON 行，便于核对
```

同步结果会打印起点、终点、两个源各取了多少条、翻了几页、为什么停，以及写了几个文本文件。

**为什么要盯住「昨天」而不是「今天」**：新闻按自然日归属，当天的数据在当天永远是不完整的。默认终点取昨天，是为了每次运行都把昨天从头重取一遍，拿到收盘之后的完整一天。今天的数据只能作为快照——显式 `--date` 指定当天才有，答案抬头会标「当日快照（同步于 HH:MM）」。想做当天问答，就在傍晚再挂一次同步；第二天的例行同步仍会把这一天补全。

## 5. 数据落在哪、怎么增量

| 产物 | 位置 | 说明 |
|---|---|---|
| 新闻库 | `data/jin10.sqlite3` | 两张表：`articles`、`sync_days` |
| 索引库 | `data/jin10_rag_events.sqlite3` | 由新闻库编码生成，可随时删除重建 |
| 按日文本 | `data/jin10_flash_text/YYYY-MM-DD.txt` | 快讯原文，方便肉眼核对 |

几条容易踩错的规则：

- **增量起点**取 `sync_days` 中小于目标日的最大日期 + 1，因此目标日（默认昨天）总会被整日重取一遍，不会因为前一天同步过就跳过。库里有 11-28、目标是 11-29，就只同步 11-29。
- **`sync_days` 会为区间内每一天写一行，即使那天一条新闻都没有。** 这正是问答能说出「所问日期没有已同步的新闻」而不是瞎猜的原因。
- **停止条件只有两个**：翻到早于目标区间的记录（`reached_earlier_date`），或服务端 `has_more=false`（`server_end`）。到 `--max-pages` 仍未读完会直接报错，不写库。
- 两个源都读完才统一入事务，`articles` 按 `id` 幂等 upsert，重复跑不会产生重复记录。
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
- `normalize()` 不猜字段：缺 `time` 就把实际返回的字段名打进错误信息，方便接口改版时快速定位。

## 7. 已知边界

- **`list_flash` 顺翻约两天就 `has_more=false`。** 所以首次接入只能拿到最近两天；更早的日期即使 `--date` 指定也大多取不到。`search_flash` 能查到更早的单条，但有结果上限且不能翻页，本项目没有用它做全量回溯。
- **默认不碰当天。** 例行同步的终点是昨天；当天只有显式 `--date` 才会写入，且是快照，抬头会标「当日快照（同步于 HH:MM）」。所以早上问「今天」通常无数据可答，这是设计选择，不是故障。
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
