# 金十与 Pydantic 测试

从仓库根目录使用同一个 Python 环境执行。

```powershell
python -m zhiyu_finance --ingest sync --days 1
python -m unittest -v tests.jin10_pydantic.test_cpi_review
python -m tests.jin10_pydantic.run_live_checks
```

- `test_cpi_review.py` 运行离线回归。覆盖任务参数、分钟线校验、品种缺口和复盘入口。
- `run_live_checks.py` 使用现有金十授权，读取日历和现货黄金分钟线，通过项目问答入口提问，并将结果保存到 `artifacts/`。
- 真实新闻问答需要已同步新闻和 MiniLM 嵌入模型。在线 CPI 复盘取决于日历是否含目标事件及所需品种是否有行情。报告同时记录拒答和跳过项。
- `artifacts/` 存放本地实测结果，已由 Git 忽略。
