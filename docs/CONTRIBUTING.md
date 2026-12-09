# 参与知域金融 RAG

**有一道财经问题想试？** 按你平时看盘或写晨报的说法提问，再写一句你希望答案交代什么。例如，“昨天美油收多少？”可以补充你关心的是哪一天、哪个合约，以及要收盘价还是结算价。如果知域已经给过答案，附上答错的那一句和它引用的品种，其他人就能复查。[提交一道真实问题](https://github.com/linma922-ganla/zhiyu-finance-rag/issues/new?template=question.yml)

## 第一次提交代码

1. 从标记为 `good first issue` 的任务中选一道，查看预期结果和涉及的文件。[查看可参与的任务](https://github.com/linma922-ganla/zhiyu-finance-rag/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)
2. Fork 仓库，克隆自己的副本并新建分支。在已激活的 Python 3.12 环境中，从仓库根目录执行下面的命令。这个词典测试只用仓库自带的数据。

   ```bash
   python -m pip install -r config/requirements-core.txt
   python -m unittest -v tests.retrieval.test_finance_query
   ```

3. 修改后运行对应测试。在发往 `main` 的 Pull Request 中附上原问题、预期结果和实际运行的命令。如果改动影响答案，请列出引用的证据和单位，方便别人用同一条输入核对。[按功能查找测试](../tests/README.md)

## 添加问答样例

涉及行情时，请注明日期、品种和指标。公开测试使用自编的合成快讯，并在评测中单独记录期望引用的新闻 ID。比如同一天有 WTI 和布伦特两条收盘快讯，答案既要给对价格，也要引用对应品种。可以从已有的合成语料和逐题标注入手。[合成快讯](../tests/answers/fixtures/holdout_news.json) · [问答评测](../tests/answers/evaluate_holdout.py)

公开 Issue、PR 和测试附件请使用可以再分发的数据，提交前移除金十 Token、个人配置及私有新闻库。代码采用 Apache-2.0，金融词典采用 CC BY-SA 4.0；补充词典时请保留来源和署名信息。[代码许可证](../LICENSE) · [词典许可与归属](../LICENSES/NOTICE)
