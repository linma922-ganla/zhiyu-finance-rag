# 知域金融 RAG

**把财经快讯变成能按日期、品种和口径提问的本地知识库。**

问一句「贵金属最近行情怎么样」→ 确认新闻覆盖日期 → 分别查黄金、白银、铂金和钯金 → 汇总查到的事实，标出缺少证据的品种。

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](#快速开始)
[![SQLite 本地存储](https://img.shields.io/badge/SQLite-local-003B57?logo=sqlite&logoColor=white)](#架构)
[![MiniLM 嵌入模型](https://img.shields.io/badge/MiniLM-embedding-176B87)](#模型准备)
[![Qwen2.5 0.5B](https://img.shields.io/badge/Qwen2.5-0.5B-6153CC)](#模型准备)
[![Tkinter 桌面界面](https://img.shields.io/badge/GUI-Tkinter-385D8A)](#建库并提问)
[![Apache-2.0 许可证](https://img.shields.io/badge/License-Apache--2.0-2E7D32)](../LICENSES/Apache-2.0.txt)

[演示](#演示) · [架构](#架构) · [关键设计](#关键设计) · [验证结果](#验证结果) · [快速开始](#快速开始) · [CPI 事件复盘](#cpi-事件复盘) · [接入金十](#接入金十) · [项目结构](#项目结构) · [开发日志](DEVLOG.md)

## 它解决什么

| 查财经快讯时遇到的问题 | 知域怎么处理 |
|---|---|
| 问的是「上证综指」，快讯标题写的是「沪指」 | 用金融词典识别同一主体，扩展全称、简称和别称，再在候选证据里匹配主体。 |
| 问「贵金属」，结果只找到黄金 | 将集合问题拆到成员，各查各的证据，缺少的成员单独列出。 |
| 想知道实际值比预期低多少，检索只返回一条快讯 | 提取同一发布项里的实际值和比较值，核对单位后计算差值，给出文字结论。 |
| 问「美国 CPI 公布后半小时，现货黄金涨了多少」 | 从财经日历确定公布时点，用分钟行情计算涨跌，并列出同时段的相关快讯。[CPI 事件复盘](#cpi-事件复盘) |
| 问了一个日期，找回来的都是相邻日期的消息 | 先检查本地库的日期覆盖。指定日期无记录或指定范围有缺口时，直接说明原因。 |

## 演示

下面是同一份合成库的终端输出节选。语料包含 13 条手写快讯和资讯，建库锚点为 `2026-11-30`，覆盖 3 个同步日，中间特意空出 `2026-11-27`。所有事件与数值均为演示用。

### ① 问一个类别，得到逐项事实

> 贵金属最近行情怎么样

```text
本地快讯关于贵金属的分项证据
• 11月29日快讯，黄金｜现货黄金收报 4182.60 美元/盎司，涨 0.35%。
• 11月29日快讯，白银｜现货白银收报 53.21 美元/盎司，涨 1.10%。
• 11月29日快讯，铂金｜现货铂金收报 1658.00 美元/盎司，跌 0.20%。
证据不足：钯金。
```

### ② 问比较结果，直接给出差值

> 美国11月CPI同比实际值比预期差多少

```text
美国11月CPI同比：实际值 3.10%，市场预期 3.20%，前值 3.00%。实际值比市场预期低 0.1 个百分点。
```

### ③ 问到日期缺口，给出明确拒答

> 2026-11-27 沪指收盘报多少点

```text
无法完整回答。所问日期没有已同步的新闻。最近同步日期为 2026-11-29（UTC+8）。
```

CLI 和桌面界面都会给出文字回答。内部问答结果中的 `sources` 保留对应证据及其发布时间、来源地址，供程序核查。

## 架构

```mermaid
flowchart TD
    A["合成演示语料 / 授权金十快讯"] --> B["本地新闻库 · SQLite"]
    B --> C["按标题和编号切分事件"]
    C --> D["MiniLM 编码正文与标题"]
    D --> E["本地事件索引"]

    Q["用户提问"] --> F{"核对所问日期的覆盖"}
    B --> F
    F -->|日期缺口| N["说明证据缺口"]
    F -->|覆盖可用| G["按问题类型寻找证据"]
    E --> G
    G -->|"发布值、编号、栏目、简报"| H["从证据提取或计算"]
    G -->|开放式问题| I["词典扩展与混合检索"]
    I --> J["Qwen 生成候选答案"]
    J --> K{"核验引用、数值、单位和内容"}
    K -->|通过| R["输出文字回答"]
    K -->|未通过| N
    H --> R
```

规模较小的本地库用 SQLite 保存新闻、同步记录和索引。嵌入、生成和审核在本机运行。常规问答读取本地数据。同步和显式启用的 CPI 在线复盘会访问金十 MCP。

## 关键设计

| 设计 | 为什么这样做 | 代码 |
|---|---|---|
| 按事件切片 | 一条收评里可能同时有指数、板块和成交额。带编号的栏目可按条目提取，保留组别和条号，查询「第 2 条」时能找到对应正文。 | [切片逻辑](../zhiyu_finance/finance_chunks.py) |
| 开放式问答支持两种证据排序 | 默认 `legacy` 按正文相似度、词项覆盖和标题相似度加权。可切换为 `bm25_rrf`，分别按 BM25 和向量打分，再合并名次。两种模式均使用当前日期范围和词典筛出的候选切片。 | [问答入口](../zhiyu_finance/finance_rag.py)、[BM25 与 RRF](../zhiyu_finance/retrieval.py) |
| 先确认主体，再汇总集合 | 「沪指」和「上证综指」可映射到同一主体。对贵金属、美股、国际油价等已配置的集合，各成员分别找证据。 | [词典与词形扩展](../zhiyu_finance/finance_query.py) |
| 规则处理可确定的问题 | 发布数据的实际值、预期值和前值来自同一条证据。编号问答和栏目问答也可直接从本地证据提取。 | [问答路由](../zhiyu_finance/finance_rag.py)、[简报提取](../zhiyu_finance/finance_news.py) |
| 查覆盖，再答题 | 同步窗口可能只覆盖请求日期的一部分。问答依据实际同步记录和时间口径决定是否拒答或标注缺口。 | [同步与覆盖](../zhiyu_finance/jin10_ingest.py) |
| 审核生成结果 | 开放式问答将召回的快讯交给本地 Qwen，随后检查引用、原文能否支持数字和单位，再由模型核验内容是否受证据支持。 | [生成](../zhiyu_finance/generator.py)、[审核](../zhiyu_finance/finance_rag.py) |

## 验证结果

各组测试的用途、运行命令、已有实测和下一轮评测计划见[测试指南](../tests/README.md)。

在 Python 3.12 和本地 MiniLM 下分别启用两种检索模式，**每种模式的 119 项测试全部通过**。固定锚点的 13 条合成快讯和资讯生成了 18 个索引分块。

| 验证项 | 范围与结果 |
|---|---|
| 单元与组件 | 101 项通过，覆盖凭证读写、同步窗口、日期解析、词形、事件切片、简报、差值计算、CPI 复盘数据校验、LangGraph 分支与补查以及快照重放。 |
| 检索排序 | 9 项通过，覆盖 BM25 词频与长度、金融代码、RRF 名次合并、候选门槛及两种模式切换。 |
| 合成库端到端 | 9 项通过，覆盖建索引、集合分项、编号提取、栏目多主体、发布值比对和证据不足时拒答。 |

```bash
python -m unittest discover -v
```

回归测试可离线运行。9 项合成库端到端测试需要本地嵌入模型，模型目录缺失时会跳过。

### 试用 BM25 与 RRF

BM25 + RRF 暂作实验选项，默认使用 `legacy`。如需复现实验，在 `config/.env` 中设置 `ZHIYU_RETRIEVAL_MODE=bm25_rrf` 并重新启动问答程序。两个模式共用同一份 SQLite 索引。 [开发日志中的决策依据](DEVLOG.md#bm25-与-rrf-的启用决策)

每次检索在已选定的候选切片内计算词频。中文用相邻双字，英文和证券代码保留完整词项，并统一全角、半角。BM25 的 `k1=1.2` 控制重复命中的增益，`b=0.75` 控制按切片长度调整的强度。向量路要求正文相似度至少为 0.23，排序时加入标题相似度和已有的主题匹配加分。关键词路要求按稀有程度加权的查询词覆盖率至少为 0.12。常规问答每路最多取前 50 个切片，按 `1 / (60 + 名次)` 累加两路贡献，再去重并限制同一新闻的入选数，最终最多给生成模型 6 个切片。

对照使用相同的 MiniLM、日期、词典和切片，每题预先指定一个能回答问题的目标切片，同时按新闻 ID 和分块位置判断命中。合成题和本地快照各 12 道。两种排序在两组上都达到前 3 命中 12/12。合成题首位命中从旧排序的 10/12 变为 8/12，2026-12-01 本地金十快照（921 个切片）从 9/12 变为 7/12。因此目前默认使用旧排序。这项小样本对照衡量证据名次，最终回答正确率需要单独评估。

```bash
python -m tests.retrieval.compare
# 本机已有对应金十快照时可运行
python -m tests.retrieval.compare --local
```

## 快速开始

需要 **Python 3.12**。在独立的 Python 3.12 环境中，从仓库根目录执行。

```bash
python -m pip install -r config/requirements.txt
```

### 模型准备

先下载嵌入模型。下面的三个演示问题使用规则和本地证据，可在装好 MiniLM 后直接运行。

```bash
hf download sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 --local-dir models/multilingual-minilm
```

需要运行开放式问答时，再下载生成模型。

```bash
hf download Qwen/Qwen2.5-0.5B-Instruct --local-dir models/qwen-05b
```

两个模型都从本地目录加载。已有权重时可用 `ZHIYU_EMBED_DIR` 和 `ZHIYU_GEN_DIR` 指定目录。纯 CPU 的 Windows 或 Linux 环境可以在安装项目依赖前先装 CPU 版 PyTorch。

```bash
python -m pip install "torch>=2.7,<3" --index-url https://download.pytorch.org/whl/cpu
```

### 建库并提问

```bash
python demo/build_demo_db.py --anchor 2026-11-30
python -m zhiyu_finance --demo --index-only
python -m zhiyu_finance --demo --cli "贵金属最近行情怎么样"
python -m zhiyu_finance --demo --cli "美国11月CPI同比实际值比预期差多少"
python -m zhiyu_finance --demo --cli "2026-11-27 沪指收盘报多少点"
```

去掉 `--anchor` 会按执行当天的日期生成新演示库。用 `python -m zhiyu_finance --demo` 打开演示桌面界面，Windows 也可用 `scripts\start.bat --demo`。旧版视频中的 `python main.py` 对应现在的 `python -m zhiyu_finance`，参数用法相同。

## CPI 事件复盘

这个入口复盘美国整体 CPI 同比公布后 1 至 60 分钟内的市场变化。它校验日期、品种和行情时间，分别计算各品种涨跌，并列出事件窗口内可用的新闻原文与证据缺口。

```bash
python -m zhiyu_finance --demo --cli "2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？"
```

这条命令使用随仓库提供的**合成快照**，安装依赖后即可离线运行。示例中，现货黄金从 4180.00 涨至 4200.90 美元/盎司（+0.50%），美元指数下跌 0.30%，纳指期货因缺少行情而标记为「证据不足」。这些数值均为演示数据。建好普通演示库后，也可把同样的问题发给桌面界面。问句请注明美国 CPI、数据所属年月或公布日期，并在时间窗口之后列出具体品种，例如「现货黄金」。

### 在线复盘的价格从哪里来

配置金十授权和 `ZHIYU_CPI_LIVE=1`，将 `ZHIYU_CPI_SNAPSHOT` 留空，去掉命令里的 `--demo`，即可用同样的问法查询在线数据。

| 要回答的问题 | 数据从哪里来、怎么用 |
|---|---|
| CPI 在什么时候公布？ | 金十财经日历（`list_calendar`）提供已公布事件的时间和实际值。无法确认事件时，复盘在查询行情前结束。 |
| 公布后半小时涨跌多少？ | 知域核对金十品种代码后，通过 `get_kline` 读取该品种的分钟 K 线。若 20:30 公布，就比较标签为 20:29 和 20:59 的两根 K 线收盘价。任一端点缺失或价格冲突，只标记该品种的缺口。 |
| 同期有哪些相关报道？ | 从本机已同步的金十快讯中选取事件窗口内的相关原文，随结果列出。即使快讯提到「黄金走高」，计算具体涨幅仍需要两端的行情价格。 |

在线查询受财经日历覆盖、约 24 小时的分钟行情回溯范围和账号支持的品种限制。复盘较早事件时，可设置 `ZHIYU_CPI_SNAPSHOT=data/cpi_review.json`，程序优先读取该文件中的日历、报价和新闻。事件的 `indicator` 为 `us_headline_cpi_yoy`，`period` 用当月第一天表示，公布时间和新闻时间须包含时区，每个品种的两端价格须采用同一口径。 [快照格式示例](../demo/fixtures/cpi_review.json)

复盘使用 LangGraph 编排。先确认 CPI 事件、行情窗口和可用品种，再并行读取各品种行情与相关快讯。在线行情缺少窗口端点或发生响应超时时，仅补查对应品种一次。目录缺品种、时间超出回溯范围或价格冲突时，直接标出缺口。每条在线行情分支使用独立的 MCP 会话，复用同一 HTTP 连接池。

```powershell
python -m unittest -v tests.cpi_workflow.test_workflow
```

## 接入金十

1. 运行 `python -m zhiyu_finance` 打开正式库。首次配置也可以从右上角的「同步 → 金十授权设置」打开。
2. 申请自己的金十 MCP Token，填入界面并点「测试并保存」。验证成功后，Windows 使用 DPAPI 加密保存。 [金十 MCP 平台](https://mcp.jin10.com/app)
3. 保存后程序请求近 7 天的数据并更新索引。界面会显示实际覆盖日期，右上角也可手动更新 1 日或近 7 日。

```bash
python -m zhiyu_finance --ingest probe
python -m zhiyu_finance --ingest sync --days 7
```

也可从环境变量或 `config/.env` 读取 Token。指定日期、文本导出、凭证优先级以及 Windows 定时任务见完整说明。 [金十接入说明](jin10-setup.md)

| 配置项 | 默认值或作用 |
|---|---|
| `ZHIYU_SOURCE_DB` / `ZHIYU_INDEX_DB` | `data/jin10.sqlite3` / `data/jin10_rag_events.sqlite3` |
| `ZHIYU_EMBED_DIR` / `ZHIYU_GEN_DIR` | `models/multilingual-minilm` / `models/qwen-05b` |
| `ZHIYU_GLOSSARY` | `data/fincuge_wordfreq/维基金融词典Top500.json` |
| `ZHIYU_GEN_DEVICE` | 自动选择设备，可手动设为 `cpu` |
| `ZHIYU_AUTO_SYNC_DAYS` | 默认 7。设为 0 可关闭桌面启动时的自动补同步。 |

配置模板随项目提供。 [环境变量模板](../config/.env.example)

## 项目结构

```text
zhiyu_finance/  桌面和命令行入口、问答、切片、检索、生成与同步
config/         Python 依赖与环境变量模板
demo/           合成语料与演示库构建脚本
data/           金融词典、本地新闻库和索引的默认目录
docs/           README、开发日志与金十接入说明
scripts/        Windows 一键启动与定时同步脚本
tests/          单元、组件及合成库端到端测试
models/         本机模型权重目录
logs/           本机运行日志目录
LICENSES/       许可证与第三方内容归属
```

## 已知限制

- **数据回溯取决于上游。** 金十列表接口有回溯边界，请求 7 天可能只得到较短的区间。当天结果以同步时刻的快照为准。
- **查询受本地覆盖约束。** 系统只能基于已有快讯回答，无法保证穷举某天的全部新闻。
- **开放式问答受模型和证据约束。** 默认生成模型为 0.5B，复杂推理可能漏掉条件或细节。审核针对给定证据执行。
- **演示数据规模有限。** 13 条合成样本用来复现行为，真实数据上的覆盖和准确率需单独验证。

## 开发记录

完整日志记录了仿生式原型、切片和词典的取舍，以及测试中发现的问题。 [开发日志](DEVLOG.md)

| 日期 | 变更 |
|---|---|
| 2026-11-30 | 发布金融版、合成演示和 Windows 启动入口。 [初始发布](https://github.com/linma922-ganla/zhiyu-finance-rag/commit/77dd80c) |
| 2026-11-30 | 增加界面内金十授权、1 日和 7 日同步与实际覆盖报告。 [同步更新](https://github.com/linma922-ganla/zhiyu-finance-rag/commit/2ee46b5) |
| 2026-12-01 | 整理 Python 包与仓库目录，统一模块启动方式。 [目录整理](https://github.com/linma922-ganla/zhiyu-finance-rag/commit/a87a324) |

## 许可与词典来源

源代码、自写文档和合成演示语料采用 Apache-2.0。金融词典采用 CC BY-SA 4.0，包含 500 条主表词条、3 条补充词条和 8 条行情关系。主表中 397 条中文释义取自中文维基百科导言首句并保留修订链接，103 条为有来源说明的模型补录。词频排名来自公开中文财经语料。 [Apache-2.0 全文](../LICENSES/Apache-2.0.txt) · [署名与来源](../LICENSES/NOTICE) · [词频方法](../data/fincuge_wordfreq/方法说明.md)
