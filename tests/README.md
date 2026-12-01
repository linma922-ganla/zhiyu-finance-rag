# 知域金融问答测试

在仓库根目录用项目的 Python 环境运行。常规回归命令为 `python -m unittest discover -v`。9 项合成库问答用例需要本地 MiniLM，缺模型时会跳过；凭证加密用例中有一项限 Windows。

## 已有回归

| 目录 | 用例数 | 验证内容 |
|---|---:|---|
| [ingestion](ingestion/) | 43 | 金十同步日期窗口、历史覆盖缺口、重复入库、凭证读写及脱敏 |
| [retrieval](retrieval/) | 30 | 标题与编号切片、词典别称与集合展开、金融代码匹配、BM25 打分与 RRF 合并排名 |
| [answers](answers/) | 26 | 日期范围、简报、发布值差、单位、证据不足，以及固定语料建库后的实际问答 |
| [jin10_pydantic](jin10_pydantic/) | 15 | CPI 问句与快照校验、时间与价格格式、品种和事件范围、行情端点冲突、采集重试后的重放与独立核算 |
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

## CPI 事件采集与重放

```powershell
$question = "2026年11月美国CPI公布后30分钟，现货黄金、美元指数和纳指期货怎么走？"
python -m tests.jin10_pydantic.check_event_replay --replay demo/fixtures/cpi_review.json $question
python -m tests.jin10_pydantic.check_event_replay --capture $question
```

在线采集使用本机金十授权，沿正式问答流程收集已确认的日历事件、各品种最后一次读取的分钟线和窗口内快讯。找到事件后会打印本地快照路径，并离线重放；以后可把该路径传给 `--replay`。核对逻辑直接读每根分钟线，独立计算两个端点和涨跌幅，并按品种核对答案中的时间、价格、单位及缺口。退出码 0 表示至少一个品种通过且其余缺口核对无误，2 表示缺少事件、授权或全部有效端点；校验异常时执行失败。 [采集与重放脚本](jin10_pydantic/check_event_replay.py)

本次真实金十日历没有匹配的已公布事件，在线闭环 **SKIP**。合成快照重放验出了黄金 +0.50%、美元指数 −0.30%，并识别纳指期货缺行情。采集中遇到超时后保留补查结果的行为另有模拟回归。真实完整行情仍需在有授权且分钟线尚可回溯的公布窗口验证。
