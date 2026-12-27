# 知域金融 RAG 开发与贡献指南

[项目首页](README.md) · [架构与运行模式](README.md#架构) · [开发日志](DEVLOG.md) · [测试索引](../tests/README.md) · [打包和发布](releasing.md)

**有一道财经问题想试？** 按你平时看盘或写晨报的说法提问，再写一句你希望答案交代什么。例如，“昨天美油收多少？”可以补充你关心的是哪一天、哪个合约，以及要收盘价还是结算价。如果知域已经给过答案，附上答错的那一句和它引用的品种，其他人就能复查。[提交一道真实问题](https://github.com/linma922-ganla/zhiyu-finance-rag/issues/new?template=question.yml)

## 不写代码也能帮忙

打开 [人工标注招募 #10](https://github.com/linma922-ganla/zhiyu-finance-rag/issues/10)，任选一道虚构的金融题，按「题号｜判断｜证据和一句理由」回复。判断可填通过、不通过或待讨论。只需 GitHub 账号。也可以只报名参加后续独立标注。遇到错引、拒答或部分回答时，见[人工标注速查表](annotation.md)。

## 第一次提交代码

从 [good first issue](https://github.com/linma922-ganla/zhiyu-finance-rag/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22) 里选一个问题，或先在 Issue 里说明可复现的输入与预期结果。Fork 仓库，克隆自己的副本并新建分支。

在仓库根目录创建 **Python 3.12** 虚拟环境。Linux 和 macOS 可执行以下命令。

```sh
python3.12 -m venv ../zhiyu-venv
source ../zhiyu-venv/bin/activate
```

Windows PowerShell 使用 `py -3.12 -m venv ..\zhiyu-venv` 和 `..\zhiyu-venv\Scripts\Activate.ps1`。激活后从源码运行，修改代码即可复测，无需反复安装包。

```sh
python -m pip install -r config/requirements-core.txt
python -m unittest -v tests.retrieval.test_finance_query
python -m zhiyu_finance --demo --lightweight --cli "美国11月CPI同比市场预期比前值差多少个基点？"
```

最后一条命令应答出「市场预期比前值高 20 个基点」。演示使用临时 SQLite 库，退出时清理。需要本地向量索引和生成时再[安装模型依赖并准备权重](README.md#模型准备)。

## 调试浏览器与接口

```sh
python -m pip install -r config/requirements-web.txt
python -m zhiyu_finance.doctor --mode demo --web
python -m zhiyu_finance.web
```

打开 [本地工作台](http://127.0.0.1:8000)。页面资源在 [web_assets](../zhiyu_finance/web_assets/) 中，无需 Node 构建。修改静态文件后刷新浏览器，修改 Python 后重启服务。另开终端按 [HTTP 示例](web.md#http-接口)检查 `/healthz`、`/api/status` 和 `/api/ask`。SSE 会先给出进度，再返回完整结果或错误。开发时请让服务保持在回环地址。

## 从一条提问追到证据

以演示库中的 CPI 差值题为例。`Service.ask` 调用问答实例，`FinanceRag.answer` 先处理日期和事件复盘，再进入新闻查询。`match_release` 匹配唯一快讯，`releases.py` 计算预期减前值。接口返回 `route=release`、`status=sourced`，`comparisons[0].ref` 对应 `sources` 中的引用编号。用这个编号核对原文里的 3.20% 和 3.00%，不要把实际值 3.10% 代入。

| 修改内容 | 先看实现 | 针对性测试 |
| --- | --- | --- |
| 行情、财报与宏观计算 | [facts.py](../zhiyu_finance/facts.py)、[releases.py](../zhiyu_finance/releases.py)、[macro.py](../zhiyu_finance/macro.py) | `tests.answers.test_facts`、`tests.answers.test_macro` |
| 日期、路由与只读模式 | [finance_rag.py](../zhiyu_finance/finance_rag.py)、[snapshot.py](../zhiyu_finance/snapshot.py) | `tests.answers.test_snapshot`、`tests.test_robustness` |
| 检索与重排 | [retrieval.py](../zhiyu_finance/retrieval.py)、[rerank.py](../zhiyu_finance/rerank.py) | `tests.retrieval.test_retrieval`、`tests.retrieval.test_rerank` |
| 兼容模型与数据导入 | [compatible.py](../zhiyu_finance/compatible.py)、[import_news.py](../zhiyu_finance/import_news.py) | `tests.answers.test_compatible`、`tests.ingestion.test_import_news` |
| 接口、引用与复盘 | [web.py](../zhiyu_finance/web.py)、[answer.js](../zhiyu_finance/web_assets/answer.js)、[cpi_workflow.py](../zhiyu_finance/cpi_workflow.py) | `tests.test_web`、`tests.cpi_workflow.test_workflow`、[浏览器回归](web.md#浏览器回归) |

## 本地回归

下面先检查宏观计算和 Web 契约，再跑完整发现流程，最后在新的临时数据库上重跑无模型评测。

```sh
python -m unittest -v tests.answers.test_macro tests.test_web
python -m unittest discover -v
python -m tests.finance_zh.run --mode snapshot --out tests/finance_zh/artifacts/local.jsonl
python -m tests.finance_zh.score tests/finance_zh/artifacts/local.jsonl --html tests/finance_zh/artifacts/local.html
```

输出文件已存在时请换一个名字。打开 HTML 查看错误题的主体、单位、证据 ID 和候选排序。只想复核已保存的结果时，用 `python -m tests.finance_zh.score tests/finance_zh/results/verified.jsonl`，这一步不会执行模型推理。

评测中心读取仓库内的静态数据。只有更新公开合成题库或已审核的逐题记录时，才需要执行 `python -m tests.finance_zh.dashboard` 重新生成 `web_assets/evaluation.json`，再运行 `python -m unittest tests.finance_zh.test_dashboard -v`。不要把个人快照或模型请求日志放入展示数据。

## 提交前核对

- 修复问答时先补一个能复现错误的用例，再加入一个日期、品种或单位相近的干扰项。检查答案和引用，拒答时也要检查证据列表。
- 浏览器改动按 [Compose 说明](web.md#docker-compose)启动默认演示，按[浏览器回归](web.md#浏览器回归)检查桌面和手机布局。改包资源或依赖时参考[安装包检查](releasing.md#本地构建检查)。
- 在发往 `main` 的 Pull Request 中列出问题、预期、修改后的答案与实际运行的命令，注明跳过的环境相关用例。CI 分开验证核心依赖、Web 依赖和容器。常规推送不会上传软件包。

## 添加问答样例

涉及行情时，请注明日期、品种和指标。公开测试使用自编的合成快讯，并在评测中单独记录期望引用的新闻 ID。比如同一天有 WTI 和布伦特两条收盘快讯，答案既要给对价格，也要引用对应品种。可以从已有的合成语料和逐题标注入手。[合成快讯](../tests/answers/fixtures/holdout_news.json) · [问答评测](../tests/answers/evaluate_holdout.py)

公开 Issue、PR 和测试附件请使用可以再分发的数据，提交前移除金十 Token、个人配置及私有新闻库。代码采用 Apache-2.0，金融词典采用 CC BY-SA 4.0；补充词典时请保留来源和署名信息。[代码许可证](../LICENSE) · [词典许可与归属](../LICENSES/NOTICE)
