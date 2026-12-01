# 知域金融问答测试

在仓库根目录用项目的 Python 环境运行。常规回归命令为 `python -m unittest discover -v`。9 项合成库问答用例需要本地 MiniLM，缺模型时会跳过；凭证加密用例中有一项限 Windows。

## 已有回归

| 目录 | 用例数 | 验证内容 |
|---|---:|---|
| [ingestion](ingestion/) | 45 | 金十同步日期窗口、历史覆盖缺口、重复入库、凭证读写及脱敏、日期与索引覆盖、时间戳偏差 |
| [retrieval](retrieval/) | 30 | 标题与编号切片、词典别称与集合展开、金融代码匹配、BM25 打分与 RRF 合并排名 |
| [answers](answers/) | 29 | 日期范围、简报、发布值差、单位、证据不足、固定语料问答，以及错误引用与排行评分 |
| [jin10_pydantic](jin10_pydantic/) | 16 | CPI 问句与快照校验、时间与价格格式、品种和事件范围、行情端点覆盖与冲突、采集重试后的重放与独立核算 |
| [cpi_workflow](cpi_workflow/) | 5 | LangGraph 并行取证、按品种补查一次、不可恢复的缺口、事件无法确认时提前结束 |

## 单独运行的评测

| 入口 | 输入与判定 |
|---|---|
| `python -m tests.retrieval.compare` | 用 12 道合成题比较旧排序和 BM25 + RRF，按新闻 ID 和切片位置判断首位、前三、前六命中和 MRR@6。加 `--local` 使用本机 2026-12-01 快照的另一组 12 题。 [脚本](retrieval/compare.py) |
| `python -m tests.answers.check_answer_quality` | 在临时库中加载固定合成语料。通过正常问答入口，用本地生成模型回答 WTI 收盘价，核对数值、单位、引用切片及是否串用布伦特价格；另问缺行情的钯金，检查拒答。需要配置本地 MiniLM 和 Qwen，断言失败时返回非零退出码。 [脚本](answers/check_answer_quality.py) |
| `python -m tests.jin10_pydantic.run_live_checks` | 使用本机授权，实查金十日历、分钟线和已同步快讯，并检查异常输入与证据缺口。结果写入本机的 `tests/jin10_pydantic/artifacts/`。运行前需准备本地新闻库和模型。 [实测说明](jin10_pydantic/README.md) |

已有的排序对照中，合成题和本地快照各 12 题，两种排序均全部进入前三。切换为 BM25 + RRF 后，首位命中分别从 10 降至 8、从 9 降至 7。2026-12-01 的本地金十检查报告记录 14 项通过、1 项跳过；后来重试在线 CPI 复盘时，当前日历缺少匹配事件，验证到了提前结束分支。完整行情计算已用合成快照验证。 [排序决策](../docs/DEVLOG.md#bm25-与-rrf-的启用决策)

## 跨日期答案与问法对照

在配置好本地 MiniLM 和 Qwen 的环境中，从仓库根目录各启动一个独立进程。默认用同一份新编合成语料建临时库，输出包含逐题答案和用时的 JSON。加 `--local` 改测本地金十库中的指定新闻，其输出含授权内容，应保存在忽略的 `tests/answers/artifacts/` 中。

```bash
python -m tests.answers.evaluate_holdout --mode legacy
python -m tests.answers.evaluate_holdout --mode bm25_rrf
python -m tests.answers.evaluate_holdout --local --mode legacy
python -m tests.answers.evaluate_holdout --local --mode bm25_rrf
```

合成语料覆盖三个交易日，另设一个未同步日。黄金和 WTI 各用全称、简称、代码和口语询问同一事实。可答题按预标的数值、单位、可接受新闻 ID 和混淆项评分，缺证据题须拒答且没有引用。每道题使用正常问答入口；经过通用检索时记录正确证据名次，规则直答时该字段为空。脚本输出质量指标，答错题目也会完整记录。 [题目和评分规则](answers/evaluate_holdout.py) · [合成语料](answers/fixtures/holdout_news.json)

| 2026-12-01 实测 | 默认排序 | BM25 + RRF |
|---|---:|---:|
| 合成可答题通过 | 9/11 | 9/11 |
| 可答题误拒 | 0/11 | 0/11 |
| 缺证据题错误作答 | 0/3 | 0/3 |
| 合成题合计通过 | 12/14 | 12/14 |
| 金十快照的跨日可答题通过 | 5/5 | 5/5 |

两种模式都在「美油」的简称和口语问法上报出布伦特的 74.22 美元/桶。正确的 WTI 证据已排第 2，实际引用却指向布伦特。金十快照的 5 道题覆盖两个交易日的澳洲股指收盘点位、日本新屋开工和韩国进出口年率，均为可答题。这一小样本中的多种问法共享同一事实，结果只作回归基线。 [默认模式逐题结果](answers/results/legacy.json) · [实验模式逐题结果](answers/results/bm25_rrf.json)

在本机 `pytorch_env` 使用 multilingual MiniLM 与本地 Qwen 1.5B，建好索引后连续两次问同一条 WTI 问题。默认模式首问总耗时 6.35 秒，其中检索 0.019 秒、生成 5.78 秒、审核 0.108 秒。紧接着再问总耗时 0.42 秒。首问包含生成模型首次加载，已预热的嵌入和建索引耗时另计。每种模式各取一次首问和一次复问，这一对观测不能用来推断稳定延迟。

## 证据、数据覆盖与响应速度

配置本地 MiniLM 和 Qwen 后在仓库根目录运行。每次性能测试单独启动一个 Python 进程。每个命令的标准输出都是 JSON，可保存到各组的 `results/` 目录。

```bash
python -m tests.answers.evidence_metrics --mode legacy
python -m tests.answers.evidence_metrics --mode bm25_rrf
python -m tests.ingestion.freshness --local --live
python -m tests.performance.response_time --mode legacy --samples 20 --concurrency 2
python -m tests.performance.response_time --mode bm25_rrf --samples 20 --concurrency 2
```

- **检索质量**。Hit@K 统计前 K 个结果中至少出现一个标注证据的题目比例，Recall@K 统计每题找齐了多少标注证据，再按题取平均。不同编号的同一篇新闻按切片分别计数，同一切片重复命中只算一次。MRR@6 取首个正确切片排名的倒数再按题平均。用 3 道需要多条证据的合成题直接测检索器，并另外用正式入口测最后答案，因为正式入口在这些题上可能使用规则路径。 [评分脚本](answers/evidence_metrics.py)
- **事实、引用与完整性**。预标 11 条数值事实，按主体、指标或涨跌方向、数值、单位和引用切片核对。事实支持率以输出的数值陈述为分母，引用正确率以陈述和所附引用的配对数为分母。整题完整要求覆盖全部标注事实，且输出事实和引用均正确。评分器面向这三道题的数值表达和模板。 [默认排序](answers/results/evidence_legacy.json) · [BM25 + RRF](answers/results/evidence_bm25_rrf.json)
- **日期、品种与入库延迟**。可检索日期必须有同步标记和至少一条可查询的新闻。目标覆盖以预先标注的日期和品种或指标为单位，查询索引中是否包含对应的新闻 ID。`--local` 只读现有 SQLite 快照。`--live` 使用本机授权同步当天到临时库，再走正式建索引逻辑，按新闻 ID 去重，测发布时间到确认进入可查询索引的时长，并单报同步和建索引阶段耗时。该时长包含启动同步前的新闻等待时间，只代表这一批，生产运行期间的首次入库时刻尚无历史记录。 [数据测试](ingestion/freshness.py)
- **响应速度与资源**。在固定的 13 条合成消息索引上，测 WTI 生成式问答、CPI 发布值差规则题、缺同步日拒答。首问在索引已建好的情况下包含问答实例首次加载嵌入、生成模型首次加载。预热后，每种题在并发 1 和 2 各跑 20 次。报告记录 P50、P95、每秒成功请求数、单请求平均进程 CPU 时间及 PyTorch 峰值 GPU 分配量。延迟从工作线程开始处理计时，吞吐用整批总耗时。测量范围为本地 Python 问答入口和答案格式化。 [性能脚本](performance/response_time.py) · [默认排序](performance/results/legacy.json) · [BM25 + RRF](performance/results/bm25_rrf.json)

两种模式都支持了 11/11 条数值陈述，引用正确 11/11，3/3 道题的回答完整。独立检索器的 Hit@1、Hit@3、Hit@6 均为 2/3，平均 Recall@1 为 27.8%，Recall@3 和 Recall@6 均为 66.7%，MRR@6 为 0.667。这 3 道题在两种模式下的逐题排名指标完全一致，样本无法判定 BM25 + RRF 是否改善检索。前六个结果均未召回编号报表题的目标切片，正式问答通过编号提取规则取到了证据。

合成库测得可检索日期 3/4、目标品种 3/4，识别了缺同步日与钯金缺证据。本地金十快照的指定日期为 4/4，1,292 条非空记录均进入索引，5 个预标目标均有证据。2026-12-02 01:49（UTC+8）的独立临时库抓到 73 条快讯、0 条资讯。快讯发布到确认可检索的 P50/P95 为 69.2/99.0 分钟，包含本次开始前的积压，同步和建索引读回分别用 30.19 秒和 1.99 秒。 [数据实测](ingestion/results/freshness.json)

2026-12-02 使用 Windows、Intel Core i7-13650HX、RTX 4070 Laptop GPU、本地 MiniLM 和 Qwen 1.5B。两轮最终测速各通过 120 次预热后请求和 1 次首问，PyTorch 峰值显存分配约 3.83 GiB。

| 场景 | 默认排序 | BM25 + RRF |
|---|---:|---:|
| 生成式问答首问 | 9.86 秒 | 22.92 秒 |
| 生成式问答，并发 1，P50/P95 | 1.11/1.16 秒 | 3.04/3.20 秒 |
| 生成式问答，并发 2，P50/P95 | 3.65/3.78 秒 | 4.09/4.58 秒 |
| 生成式问答，并发 1/2，成功请求每秒 | 0.90/0.57 | 0.37/0.51 |
| CPI 发布值差，并发 1，P50/P95 | 2.3/3.1 毫秒 | 12.3/13.7 毫秒 |
| 日期拒答，并发 1，P50/P95 | 1.6/2.0 毫秒 | 8.7/9.7 毫秒 |

默认排序曾出现一次首问 `OSError`，同批 120 次热请求全部成功。随后在新进程复测，首问成功。第一次运行只记录了异常类型，原因未能定位，脚本现会同时把堆栈输出到标准错误。两种模式各留一轮测速，规则题和拒答也出现耗时波动，表中差值只能作为本机观测。

## CPI 事件采集与重放

```powershell
$question = "2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？"
python -m tests.jin10_pydantic.check_event_replay --replay demo/fixtures/cpi_review.json $question
python -m tests.jin10_pydantic.check_event_replay --capture $question
```

在线采集使用本机金十授权，沿正式问答流程收集已确认的日历事件、各品种最后一次读取的分钟线和窗口内快讯。找到事件后会打印本地快照路径，并离线重放；以后可把该路径传给 `--replay`。核对逻辑直接读每根分钟线，独立计算两个端点和涨跌幅，并按品种核对答案中的时间、价格、单位及缺口。退出码 0 表示至少一个品种通过且其余缺口核对无误，2 表示缺少事件、授权或全部有效端点；校验异常时执行失败。 [采集与重放脚本](jin10_pydantic/check_event_replay.py)

本次真实金十日历没有匹配的已公布事件，在线闭环 **SKIP**。合成快照有 4/6 个有效分钟线端点，2/3 个品种有完整起止价格。重放验出了黄金 +0.50%、美元指数 −0.30%，并识别纳指期货缺行情。同一分钟存在相互冲突的价格时，该端点视为缺失。采集中遇到超时后保留补查结果的行为另有模拟回归。真实完整行情仍需在有授权且分钟线尚可回溯的公布窗口验证。
