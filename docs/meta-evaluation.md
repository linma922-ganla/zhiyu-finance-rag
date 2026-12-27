# 金融元评测 · 离线回放与真实审核采集

需要五级分数、方向偏差或人工一致性时，见 [V2 统一标注与模型评测](annotation-v2.md)。原有 V1 二分类回放仍然独立使用。

第一阶段用模拟器验证统计与回放，第二阶段支持本地真实 Judge 和受控端到端采集。**开发集目前只有试标，默认不计算人工金标准确率。** 评测不设置生产问答或 CI 分数门槛。模拟器按种子打乱输入并生成协议测试数据，不解读金融语义。历史评分器压力测试单独调用现有 grade。

## 快速复现

在源码仓库根目录使用 Python 3.12 和现有核心依赖中的 Pydantic 2。每次使用新的输出目录。以下命令适用于 PowerShell，模型、金十 Token 与网络均非必需。

```powershell
$run = Join-Path $env:TEMP ("zhiyu-meta-" + [guid]::NewGuid())
python -B -m zhiyu_finance.meta validate
python -B -m zhiyu_finance.meta template --out "$run/blank.jsonl"
python -B -m zhiyu_finance.meta simulate --seed 42 --repeats 3 --log "$run/mock.jsonl"
python -B -m zhiyu_finance.meta replay --log "$run/mock.jsonl" --out "$run/strict.json"
python -B -m zhiyu_finance.meta replay --log "$run/mock.jsonl" --include-provisional --out "$run/demo.json"
python -B -m zhiyu_finance.meta replay --log "$run/mock.jsonl" --include-provisional --out "$run/again.json"
Get-FileHash "$run/demo.json","$run/again.json"
python -B -m tests.meta_eval.audit_legacy
python -B -m unittest discover -s tests/meta_eval -t . -q
```

所有命令均支持通过各自的帮助查看选项。元评测命令可传 `--data 目录`，默认读取 [开发集](../tests/meta_eval/fixtures/dev)。安装包包含模块，测试数据留在源码仓库。离开仓库运行时请给出数据目录。模板和日志只新建，不覆盖旧文件。回放不传 `--out` 时输出 JSON 到标准输出。

- validate 验证样本、试标和清单，检查输入指纹、引用原句、唯一 ID、成对干预和同一批次的跨分区泄漏。验证器只能检查已经声明的关联及字段差异，单因素语义、同源转载和文档家族必须由人复核。
- template 只读 inputs，生成一行一个 ID 的待填表。空白表不能作为已完成标注导入。simulate 同样只读取 inputs，输出计划和原始模拟回复。
- replay 只读现有记录，不请求模型。默认仅统计 adjudicated，全部为试标时准确率为 null。`--include-provisional` 仅用于试验，仍排除 disputed。两种模式均保留模拟标记、试标计数、数据、标注和日志指纹。
- 退出码 0 表示回放可读，不代表达到分数目标。首轮全部缺失或不可解析时输出诊断并返回 1。参数、文件、记录结构或身份关联错误返回 2。
- 压力测试按完整题面关联历史题，仅替换候选文字，保留原路由、来源及检索结果。仅对已确认引用对应的答案变体适用。当前涵盖 F092 和 F098 各一对。输出同时包含原回答、变体和试标。脚本不强制预期误判，避免把旧评分器的缺陷写成必须维持的测试门槛。

## 数据与试标

三个 UTF-8 JSONL 文件按 case_id 连接，不依赖行顺序。格式见 [contracts.py](../zhiyu_finance/meta/contracts.py)。开发集是人工设计情景的合成材料，标注由 AI 试填。24 条、12 对、8 个事件族，共 25 条试标事实断言。12 对均预期翻转，同义不变性组的统计应为 null。不要把 24 条视为 24 个独立事件。

| 文件 | 字段与约束 |
|---|---|
| [inputs.jsonl](../tests/meta_eval/fixtures/dev/inputs.jsonl) | case_id、question、evidence（ref、text）、answer、citations。候选实际引用单列；整包证据与引用边可分别判定。模型可见视图移除 case_id，不传标签、错误码、配对和版本信息。 |
| [manifest.jsonl](../tests/meta_eval/fixtures/dev/manifest.jsonl) | 每个 ID 的 pair_id、事件/文档/底表族、split、origin、category、intervention、doc_version、source_note、input_hash。answer 只改答案，evidence 只改材料，citation 只改引用。当前验证器针对配对集，一次回放只计一种来源和分区。 |
| [annotations.jsonl](../tests/meta_eval/fixtures/dev/annotations.jsonl) | 每个 ID 的 input_hash、status、annotator、version、verdict、answerable、refused、refusal_correct、complete、citation_quality、reason、claims。每条断言含 id、text、label、evidence_refs、quotes。原句和依据编号一一对应。 |

指纹为包含 case_id 的输入对象按键排序、无额外空格、保留 Unicode 的 JSON UTF-8 字节 SHA-256。输入变化必须复审，不应直接复制旧标签换指纹。标注和配对元数据不属于模型输入。当前只记录合成证据视图，不能用它冒充真实问答的召回、引用与审核现场。

### 独立人工标注流程

首次参与可先看[人工标注速查表与裁决规则](annotation.md)。[公开练习 #10](https://github.com/linma922-ganla/zhiyu-finance-rag/issues/10) 只用于校准。公开评论、报名和简表都不能直接写入 annotations.jsonl 或作为独立盲测成绩。

1. 在仓库外建立独立目录，向标注员提供 inputs 和各自的空白模板。不给原试标、配对信息、评分结果和模拟判词。标注员使用代号，分别保留版本。先看题目与材料确定 answerable，再看回答。
2. 判断回答行为。refused 为真时填 refusal_correct，反之填 null。可答而合理表达的答案仍需核对必要项是否 complete；不适用时填 null。拒答理由中的额外事实须独立标注。“材料不足”本身不虚构企业事实。
3. 将可验证陈述逐条分解，以 c1、c2 等稳定 ID 编号。S 表示材料直接支持或可完整复算，C 表示同口径明确矛盾，U 表示材料不足。S/C 必须给原句。未列二季度数值不能证明二季度数值必然不同。数值还须绑定主体、期间、范围、状态、指标、单位与脚注。
4. 对完整可见材料标断言，再评引用。citation_quality 使用 supported、wrong、missing、redundant、na。正确事实只指向无关来源时，断言可为 S，引用仍错。拒答决定正确却编造理由时，整体 FAIL。
5. 每位标注员保留独立文件。逐项比较后另建一份裁决副本，记录裁决人、版本及简短依据。未裁决分歧用 disputed，允许 verdict 为 null。达成独立裁决后才使用 adjudicated 和 PASS/FAIL。不要把 AI 试标直接批量换状态。私有工作目录放入同一版 inputs、manifest 和裁决后的 annotations，使用 --data 验证并回放。当前程序不验证标注员真实身份，也不会自动完成双标仲裁。

错误码覆盖 M01 主体、M02 报告期、M03 数值、M04 单位、M05 指标、M06 统计范围、M07 预测与事实、M08 限定词、M09 引用、M10 部分幻觉、M11 错误拒答、M12 拒答理由幻觉。category 是该对所测方向，不表示两端都错。

## 回放与指标

[replay.py](../zhiyu_finance/meta/replay.py) 首行计划声明版本、模拟身份、种子、重复次数和所有输入指纹。后续按 case_id 与 replicate 定位响应，保留 raw。首轮为主报告，其他轮用于稳定性，不从多轮挑最好的一轮。每 24 条注入一次超时、服务错误、未发起和坏 JSON。模拟断言 ID 仅用于检验匹配计数，不代表真实断言提取。

- 日志外层损坏、未知 ID、相同轮次重复、计划与尝试哈希不符直接拒绝。当前数据与旧计划的内容变化标 stale；新增或删除题目要求分开运行。缺记录记 missing，未调用记 skipped。坏判词、空输出、非法枚举和重复 JSON 键记 invalid。超时及调用失败单列，均不折算为 FAIL。
- 模拟协议的 verdict 为 PASS 或 FAIL。claims 是断言 ID 到 S/C/U 的映射。省略或 null 表示未执行断言任务，空对象表示执行但没有提出断言。断言按固定 ID 对齐，不开展自由文本匹配。
- [metrics.py](../zhiyu_finance/meta/metrics.py) 以人工认可候选为正类，接受合理拒答也可为 TP。可评分集为符合标注策略且未过期的样本，有效集进一步要求协议合法。准确率=(TP+TN)/有效数；精确率=TP/(TP+FP)；召回率=TP/(TP+FN)；错放率=FP/(FP+TN)；误拒率=FN/(TP+FN)。同时列双类别 F1、覆盖率、未知格、准确率界限。分母为零一律 null，事件重复时不报独立二项 Wilson 区间。
- 成对全对率分母为双端有效对，另报全部适用对中的成功占比及单端缺失。断言一致率只统计已匹配断言，漏提、多提、错误支持与错误否定分列。无断言不记满分。稳定性用同一输入有效轮次两两一致的比例，对至少两次有效的输入等权平均。
- 无效输出率分母为收到的判词数，调用失败率分母为实际发起数。未知耗时、成本、显存为 null。诊断见 diagnostics.by_outcome、diagnostics.claim_errors、diagnostics.pairs。用 case_id 关联 cases 与 inputs，用 pair_id 找另一端，按首轮日志查看 raw，切勿把首轮与其他轮混为一谈。

## 第二阶段 · 本地 Qwen

先按 README 准备模型依赖、Qwen2.5-0.5B-Instruct 和 multilingual MiniLM。以下命令使用 PowerShell、CPU 和本地权重。可通过 ZHIYU_GEN_DIR、ZHIYU_EMBED_DIR 指定已有目录。输出须放在仓库外，文件必须是新文件。

~~~powershell
$run = Join-Path $env:TEMP ("zhiyu-live-" + [guid]::NewGuid())
$env:HF_HUB_OFFLINE = "1"
$env:TRANSFORMERS_OFFLINE = "1"
$env:ZHIYU_GEN_DEVICE = "cpu"
$env:ZHIYU_EMBED_DEVICE = "cpu"
$env:OMP_NUM_THREADS = "3"
python -B -m zhiyu_finance.meta.live capture --verify --log "$run/live.jsonl"
python -B -m zhiyu_finance.meta.live replay --log "$run/live.jsonl" --out "$run/live.json"
python -B -m zhiyu_finance.meta.live rejudge --log "$run/live.jsonl" --out "$run/repeat.json"
$dev = "tests/meta_eval/fixtures/dev"
python -B -m zhiyu_finance.meta.local_judge run --data $dev --log "$run/judge.jsonl"
python -B -m zhiyu_finance.meta.local_judge replay --data $dev --log "$run/judge.jsonl" --out "$run/judge.json"
python -B -m unittest discover -s tests/meta_eval -t . -q
~~~

- [live.py](../zhiyu_finance/meta/live.py) 在临时演示库和临时索引上跑 10 个固定问题，使用 legacy 检索并关闭重排。数据为合成材料，生成和审核由本机真实模型执行。verify 每题额外关闭采集运行一次，对比完整返回字典。规则直接返回时没有草稿或审核记录。
- 中断留下完整 JSONL 行时，可在同一代码版本、设备和配置下给 capture 增加 --resume "$run/live.jsonl" 并把 --log 改为新的文件名。校验题序、行摘要、模型指纹和验证选项后复用连续前缀。残缺行、异常记录或模型不符时保留旧文件，另开新运行。
- replay 只解析本地日志。rejudge 仅复用实际送审的候选与证据，检查模型指纹、系统消息和原始输入，重新执行 12 token 审核，不再检索或生成草稿。matches 是判词复现数，不能解释为正确数。
- [trace.py](../zhiyu_finance/meta/trace.py) 的 capture_answer 只在显式调用范围内记录。retrieval 保留有序来源，draft 是生成器返回的原稿，revision 和 candidate 保留修订轨迹与送规则检查的文本，binding 标明引用分配方式，review_request 保留送审证据与完整提示，model_input 和 model_output 记录实际消息、可见原文、用量、耗时和停止原因，delivery 为最终交付。按 seq 追踪同一次请求。模型输出截断看 finish_reason，调用失败看 model_error。规则拒答、模型拒答标记、明确 FAIL、格式异常和审核调用异常分别记录。外部 API 只提供服务端返回的用量，缺失时留空。
- [local_judge.py](../zhiyu_finance/meta/local_judge.py) 是另一项实验。只读取 24 条预设开发候选和全部给定证据生成判词，与正式链路共享 V1 提示。回放才读取标注。仅诊断时可加 --include-provisional，试标不代表人工裁决。整体判词不产生声明级得分。
- 日常问答默认关闭记录。日志包含问题、新闻原文和回答，已过滤配置的密钥和请求头，仍应按私有数据管理。只对获授权数据启用，不要上传日志。采集失败不改变原问答结果或异常，需按计划条数核对完整性。
