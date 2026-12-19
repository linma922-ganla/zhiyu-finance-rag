# 导入自己的新闻

`zhiyu-import` 从本地 CSV 或 JSONL 创建独立的 SQLite 快照。读取不需要联网。请只导入自己有权处理的文本，并将原始文件和数据库放在仓库之外。

先按照[工作台安装说明](web.md)安装当前源码。下面的 CSV 仅包含虚构数据，保存为 UTF-8 编码的 `news.csv`。

```csv
published_at,title,text,feed
2028-04-03T15:10:00+08:00,沪指收盘,沪指收报 3012.98 点，涨 0.65%。,flash
2028-04-03T16:30:00+08:00,布油收盘,布伦特原油收报 66.15 美元/桶。,flash
```

也可使用 JSONL，每行一个对象。例如以下一行。

```json
{"published_at":"2028-04-03T08:30:00Z","text":"布伦特原油收报 66.15 美元/桶。"}
```

| 字段 | 要求 |
| --- | --- |
| published_at | 必填，包含时区的 ISO 8601 发布时间，转换为 UTC+8 后划分发布日期 |
| text | 必填，非空正文，最多 32000 字符 |
| title | 可选，最多 300 字符 |
| feed | 可选，flash（默认）或 news |

在私人工作目录内执行以下命令，数据库名称必须尚未使用。

```sh
zhiyu-import news.csv --out personal.sqlite3
zhiyu-finance --lightweight --source personal.sqlite3 --cli "2028-04-03 布油收盘价是多少？"
```

使用浏览器提问时，在同一目录执行以下命令，然后打开 [本地工作台](http://127.0.0.1:8000)。

```sh
ZHIYU_SOURCE_DB="$PWD/personal.sqlite3" ZHIYU_WEB_MODE=snapshot zhiyu-web
```

在 Windows PowerShell 中使用以下命令。

```powershell
$env:ZHIYU_SOURCE_DB = (Resolve-Path personal.sqlite3).Path
$env:ZHIYU_WEB_MODE = "snapshot"
zhiyu-web
```

- 文件上限为 16 MiB。按发布时间、标题、正文、类别去重。遇到字段、编码或日期错误会停止整批导入。成功后才通过同目录硬链接生成目标文件，文件系统需支持硬链接。默认新建模式下已有文件与软链接均不会被覆盖。
- 快照只代表文件内的记录，不代表全天完整新闻。如需保持独立快照，请勿将该路径用于金十同步。
- 默认 `snapshot` 通过规则和原文查证，不会调用外部生成服务。若要严格离线，也请保持 `ZHIYU_CPI_LIVE` 未启用。导入材料按原文保存在磁盘，应用不额外加密数据库。

## 追加到现有新闻库

需要补充授权历史时，在本机工作台的「数据概览」选择「导入历史」。也可在本地运行以下命令，先将目标路径替换为自己的新闻库。

```sh
zhiyu-import news.csv --out data/jin10.sqlite3 --merge
```

`--merge` 复用上述格式校验，整批在一个事务中追加。目标不存在时会创建。重复导入按 UTC+8 发布时间、类别、标题和正文去重，匹配已有金十记录时保留官方记录。导入数据使用 `local:` 标识，金十接口数据使用 `jin10:` 标识。内容有差异的两条消息可能同时保留。导入只补充可查询的记录，不改变任何扫描进度或完整覆盖区间。命令行导入后在工作台点「刷新」。
