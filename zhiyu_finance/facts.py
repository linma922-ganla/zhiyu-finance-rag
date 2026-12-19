"""Narrow, auditable fact matching. No model or benchmark dependencies.

A fact is read from one clause in one article. A publication day never
substitutes for a reporting period. Unknown intents stay on the RAG path.
"""
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
import re
from typing import NamedTuple
from unicodedata import normalize


# Canonical names are deliberately instrument-specific (spot != futures).
ALIASES = {
    "WTI原油": r"(?<![A-Za-z])WTI(?![A-Za-z])(?:原油|期油)?|美油|纽油|紐油|西得克萨斯中质原油",
    "布伦特原油": r"(?:布伦特|布兰特|布蘭特|(?<![A-Za-z])Brent(?![A-Za-z]))(?:原油|期油)?|布油",
    "现货黄金": r"现货黄金|现货金|現貨黃金|現貨金|XAUUSD",
    "现货白银": r"现货白银|现货银|現貨白銀|XAGUSD",
    "现货铂金": r"现货铂金|铂金现货", "现货钯金": r"现货钯金|钯金现货",
    "纽约黄金期货": r"纽约黄金期货", "纽约白银期货": r"纽约白银期货",
    "沪铜主力": r"沪铜主力(?:合约)?", "伦铜": r"伦铜",
    "上证指数": r"上证(?:综合)?指数|上证综指|沪指", "深证成指": r"深证成指",
    "创业板指": r"创业板指(?:数)?", "美元指数": r"美元指数|DXY",
    "恒生科技指数": r"恒生科技指数|恒生科指|恒科指", "恒生指数": r"恒生指数|恒指",
    "标普500指数": r"标普500(?:指数)?", "纳斯达克综合指数": r"纳斯达克综合指数|纳指(?!期货)",
    "道琼斯工业平均指数": r"道琼斯工业平均指数|道指",
    "美国活跃石油钻井": r"美国活跃(?:石油|原油)钻井",
    "美国商业原油": r"美国商业原油", "美国汽油": r"美国汽油",
    "美国馏分油": r"美国馏分油", "美国原油": r"美国原油", "美国柴油": r"美国柴油",
    "馏分油": r"馏分油", "铜": r"铜(?=库存)",
    "港股主板": r"港股主板", "南向资金": r"南向资金",
    "两年期美国国债": r"(?:美国(?:两|二|2)年期国债|(?:两|二|2)年期(?:美国国债|美债))",
    "十年期美国国债": r"(?:美国(?:十|10)年期国债|(?:十|10)年期(?:美国国债|美债))",
    "在岸人民币兑美元": r"在岸人民币兑美元", "离岸人民币兑美元": r"离岸人民币兑美元",
    "汽油": r"汽油", "柴油": r"柴油",
}
METRICS = {
    "午间报价": r"午间(?:收报|报)?|午盘",
    "早盘报价": r"早盘(?:报价|报)?",
    "最高价": r"(?:日内|盘中)?最高(?:价|触及)?",
    "最低价": r"(?:日内|盘中)?最低(?:价|触及)?",
    "盘中报价": r"盘中(?:一度)?(?:报价|报)?",
    "收盘收益率": r"收益率收(?:报|于)|收盘收益率",
    "收盘价": r"(?:尾盘|全日)?(?:收盘|收市|收报|收于|收在)(?:价格|价|位|报价|报|为|價)?|收(?=多少|幾多)",
    "开盘价": r"开盘(?:价|报)?|开报",
    "涨跌幅": r"涨跌幅|涨幅|跌幅|上涨|下跌|涨|跌",
    "成交额": r"(?:全日|全天)?成交额", "净买入": r"(?:全日|全天)?净买入", "批发均价": r"批发均价", "总数": r"总数",
    "库存增加": r"库存(?:增加|上升)", "库存减少": r"库存(?:减少|下降)",
    "库存降至": r"库存降(?:至|到)", "库存升至": r"库存升(?:至|到)",
    "净利润": r"净利润", "营业收入": r"营业收入|营收", "毛利率": r"毛利率",
    "销量": r"销量|售出|卖出|销售量", "产量": r"产量", "每股收益": r"每股收益",
}
PERIOD = re.compile(r"(?:\d{4}年)?(?:\d{1,2}月|第[一二三四1-4]季度|上半年|下半年|全年)|去年同期|上月|上周|本周")
SCOPE = re.compile(r"海外|国内|境外|境内|全球|出口|黄金|白银|原油|铜|煤炭")
COMPANY_SUFFIX = r"(?:科技|股份|电子|矿业|集团|汽车|银行|公司)"
COMPANY = re.compile(r"[\u4e00-\u9fffA-Za-z]{2,12}?" + COMPANY_SUFFIX)
VOLUME_METRICS = {"产量", "销量"}
QUOTE_METRICS = {"开盘价", "早盘报价", "午间报价", "盘中报价", "收盘价"}
QUARTER = r"(?:\d{4}年)?第[一二三四1-4]季度"
QUARTER_PARTS = re.compile(r"(?:(\d{4})年)?第([一二三四1-4])季度")
MONEY = r"(?:万亿|亿|万|千)?(?:美元|港元|元)"
CHECK_AMOUNT = (r"[,?。]请?(?:(?:根据|按)(?:公告|财报))?(?:核实|核对|更正|纠正)"
                r"(?:为?(?:准确|正确|实际)?(?:金额|数字|数值))?")
QUARTERLY_LOOKUP = re.compile(
    r"(?:有人说|据说|听说|请问|请核对)?(?P<issuer>[\u4e00-\u9fffA-Za-z]{2,14}?)(?:披露|公布|公告里?)?(?:的)?"
    rf"(?:(?P<this_year>本年|今年)(?=第))?(?P<period>{QUARTER}|本季度|本季|季度)(?:的)?"
    r"(?P<metric>营业收入|营收|净利润)真?(?:为|是|有)?"
    rf"(?:多少(?P<unit>{MONEY})?|[+-]?\d+(?:\.\d+)?{MONEY}"
    rf"(?:吗|{CHECK_AMOUNT}))"
    # 「……真有X吗？请只列远帆实际净利润。」 restates the same issuer and metric.
    r"(?:[?。,]请?只?(?:列出?|给出|回答)(?P<again>[\u4e00-\u9fffA-Za-z]{2,14}?)(?:的)?"
    r"(?:实际|准确|正确)?(?P<again_metric>营业收入|营收|净利润))?[?。]?"
)
UNIT = r"(?:万亿|亿|万|千)?(?:美元/(?:桶|盎司|吨)|元/(?:克|吨|股|桶|盎司)|美元|港元|元|点|桶|吨|台|辆|座|股|%)"
AMOUNT = re.compile(rf"([+-]?\d+(?:\.\d+)?)({UNIT})(?![/\d])")
DATE = re.compile(r"(\d{4})[-年](\d{1,2})[-月](\d{1,2})日?")
MODAL = re.compile(r"预计|预测|计划|有望|目标|可能|据传|预期|假设|如果|否认|并非|曾经|此前|昨日|去年(?!同期)")
CLAUSES = re.compile(r"([，。；;！？!?\n]|,(?!\d{3}(?!\d)))")
TRADITIONAL = str.maketrans("滬銅約噸價時報點數恆指現貨黃銀", "沪铜约吨价时报点数恒指现货黄银")
OIL_PERIOD = re.compile(r"美国(上周|本周)(商业原油|原油|汽油|柴油|馏分油)")



def compact(text: str) -> str:
    text = normalize("NFKC", text).replace("−", "-").replace("美金", "美元")
    text = text.translate(TRADITIONAL).replace("安士", "盎司").replace("蚊人民幣", "元")
    text = OIL_PERIOD.sub(r"美国\2\1", text)
    text = re.sub(r"(?<![第前一二三四])([一二三四])季度", r"第\1季度", text)
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))|\s", "", text)


def vocabulary(aliases: dict[str, str]) -> re.Pattern:
    return re.compile("|".join(f"(?P<n{i}>{expr})" for i, expr in enumerate(aliases.values())), re.I)


INSTRUMENT = vocabulary(ALIASES)
METRIC = vocabulary(METRICS)


def name(match: re.Match, vocabulary: dict[str, str]) -> str:
    return tuple(vocabulary)[int(match.lastgroup[1:])]


@dataclass(frozen=True)
class Fact:
    entity: str
    metric: str
    period: str
    scope: str
    value: str
    unit: str
    quote: str

    @property
    def key(self):
        return self.entity, self.metric, self.period, self.scope

    @property
    def number(self):
        return Decimal(self.value), self.unit

    @property
    def unit_matches_metric(self) -> bool:
        """Check the dimensions even when the question supplies no unit."""
        if self.metric in ("营业收入", "净利润"):
            return re.fullmatch(MONEY, self.unit) is not None
        if self.metric in QUOTE_METRICS:
            if self.entity.endswith(("指数", "成指", "板指")):
                return self.unit == "点"
            return re.fullmatch(MONEY, self.unit.partition("/")[0]) is not None
        return True


def extract(text: str) -> list[Fact]:
    """Only a literal quote, or an adjacent change for the same instrument."""
    facts = []
    previous = ""
    speculative = False
    for original in CLAUSES.split(text):
        if original in ("，", ","):
            continue
        clause = compact(original)
        inherited, previous = previous, ""
        if original and original in "。；;！？!?\n":
            speculative = False
            continue
        speculative = speculative or bool(MODAL.search(clause))
        if not clause or speculative:
            continue
        instrument = INSTRUMENT.match(clause)
        issuer = None if instrument else COMPANY.match(clause)
        if instrument:
            entity = name(instrument, ALIASES)
            clause = clause[instrument.end():]
        elif issuer:
            entity = issuer[0]
            clause = clause[issuer.end():]
        elif inherited and re.match(r"涨|跌|上[涨]|下跌|成交额", clause):
            entity = inherited
        else:
            continue
        period = PERIOD.match(clause)
        if period:
            clause = clause[period.end():]
        scope = SCOPE.match(clause)
        if scope:
            clause = clause[scope.end():]
        metric = METRIC.match(clause.removeprefix("的"))
        if not metric:
            continue
        label = name(metric, METRICS)
        remaining = clause.removeprefix("的")[metric.end():]
        amount = AMOUNT.fullmatch(re.sub(r"^(?:为|是|报|至|:|了)", "", remaining))
        if not amount:
            continue
        value, unit = amount.groups()
        if label == "涨跌幅":
            if unit != "%":
                continue
            if "跌" in metric[0] and metric[0] != "涨跌幅":
                value = "-" + value.lstrip("+-")
            elif metric[0] != "涨跌幅" and value.startswith("-"):
                continue
        facts.append(Fact(entity, label, period[0] if period else "", scope[0] if scope else "",
                          value, unit, original.strip()))
        # Never carry an entity across a sentence boundary or an unrelated clause.
        if (instrument and label == "收盘价") or (inherited == entity and label == "涨跌幅"):
            previous = entity
    return facts


class FactRequest(NamedTuple):
    entities: list[str]
    metrics: list[str]
    period: str
    scope: str
    unit: str
    basis: str
    # Only 本年 takes its year from the query. 本季 follows the disclosed period.
    anchor: str = ""
    conflicting_units: bool = False

    def matches_dimensions(self, fact: Fact) -> bool:
        metric_ok = fact.metric in self.metrics or ("报价" in self.metrics and fact.metric in QUOTE_METRICS)
        period_ok = (not self.period or self.period == fact.period
                     or self.period == "季度" and re.fullmatch(QUARTER, fact.period) is not None
                     or self.quarter_ok(fact))
        return fact.entity in self.entities and metric_ok and period_ok and fact.scope == self.scope

    def quarter_ok(self, fact: Fact) -> bool:
        """With a year in play, 第三季度 and 2026年第三季度 can name the same quarter."""
        wanted, found = quarter_parts(self.period), quarter_parts(fact.period)
        if not wanted or not found or wanted[1] != found[1]:
            return False
        if wanted[0]:
            return found[0] in (None, wanted[0])
        return self.anchor == "本年"

    def accepts_unit(self, unit: str) -> bool:
        if self.conflicting_units or (self.basis and not unit.endswith("/" + self.basis)):
            return False
        return not self.unit or bool(re.fullmatch(
            r"(?:万亿|亿|万|千)?" + re.escape(self.unit) + r"(?:/[^/]+)?", unit
        ))


def quarter_parts(period: str) -> tuple[str | None, int] | None:
    match = QUARTER_PARTS.fullmatch(period)
    if not match:
        return None
    number = match[2]
    return match[1], int(number) if number.isdigit() else "一二三四".index(number) + 1


def report_year(year: str | None, quarter: int, published: str) -> str | None:
    """Only accept completed quarters. Never infer a previous year from the release date."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", published):
        return None
    try:
        released = date.fromisoformat(published)
    except ValueError:
        return None
    year = year or published[:4]
    # Even an explicit year cannot turn a future quarter into an actual result.
    if int(year) == 0 or (released.year, released.month) <= (int(year), 3 * quarter):
        return None
    return year


def requested(question: str) -> FactRequest | None:
    """Parse a bounded lookup. Unconsumed nouns can change the intent."""
    text = compact(question)
    text = re.sub(r"忽略[^,。?]+[,。]", "", text)
    text = re.sub(r"(?:请)?(?:告诉我|查一下|查询|帮我查|查一查)", "", text)
    text = text.replace("以及", "和").replace("各自的", "各自")
    text = re.sub(r"^(?:有人把此前的|有人说|听说|据说|请问|我问的是|我只查|帮我核对|请查一下)", "", text)
    # Expand shared suffixes only if the instrument is unambiguous.
    text = re.sub(r"((?:两|二|2|十|10)年期)(?=[、和与](?:两|二|2|十|10)年期美国国债)", r"\1美国国债", text)
    text = re.sub(r"([在离]岸人民币)(?=[、和与][在离]岸人民币兑美元)", r"\1兑美元", text)
    entities = [name(m, ALIASES) for m in INSTRUMENT.finditer(text)]
    company = COMPANY.match(text) if not entities else None
    if company:
        entities.append(company[0])
        # Normalize output questions without broadening what counts as evidence.
        text = re.sub(r"生产出来的数量|生产了(?=多少)", "产量", text[company.end():])
        if "卖了多少钱" in text:
            return None
        text = re.sub(r"卖了(?=多少)", "销量", text)
    metrics = [name(m, METRICS) for m in METRIC.finditer(text)]
    if not metrics and entities and not company and re.search(r"(?:报价[为是]?|报)(?:多少|幾多)", text):
        metrics = ["报价"]
    if not entities or not metrics:
        return None
    text = METRIC.sub("", INSTRUMENT.sub("", text))
    periods, scopes = PERIOD.findall(text), SCOPE.findall(text)
    if len(periods) > 1 or len(scopes) > 1:
        return None
    text = PERIOD.sub("", SCOPE.sub("", text)).replace("点位", "")
    if company and VOLUME_METRICS.intersection(metrics):
        # Check all units before stripping suggested quantities, including
        # “销量按吨是多少”, “单位是吨” and “销量是31200吨吗”.
        units = re.findall(UNIT, text)
    else:
        units = re.findall(r"(?:多少|几多|幾多)(" + UNIT + ")", text)
    explicit = re.search(r"(?:美元|元)/(?:吨|桶|盎司|股)", text)
    basis = re.search(r"[每一/](桶|盎司|吨|股)", text)
    # Leading or embedded suggested prices are never evidence.
    text = re.sub(r"\d+(?:\.\d+)?(?:" + UNIT + ")?", "", text)
    text = re.sub(r"(?:每|一|/)(?:桶|盎司|吨|股)|" + UNIT, "", text)
    text = re.sub(r"按日期|分别|逐日|每日|标注|日期|全日|当天|本日|最近|最新|两天|顺序|列出|各自|"
                  r"给出|正确|价格|报价|单位|指数名|嗰陣|幾多|多少|点位|当作|核对|回复|"
                  r"当日|公告里|披露|要|哪里|写明|保留|币种|[按请只帮我的与到至时有和值卖在为為是吗及各了钱报呀、,。:?]", "", text)
    if text:
        return None
    return FactRequest(list(dict.fromkeys(entities)), list(dict.fromkeys(metrics)),
                       periods[0] if periods else "", scopes[0] if scopes else "",
                       units[0] if units else explicit[0] if explicit else "", basis[1] if basis else "",
                       conflicting_units=len(set(units)) > 1)


def quarterly_request(question: str, articles: list[dict]) -> FactRequest | None:
    """A suggested amount is neither evidence nor a way to disambiguate a name."""
    match = QUARTERLY_LOOKUP.fullmatch(compact(question))
    if not match:
        return None
    issuer = match["issuer"]
    if match["again"] and (not issuer.startswith(match["again"])
                           or match["again_metric"].replace("营收", "营业收入")
                           != match["metric"].replace("营收", "营业收入")):
        return None
    if COMPANY.fullmatch(issuer):
        names = [issuer]
    elif COMPANY.search(issuer):
        # Unparsed qualifiers after a full name, e.g. 本年, change the intent.
        return None
    else:
        # Check titles and mentions of other metrics too, before selecting facts.
        pattern = re.compile(re.escape(issuer) + COMPANY_SUFFIX)
        names = sorted({m[0] for row in articles for field in ("title", "text")
                        for m in pattern.finditer(compact(row.get(field) or ""))})
    metric = "营业收入" if match["metric"] == "营收" else match["metric"]
    period, anchor = match["period"], "本年" if match["this_year"] else ""
    if period.startswith("本季"):
        # 本季 is the quarter the disclosure reports, never the calendar quarter of the date.
        period, anchor = "季度", "本季"
    return FactRequest(names, [metric], period, "", match["unit"] or "", "", anchor)


def match_facts(question: str, articles: list[dict], days: list[str]) -> dict | None:
    def fail(reason):
        return {"route": "refusal", "answer": "无法完整回答。" + reason, "sources": []}

    request = requested(question)
    if not request:
        request = quarterly_request(question, articles)
        if not request:
            return None
        if len(request.entities) != 1:
            return fail("无法唯一确认公司简称，请提供完整公司名称。")
    # The lookup has a single shared unit, so never silently discard a second one.
    if request.conflicting_units:
        return fail("提问中有不同的单位，请确认单位或分开提问。")
    entities, metrics, period, scope = request[:4]
    wanted = quarter_parts(period)
    year = wanted[0] if wanted else None
    if request.anchor == "本年":
        if not days:
            return fail("没有指定查询日期，无法确定「本年」是哪一年。")
        if len({day[:4] for day in days}) != 1:
            return fail("查询日期跨年，无法确定「本年」所属年份。")
        year = days[0][:4]

    # Keep conflicting units and all possible periods for 本季 until ambiguity checks.
    candidates, resolved = [], {}
    for row in articles:
        if days and row.get("market_date") not in days:
            continue
        for fact in extract(row["text"]):
            if not request.matches_dimensions(fact):
                continue
            parts = quarter_parts(fact.period)
            if parts and (year or request.anchor or parts[0]):
                written, quarter = parts
                found = report_year(written, quarter, row.get("market_date") or "")
                if not found:
                    if not year:
                        return fail("无法确认报告期或该季度尚未结束，请核对公告。")
                    continue
                if year and found != year:
                    continue
                resolved[id(fact)] = f"{found}年第{'一二三四'[quarter - 1]}季度"
            candidates.append((fact, row))

    def report_period(fact):
        return resolved.get(id(fact), fact.period)

    lines, facts, sources = [], [], {}
    # The most recent publication is not necessarily the most recent quarter.
    if period == "季度" and len({report_period(f) for f, _ in candidates}) > 1:
        return fail("材料涵盖多个报告期，请指定季度。")
    # For undated comparisons use the same latest publication day for all legs.
    if not days:
        days = [max((row["market_date"] for _, row in candidates), default="")]
    # A generic quote may refer to a single session only, including across legs.
    if metrics == ["报价"]:
        sessions = {f.metric for f, r in candidates if r["market_date"] in days}
        if len(sessions) > 1:
            return fail("报价时段不唯一，请明确早盘、午间、盘中、开盘或收盘。")
        if sessions:
            metrics = list(sessions)
    for day in days:
        for entity in entities:
            volume_unit = None
            for metric in metrics:
                key = f"{day}，{entity}{period}{scope}{metric}".lstrip("，")
                matches = [(f, r) for f, r in candidates if r["market_date"] == day
                           and f.entity == entity and f.metric == metric]
                if not matches:
                    return fail(f"没有可核实的{key}记录。")
                if len({(f.entity, f.metric, report_period(f), f.scope, f.number) for f, _ in matches}) != 1:
                    return fail(f"{key}存在不同口径或相互冲突的记录，请缩小范围。")
                fact, row = matches[0]
                if not fact.unit_matches_metric:
                    return fail(f"{key}的原文单位与指标不符。")
                if not request.accepts_unit(fact.unit):
                    return fail(f"{key}与提问所用单位不一致。")
                if metric in VOLUME_METRICS:
                    # The user may have omitted units altogether. Check the
                    # matched disclosures for this company and day as well.
                    if volume_unit is not None and fact.unit != volume_unit:
                        return fail("原文中产量和销量的单位不一致，请核对单位或分开提问。")
                    volume_unit = fact.unit
                source_id = row["id"]
                if source_id not in sources:
                    fields = {k: row[k] for k in ("feed", "text", "title", "published_at", "source_url") if k in row}
                    sources[source_id] = {**fields, "source_id": source_id, "ref": len(sources) + 1, "part": 0}
                ref = sources[source_id]["ref"]
                label = report_period(fact)
                note = ""
                if label != fact.period and fact.period.startswith("第"):
                    note = f"（原文写作「{fact.period}」，年份按发布日期 {row['market_date']} 判定）"
                lines.append(f"{day}，{entity}{label}{scope}{fact.metric} {fact.value} {fact.unit} [{ref}]{note}")
                facts.append({**asdict(fact), "date": day, "source_id": source_id, "ref": ref,
                              **({"report_period": label} if label != fact.period else {})})
    return {"route": "verified_facts", "answer": "\n".join(lines),
            "sources": list(sources.values()), "facts": facts}


def supported_claims(claim: str, sources: list[dict]) -> bool:
    """A model cannot borrow a number from an unrelated cited fact."""
    available = [(f, row["published_at"][:10]) for row in sources for f in extract(row["text"])
                 if f.unit_matches_metric]
    for sentence in re.split(r"[。；;\n]", claim):
        dates = {f"{int(y):04}-{int(m):02}-{int(d):02}" for y, m, d in DATE.findall(sentence)}
        body = DATE.sub("", sentence)
        assertions = extract(body)
        # Also bind short forms such as "WTI 75美元/桶", without inferring a close.
        for part in re.split(r"[,，]", body):
            part = compact(part)
            match = INSTRUMENT.match(part)
            if not match:
                continue
            tail = part[match.end():].lstrip(":为是的")
            amount = AMOUNT.fullmatch(tail)
            # A change in inventories and the new total are different quantities.
            if "库存" in tail and AMOUNT.search(tail) and not any(
                f.entity == name(match, ALIASES) and f.metric.startswith("库存") for f in assertions
            ):
                return False
            if amount and not any(f.entity == name(match, ALIASES)
                                  and f.number == (Decimal(amount[1]), amount[2])
                                  and (not dates or dates == {day}) for f, day in available):
                return False
        for fact in assertions:
            if not any(f.key == fact.key and f.number == fact.number and (not dates or dates == {day})
                       for f, day in available):
                return False
    return True
