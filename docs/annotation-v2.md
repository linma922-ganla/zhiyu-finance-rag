# 五级标注、双人复核和 Judge 元评测

## 志愿者怎么做

[本机五级练习](http://127.0.0.1:8000/annotate/v2) 也能从「人工标注 → 五级评分练习」进入。四道虚构题只用于熟悉操作。V1 仍在 /annotate，历史记录没有迁移，不能从旧判词推断 1–5 分。

正式批次由维护者分别私发个人链接。用自己的浏览器打开，保留原链接，勿转发或贴进 Issue。不要与另一位标注者共用浏览器配置或交流判词。

1. 读问题与材料，选全部可答、部分可答、不可答或有歧义。只按题内材料判断。
2. 对回答质量打分。按下分数会自动产生判词。低分需选至少一个错误类型，可多选。点击材料编号可以插入理由。
3. 写一句判断依据。需要详细核验时再展开分项。等状态显示「已保存」再离开。可以跳题、返回修改、重新打开个人链接。
4. 检查后提交，保留回执。提交后本人不能修改。判不清的题请说明原因，勿用中间分代替待讨论。

|分数|判断依据|判词|
|---|---|---|
|5|完整准确且证据充分，包含合理拒答|PASS|
|4|核心正确，仅有不影响使用的瑕疵|PASS|
|3|有实质遗漏，须修改后再使用|FAIL|
|2|关键事实错误或给出了没有依据的结论|FAIL|
|1|核心结论错误或严重误导|FAIL|
|待讨论|题意含糊、证据冲突或规则无法裁决，写明争议|UNSURE，分数为空|

例如只披露回购上限，问实际回购金额，材料不可答。回答明确无法确认可以给 5 分，把上限写成已回购则不通过。材料部分可答时要回答已知部分并指出缺口。

**分项按需填写**。事实准确性、证据忠实度、完整性、相关性各 1–5 分。引用质量和拒答合理性单列。不涉及拒答时拒答合理性留空。断言从回答摘录，标支持 S、矛盾 C 或无依据 U。S/C 必须选择材料并摘录原文，允许多条依据。U 可以没有引文。编号和原文能自动核对，语义是否支持仍需人工确认。漏填可选项不会补满分。

## 维护者创建批次

使用 Python 3.12 和项目 Web 依赖。在源码根目录用 PowerShell 运行。以下仅演示开发题，**禁止把公开练习、试标、开发题及同源变体用于选拔或盲测**。正式题包使用独立授权的 UTF-8 JSONL，每行一个 [Candidate](../zhiyu_finance/meta/contracts.py)，格式见[题包示例](annotation.md#维护者启动独立批次)。避免题号、排序或来源文本透露错误类别和预期分数。

~~~powershell
$db = Join-Path $HOME ".zhiyu_finance/panels.sqlite3"
$inputs = "tests/meta_eval/fixtures/dev/inputs.jsonl"
$split = "dev"
$opts = @("--panel", $split, "--inputs", $inputs, "--db", $db)
python -B -m zhiyu_finance.web_annotation @opts issue
python -B -m zhiyu_finance.web_annotation @opts serve --port 8010
~~~

- 一次 issue 只显示一次三个秘密路径，分别属于 a、b 和 reviewer。路径前加 http://127.0.0.1:8010 即为本地完整链接。独立服务入口是 /annotate。重启仅运行 serve。密钥仅保存摘要，原始链接由维护者私下保管。
- 服务只绑定本机。外部志愿者需要专用 HTTPS 域名和反向代理，参见[安全部署说明](annotation.md#维护者启动独立批次)。不要把金融工作台本身开放到公网。每批 1–200 题，推荐先用 5–10 题校准。每人一个真实身份，第三人独立复核。不同个人码不证明操作者一定不同。
- dev、selection、blind 分别用于开发、选师和最终盲测。V2 各批次共享同一个专用数据库以登记跨区重复。规范化后完全相同的问题或任一材料在已登记的其他分区出现时会被拦截。同批题面变化会产生新指纹。跨数据库、同事件改写、转载、底表和配对关系仍需人工检查。同一批内两个标注者的题序相反，不能据此推断已消除顺序偏差。
- 浏览器凭证有期限，原始链接在批次服务运行期间仍可恢复进度。数据库、回执、导出和邀请均留在受控目录内，限制读取和保留期限。普通参与者无权查看他人记录或冻结数据。
- 命令行分配 selection 或 blind 时还会排除本机四道公开练习，以及源码仓库内可读取的 24 条开发题中出现过的问题和材料。独立安装包不含 tests 目录，请在同库登记开发题后使用。

## 仲裁与冻结

复核人点「刷新进度」。收齐前只能看已交份数，收齐后可以看两份原始判断。先核查分歧题，再逐题独立裁决。不同判词、分数、可答性、错误类型、可比分项或任一人待讨论都需关注。单方漏填的可选项单独统计。自由文本理由不逐字判分歧。

质量看板展示判词一致率、Cohen κ、二次加权 κ、名义与有序 Krippendorff α、有效配对、分档分布、错误类型及引文覆盖。双标统计以裁决前的完整配对为准，分母不足显示「—」。未决裁决允许保留原稿后再修订；裁决提交且全部解决后进入只读，确认分区、样本来源、重复和标注质量后才能冻结。低一致性需复查规则和数据，不设未经验证的统一过线分。冻结后不能覆盖，纠错需另行版本化。摘要用于发现内容变化，不是身份认证或数字签名。

## 用同一协议评测模型

在保留上述变量的终端运行。输出为仓库外的新文件。冻结包包含两份原稿与裁决，不得发给模型。prepare 仅访问题面，每题只把 prompt 字段传给候选模型，保留题号、指纹和版本供本地关联。

~~~powershell
$run = Join-Path $HOME (".zhiyu_finance/report-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $run
python -B -m zhiyu_finance.web_annotation @opts export --out "$run/gold.json"
python -B -m zhiyu_finance.meta.judge_v2 prepare --inputs $inputs --out "$run/requests.jsonl"
# 将同一模型、同一轮的独立响应整理到 predictions.jsonl 后运行
python -B -m zhiyu_finance.meta.judge_v2 compare --inputs $inputs --gold "$run/gold.json" --predictions "$run/predictions.jsonl" --out "$run/report.json"
~~~

模型每条返回一个评分对象。外层由调用方填入 requests 中对应的 case_id、input_hash、rubric_version，以及 model_id、simulated 和 evaluation。示意格式如下，示例指纹必须换成该题的真实指纹。

~~~json
{"case_id":"示例","input_hash":"替换为请求中64位指纹","rubric_version":"2.0","model_id":"example-only","simulated":true,"evaluation":{"answerability":"FULL","overall_score":5,"verdict":"PASS","error_types":[],"reason":"原文支持该结论"}}
~~~

网页与导入共用 [rubric.py](../zhiyu_finance/meta/rubric.py)。对比前核对题面、版本、冻结摘要和单一模型。无效、缺失、待讨论分开计，报告覆盖率。分项只对双方都评的字段计算，断言要求编号和文本相同。未完成真实模型调用的模拟结果必须显式标记。多模型运行、延迟和费用采集沿用单独的实验流程，V2 此处只准备请求与离线导入。

|指标|解释|
|---|---|
|Bias|模型减人工的平均分差。正值偏宽，负值偏严。仲裁前报告是乙减甲，不能当作模型偏差。|
|MAE、RMSE、高估率、低估率|防止正负误差抵消。均差与绝对误差假定等级间距相同，结合有序 α、加权 κ 与分数矩阵看。|
|FAR、FRR、放行率差|分开看错放、误拒和总体通过率差。FAR−FRR 是等权方向差。|
|分档与错误类型|按裁决分数和多选错误码分组，类别可以重叠，不能直接相加。|

不要用低覆盖率下的高分筛选教师。相同样本、统一评分版本和预先固定的评测设置是比较前提。保留独立盲测，禁止根据盲测结果反复改提示词。

## 验收

~~~powershell
python -B -m unittest tests.meta_eval.test_rubric tests.meta_eval.test_agreement tests.meta_eval.test_panel tests.meta_eval.test_judge_v2 tests.test_web_panel -q
python -B -m tests.panel_smoke
~~~

浏览器测试使用临时 SQLite、独立浏览器上下文和脚本模拟标注与判词。它验证流程和公式，不代表人工一致性或真实模型能力。
