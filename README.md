# 知域金融 RAG

把财经快讯做成"可核对证据"的本地问答：每条结论都能追到具体那条快讯、发布时间和原文链接，证据不够就明说不够，不拿相邻品种的数字顶上。

- **完全离线**：检索、生成、审核全部在本机跑，不需要任何 API Key，也不发外网请求。
- **事件级检索**：先按标题和编号把同一件事的正文切在一起，再用正文与标题双向量加词项匹配排序。
- **词形与集合**：沪指／上证综指／上海证券交易所综合股价指数是同一个主体；贵金属、美股、国际油价这类集合问题逐项取证，缺的单独列出。
- **确定性优先**：能算的不用模型——发布值差值、编号条目、栏目主体、收盘简报都是规则直出，只有开放式问题才交给 0.5B 模型，并再过一道引用与单位审核。
- **无凭证可试跑**：仓库自带 14 条自编合成语料，不需要金十 Token 就能把整条链路跑通。

## 快速开始

需要 Python 3.12。先装依赖，再下载模型（见下一节），然后：

```bash
pip install -r requirements.txt        # 建议先建虚拟环境，避免污染系统 Python
python demo/build_demo_db.py           # 生成合成演示库，日期以今天为锚点
python main.py --demo --index-only     # 建索引（约 20 个分块）
python main.py --demo --cli "昨日沪指收盘报多少点"   # 单次提问
python main.py --demo                  # 打开桌面界面
```

不加 `--cli` 直接运行 `python main.py` 打开的是同一套界面的正式库模式。

演示库只有 14 条手写快讯，覆盖 3 个同步日，并且**故意缺一天**——这不是数据没取全，而是为了让"覆盖缺口"这件事在演示里看得见。

## 模型准备

两个模型都不进仓库（体积远超 GitHub 单文件 100 MiB 限制），按需下载到 `models/` 下。下载用 Hugging Face 官方 CLI `hf`（随 `huggingface-hub` 安装，旧的 `huggingface-cli` 已弃用）：

```bash
# 嵌入模型，约 477 MB
hf download sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 \
    --local-dir models/multilingual-minilm

# 生成模型，约 954 MB
hf download Qwen/Qwen2.5-0.5B-Instruct --local-dir models/qwen-05b
```

路径可用环境变量覆盖：`ZHIYU_EMBED_DIR`、`ZHIYU_GEN_DIR`。显存紧张时设 `ZHIYU_GEN_DEVICE=cpu`；0.5B 在 CPU 上回答一个问题约十几秒。

国内网络访问 `huggingface.co` 常常超时或被代理拦成 502，可以改用镜像（第三方服务，请自行判断可信度）：

```bash
# bash
HF_ENDPOINT=https://hf-mirror.com hf download Qwen/Qwen2.5-0.5B-Instruct --local-dir models/qwen-05b
```

```powershell
# PowerShell
$env:HF_ENDPOINT = "https://hf-mirror.com"
hf download Qwen/Qwen2.5-0.5B-Instruct --local-dir models/qwen-05b
```

下载完确认目录里确实有权重，而不是只有空文件夹：

```bash
ls models/qwen-05b          # 应看到 config.json、tokenizer.json 与 *.safetensors
ls models/multilingual-minilm
```

程序用 `local_files_only=True` 加载，**不会**在你运行时偷偷联网补文件；目录不全就直接报路径错误，不会静默降级。

### 纯 CPU 机器

没有 NVIDIA 显卡的机器先装 CPU 版 torch，能省下约 2 GB：

```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
```

`requirements.txt` 已经把 torch 下限定在 2.7：transformers 5.19 在 import 阶段就访问 `torch.accelerator`，而 torch 2.5/2.6 在没有加速器时会抛异常而不是返回 `None`，症状是 `Could not import module 'PreTrainedModel'`。遇到这句提示先查 torch 版本，不是模型文件的问题。

只要跑确定性路由（简报、编号、发布值、拒答），可以不装生成模型；一旦触发开放式问答，程序会提示缺的是哪个目录。

## 接入自己的授权数据

演示语料不能问答真实行情。要接真实数据，需要自己有金十 MCP 授权，Token 在 <https://mcp.jin10.com/app> 申请。完整步骤见 **[docs/jin10-setup.md](docs/jin10-setup.md)**（申请、保存凭证、探测、增量同步、故障对照）。

```powershell
# Windows：保存 Token 并（可选）注册计划任务
powershell -ExecutionPolicy Bypass -File setup_jin10.ps1
```

或者手动设置环境变量 `JIN10_MCP_TOKEN`，然后：

```bash
python main.py --ingest probe                 # 检查账号能读哪些接口
python main.py --ingest sync                  # 同步到昨天（UTC+8），并重取昨天整日
python main.py --ingest sync --date 2026-11-29
python main.py --ingest sync --direct         # 忽略系统代理直连
python main.py --ingest export --date 2026-11-29
```

同步写入 `data/jin10.sqlite3`（`articles` 与 `sync_days` 两张表），索引另存 `data/jin10_rag_events.sqlite3`。这两个文件以及按日导出的 TXT 都属于授权内容，`.gitignore` 已排除，不要提交。

## 架构

```
金十 MCP ──> jin10_ingest.py ──> data/jin10.sqlite3 (articles, sync_days)
                                        │
                                        ▼
                              finance_rag.FinanceRag.refresh()
                        事件切片(finance_chunks) + 双向量编码(MiniLM)
                                        │
                                        ▼
                        data/jin10_rag_events.sqlite3 (news_chunks,
                                    event_details, news_titles)
                                        │
   提问 ──> 日期解析 ──> ┌─ 发布值比对 (match_release)
                        ├─ 编号条目    (match_numbered)
                        ├─ 栏目多主体  (match_report_subjects)
                        ├─ 穷举类拒答  (EXHAUSTIVE_RE)
                        ├─ 确定性简报  (finance_news.match_news_brief)
                        └─ 词形/集合检索 ──> Qwen 生成 ──> 引用·数值·单位审核
                                        │
                                        ▼
                              answer + sources(可核对)
```

| 文件 | 职责 |
|---|---|
| `config.py` | 所有路径、时区、演示库位置的唯一来源 |
| `jin10_ingest.py` | MCP 接入、分页与游标校验、落库、按日导出 |
| `finance_chunks.py` | 识别内联标题与连续编号，保住同一事件的正文边界 |
| `finance_query.py` | 词典加载、词形双向映射、集合成员展开 |
| `finance_news.py` | 确定性简报、集合分项、板块与区域口径 |
| `finance_rag.py` | 索引维护、日期范围、问答路由、生成与审核 |
| `generator.py` | 本地 Qwen 生成，只吃证据，不联网 |
| `main.py` / `app.py` | CLI 与桌面两个入口 |

## 局部覆盖与拒答

这是本项目最该被检验的部分。以下情形一律拒答，并在答案第一行说明原因：

| 情形 | 实际输出 |
|---|---|
| 所问日期没有同步记录 | `无法完整回答。所问日期没有已同步的新闻。最近同步日期为 …（UTC+8）。` |
| 日期范围有缺口 | `无法完整回答。所问日期范围仅同步了 2/5 天。` |
| 集合里某项没证据 | 简报正文照常给出其它项，末尾补 `证据不足：钯金。` |
| 问到的品种一条都没命中 | `无法完整回答。本地材料中没有与钯金对应的证据。` |
| 答案单位与所问单位对不上 | `无法完整回答。本地证据中的数值与答案所用的单位无法对应。` |
| 要求逐条罗列全部快讯 | `无法完整回答。当前快讯检索无法确认提问所需的全部条目。` |

另外三点口径也写在这里，免得误解：

1. **计划不等于发生**。快讯里的"计划""目标""预计"在答案里必须保留这些限定词，写成确定事实会被审核打回。
2. **不同主体的数字不混用**。集合问题逐项检索，纳指期货与 QQQ 各查产品本身的证据。
3. **缺口照实显示**。每条答案的抬头都会写明"新闻发布时间范围…共 N 个已同步日"，缺口日直接列出来。

## 测试

```bash
python -m unittest discover -v
```

48 个用例，其中 39 个完全离线（词典、切片、简报、日期范围），9 个用合成库跑真实链路。后者需要嵌入模型，缺失时自动跳过整组。

```bash
# 只跑离线部分
python -m unittest discover -v -k finance_chunks
python -m unittest discover -v -k finance_query -k finance_news
```

## 配置项

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `ZHIYU_SOURCE_DB` | `data/jin10.sqlite3` | 新闻库 |
| `ZHIYU_INDEX_DB` | `data/jin10_rag_events.sqlite3` | 索引库 |
| `ZHIYU_EMBED_DIR` | `models/multilingual-minilm` | 嵌入模型 |
| `ZHIYU_GEN_DIR` | `models/qwen-05b` | 生成模型 |
| `ZHIYU_GLOSSARY` | `data/fincuge_wordfreq/维基金融词典Top500.json` | 金融词典 |
| `ZHIYU_GEN_DEVICE` | 自动（有 CUDA 用 CUDA） | 生成设备 |
| `JIN10_MCP_TOKEN` | 空 | 金十 Token，仅同步需要 |

`--source` / `--index` 可临时覆盖前两项，`--demo` 会把两者都指向 `demo/`。

## 词典的出处与许可

`data/fincuge_wordfreq/维基金融词典Top500.json` 共 500 条主表 + 3 条补充词条 + 8 条行情关系（news_topics）。

- 397 条的中文释义取自中文维基百科条目导言首句，每条都存了 `wikipedia_revision_url`（带 `oldid` 的永久链接），署名对象为"中文维基百科贡献者"。
- 103 条为模型补录，`status` 字段标明来源，`provenance` 记录了取用方式与原维基查询结论。
- 品种之间的对应关系（如"美股→标普500/纳指/道指"）在 `relation_evidence` 里逐条存了适用口径与出处链接。
- 词频口径与语料版本见 `data/fincuge_wordfreq/方法说明.md`；其中 `rank` 来自公开中文财经语料，只用于候选词排序，**不是某个月的金十词频**。

许可分层（重要）：

| 内容 | 许可 |
|---|---|
| 源代码与自写文档 | Apache-2.0（见 `LICENSE`） |
| 上述词典 JSON | CC BY-SA 4.0 |
| 演示语料 | Apache-2.0（自编，不含真实新闻） |

词典因为包含维基衍生内容，整份文件以 CC BY-SA 4.0 发布；这不影响代码本身，但如果要把这份词表并入你自己的数据集再分发，合并后的数据集也需以 CC BY-SA 4.0 发布。详见 `NOTICE`。

## 已知限制

- **覆盖不连续**。`list_flash` 顺翻约两天就会返回 `has_more=false`；`search_flash` 能查到更早的单条，但有结果上限且不能翻页。全月回溯尚未实现。
- **单日可能是快照**。当天同步的记录只到同步时刻，答案抬头会标"当日快照（同步于 HH:MM）"。
- **生成模型只有 0.5B**。开放式问答的表达质量有限，复杂推理容易漏项；能算的问题都已走规则，不依赖它。1.5B 在同机 8 GB 显存下会 OOM。
- **演示库是合成的**。14 条语料只覆盖演示所需形态，不代表任何真实行情。

## 发布前请确认

- [ ] `LICENSE` 里的版权人改为你的姓名或组织。
- [ ] 如果曾把金十 Token 贴到任何对话或日志里，先轮换再发布。
- [ ] 确认仓库名与可见性（建议 `zhiyu-finance-rag`）。
- [ ] 确认 `git status` 里没有 `.env`、`data/*.sqlite3`、`models/`、`logs/`。
