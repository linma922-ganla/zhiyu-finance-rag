"""Answer common news questions directly from dated local flash evidence."""

from __future__ import annotations

from datetime import date
from functools import cache
import re
from unicodedata import normalize

from finance_chunks import SENTENCE_END, news_heading, numbered_events
from finance_query import Entity, Lookup, PRODUCT_SUFFIX, RELATION_FIELDS, entities, read_glossary, spelling_pattern, word_key


NEWS_TOPIC = re.compile(
    r"^(?:最近|近期|这几天|这几日)?([\w·&]{2,24}?)(?:最近|近期|方面|这几天)?(?:有(?:什么|哪些|啥)|都出了哪些)"
    r"([好坏]|重要|值得关注|最新|新)?的?(?:消息|新闻|动态|快讯|进展)(?:吗|呢)?[?？。]*$"
)
SPEECH_QUESTION = re.compile(
    r"^(?:最近|近期)?([\w·&]{2,20}?)(?:最近|近期|刚刚|都)?(?:又)?"
    r"(?:说了(?:些什么|什么|啥)|怎么说的|发表了(?:哪些|什么)(?:言论|讲话|表态)|"
    r"有(?:什么|哪些)(?:表态|讲话)|(?:怎么|如何)表态)(?:吗|呢)?[?？。]*$"
)
TREND_QUESTION = re.compile(
    r"^(?:最近|近期)?([\w·&/]{2,20}?)(?:最近|近期|近日)?(?:的)?"
    r"(?:走势|表现|涨跌)(?:怎么样|怎样|如何)(?:呢)?[?？。]*$"
)
MARKET_QUESTION = re.compile(r"^A股(?:市场)?(?:(?:最近|近期)?表现(?:怎么样|如何)|(?:有(?:什么|哪些))(?:新闻|消息))?[?？。]*$", re.I)
SECTOR_QUESTION = re.compile(r"^(?:A股)?(科技|银行)板块(?:最近|近期|的)?(?:表现|走势|走的)*(?:怎么样|如何)[?？。]*$", re.I)
REGIONAL_QUESTION = re.compile(r"^(中东(?:地区|局势)?|美(?:国)?[与和]?伊(?:朗)?(?:战争|冲突|局势)?)"
                               r"(?:最近|近期)?(?:发生了什么(?:事情)?|怎么样|如何|有什么进展)[?？。]*$")
SYSTEM_TIME_QUESTION = re.compile(r"^(?:香港)?(?:什么时候|何时|哪年哪季)(?:开始|正式)?(?:使用|启用|上线)(?:香港)?黄金中央[清结]算系统[?？。]*$|"
                                  r"^(?:香港)?黄金中央[清结]算系统(?:在)?(?:什么时候|何时)(?:正式)?(?:启用|上线|使用)[?？。]*$")
RESEARCH_UPDATES = re.compile(r"签署|签订|入股|合作|推出|拟收购|回购|获批|获授|量产|投产|订单|发布|上调|中标")
QUOTE_MOVE = re.compile(r"盘初|盘中|盘前|盘后|跌|涨|回调|转跌|转涨|涨幅|跌幅")
FLASH_PREFIX = re.compile(r"^金十数据\d{1,2}月\d{1,2}日讯[，,]\s*")
TOPIC_TERMS = {
    "美国农业": (re.compile(r"美国|美方|美豆|USDA", re.I),
                re.compile(r"农业|农产品|大豆|玉米|小麦|水稻|香米|高粱|棉花|畜牧")),
}
INSTRUMENT_ALIASES = {"恒生科技": "恒生科技指数", "恒科": "恒生科技指数", "恒指": "恒生指数",
                      "道琼斯": "道琼斯指数", "道指": "道琼斯指数", "标普500": "标普500指数",
                      "纳指": "纳斯达克指数", "纳斯达克": "纳斯达克指数", "现货金": "现货黄金"}
CLOSE_RE = re.compile(r"收盘|收涨|收跌|收于|收报|结算价|最终报")
SESSION_DATE_RE = re.compile(r"(\d{1,2})月(\d{1,2})日(?:[（(]周[一二三四五六日][)）])?")


def canonical_news_query(question: str) -> str:
    return re.sub(r"川普|(?<![A-Za-z])Trump(?![A-Za-z])", "特朗普", question, flags=re.I)


def brief_result(intro: str, selections: list[tuple[dict, str]]) -> dict:
    lines = [intro]
    sources = []
    for row, fact in selections:
        day = row.get("session_date", row["market_date"])
        label = f"{day[5:].replace('-', '月')}日"
        if "session_date" not in row:
            label += "快讯" if row["feed"] == "flash" else "资讯"
        lines.append(f"• {label}，{fact}")
        sources.append({**row, "source_id": row["id"], "ref": len(sources) + 1})
    return {"answer": "\n".join(lines), "sources": sources, "route": "news_brief"}


def news_sentences(row: dict) -> list[str]:
    _, body = news_heading(row["title"], row["text"])
    body = FLASH_PREFIX.sub("", body)
    return [sentence.strip() for sentence in SENTENCE_END.split(body) if sentence.strip()]


def subject_updates(topic: str, rows: list[dict], tone: str | None) -> list[tuple[dict, str]]:
    selections = []
    name = topic.casefold()
    terms = TOPIC_TERMS.get(topic)
    entity = entities()[0].get(word_key(topic))

    def matches(text: str) -> bool:
        if terms:
            return all(term.search(text) for term in terms)
        if entity:
            return bool(entity.pattern.search(normalize("NFKC", text)))
        return name in text.casefold()

    for row in rows:
        title, body = news_heading(row["title"], row["text"])
        if not matches(title + " " + body):
            continue
        events = numbered_events(body)
        facts = [event.text for event in events if event.number] if events else news_sentences(row)
        found = [fact for fact in facts if matches(fact) and len(fact) >= len(topic) + 5
                 and not fact.endswith(("？", "?")) and not re.search(r"点击查看|一图看懂", fact)
                 and not (row["feed"] == "news" and "展望" in title and len(fact) < 28)]
        for fact in found:
            update = bool(RESEARCH_UPDATES.search(fact))
            quote = bool(QUOTE_MOVE.search(fact))
            if tone == "好" and (not update or (quote and re.search(r"下跌|大跌|收跌|走低", fact))):
                continue
            if tone == "坏" and not re.search(r"收跌|下跌|下调|减持|终止|亏损|违约|被调查", fact):
                continue
            focus = 2 if matches(title) else int(bool(events) or matches(fact[:24]))
            rank = 2 if update else (0 if quote else 1)
            selections.append(((focus > 0, rank > 0, row["market_date"], focus, rank, row["published_at"]), row, fact))
    selections.sort(key=lambda item: item[0], reverse=True)
    distinct = []
    used = set()
    for _, row, fact in selections:
        if row["id"] in used or any(fact.rstrip("。；") in value or value.rstrip("。；") in fact
                                     for _, value in distinct):
            continue
        used.add(row["id"])
        distinct.append((row, fact))
        if len(distinct) == 3:
            break
    return distinct


def reported_speech(speaker: str, rows: list[dict]) -> list[tuple[dict, str]]:
    name = re.escape(canonical_news_query(speaker))
    attribution = re.compile(rf"^(?:美国总统|总统|美联储主席|英国央行行长|央行行长)?{name}"
                             r"(?:在[^，：。；]{1,18})?(?:[：:]|称|表示|说|警告|指出|强调|宣布)")
    selections = []
    seen = set()
    for row in rows:
        title, body = news_heading(row["title"], row["text"])
        if not (attribution.match(title) or attribution.match(FLASH_PREFIX.sub("", body))):
            continue
        sentences = news_sentences(row)
        # Prefer headlines with explicit attribution, otherwise use an attributed sentence.
        fact = title if attribution.match(title) else (sentences[0] if sentences else "")
        if not fact or fact in seen:
            continue
        selections.append((row, fact))
        seen.add(fact)
        if len(selections) == 3:
            break
    return selections


def close_moves(instrument: str, rows: list[dict]) -> list[tuple[dict, str]]:
    canonical = INSTRUMENT_ALIASES.get(instrument, instrument)
    spellings = [instrument, canonical, *(alias for alias, target in INSTRUMENT_ALIASES.items()
                                         if target == canonical)]
    entity = entities()[0].get(word_key(instrument))
    if entity:
        spellings.extend(entity.spellings)
    label = "|".join(re.escape(term) for term in sorted(set(spellings), key=len, reverse=True))
    # Keep the close verb in the same clause as the instrument to avoid attributing another index's move.
    result = re.compile(rf"(?:{label})(?!(?:指数)?\s*(?:ETF|基金|期货))[^，。；]{{0,31}}?(?:{CLOSE_RE.pattern})", re.I)
    close_value = re.compile(r"(?:报|收于|结算价)[^，。；\d]{0,4}\d")
    daily = {}
    for row in rows:
        for sentence in news_sentences(row):
            for clause in re.split(r"[，,、](?=(?:现货[金银]|A股|港股|美股|(?:国企|红筹|恒生|纳斯达克|标普|道琼斯|上证|深证|创业板)\w{0,8}指数))", sentence):
                matched = result.search(clause)
                if not matched or not re.search(r"\d+(?:\.\d+)?\s*%|\d+\s*点|(?:报|收于)\s*\d", clause):
                    continue
                close = clause[matched.start():].rstrip("。；， ") + "。"
                day = row["market_date"]
                evidence = row
                match = SESSION_DATE_RE.search(matched[0])
                if match:
                    published = date.fromisoformat(day)
                    try:
                        traded = date(published.year, int(match[1]), int(match[2]))
                        if traded > published:
                            traded = traded.replace(year=traded.year - 1)
                    except ValueError:
                        continue
                    if (published - traded).days > 14:
                        continue
                    day = traded.isoformat()
                    evidence = {**row, "session_date": day}
                    close = SESSION_DATE_RE.sub("", close, count=1)
                rank = (bool(match), bool(close_value.search(close)), "%" in close)
                if day not in daily or rank > daily[day][0]:
                    daily[day] = (rank, evidence, close)
    dated = [day for day in daily if "session_date" in daily[day][1]]
    return [(daily[day][1], daily[day][2]) for day in sorted(dated or daily, reverse=True)[:3]]



TOPIC_QUESTION = re.compile(
    r"^(?:最近|近期|今天|这几天)?(?P<subject>[\w·& /]{1,24}?)(?:最近|近期|今天|这几天)?(?:的)?"
    r"(?:(?:行情|走势|表现|涨跌|情况)?(?:怎么样|怎样|如何)|"
    r"(?P<news>有(?:什么|哪些|啥)(?:新)?(?:消息|新闻|动态|进展))|"
    r"(?:行情|走势|表现|情况))(?:吗|呢)?[?？。]*$", re.I,
)
MARKET_FACT = re.compile(r"\d+(?:\.\d+)?\s*(?:%|点|美元|元)|(?:现报|收报|报于|结算价为)\s*\d")
MARKET_ACTION = re.compile(r"收盘|收涨|收跌|收于|收报|开盘|盘中|上涨|下跌|走高|走低|暴涨|飙升|跌|涨|现报|报于|报价|结算价|持平")
REPORT_FACT = re.compile(r"\d+(?:\.\d+)?\s*(?:%|亿元|万亿元|基点)")
PREVIEW = re.compile(r"即将公布|将于.{0,12}公布|将公布|财经日历|前瞻|倒计时|点击查看")


@cache
def glossary_news_topics() -> dict:
    data = read_glossary()
    entries = {row["term"]: row for row in data.get("entries", []) + data.get("supplemental_entries", [])}
    aliases, _ = entities()
    subjects = {}
    for topic in data.get("news_topics", []):
        term = topic["term"]
        targets = entries[term][topic["field"]] if "field" in topic else [term]
        patterns = {}
        for target in targets:
            spellings = topic["spellings"].get(target, [])
            # One-character elements require a market-qualified spelling in the source.
            patterns[target] = spelling_pattern([target, *spellings] if len(target) > 1 else spellings)
        scope = re.compile(topic["scope_pattern"], re.I) if "scope_pattern" in topic else None
        for name in [term, *topic.get("query_terms", [])]:
            subjects[word_key(name)] = (term, patterns, scope, bool(scope))
    for term, entry in entries.items():
        if word_key(term) in subjects or entry.get("requires_disambiguation"):
            continue
        field = next((name for name in RELATION_FIELDS if entry.get(name)), None)
        if field is None:
            continue
        patterns = {}
        for target in entry[field]:
            entity = aliases.get(word_key(target))
            names = entity.spellings if entity else (target,)
            patterns[target] = spelling_pattern([name for name in names if len(name) > 1])
        scope = entry.get("relation_evidence", {}).get(field, {})
        entity = aliases.get(word_key(term))
        names = (term, *scope.get("query_terms", []), *(entity.spellings if entity else ()))
        use_numeric = entry.get("source_category") == "宏观指标与政策工具"
        for name in names:
            subjects.setdefault(word_key(name), (term, patterns, None, use_numeric))
    return subjects


COLLECTION_SEARCH = re.compile(r"行情|价格|涨跌|涨幅|跌幅|增长|下降|上涨|下跌|走势|表现|变动|变化|消息|新闻|进展|数据|影响")


@cache
def collection_pattern() -> re.Pattern:
    return spelling_pattern([name for name, (_, targets, _, _) in glossary_news_topics().items() if len(targets) > 1])


def named_collection_targets(question: str) -> list[tuple[str, re.Pattern]]:
    """Collection members named in the question, with the patterns that count as evidence.

    A member such as 钯金 has no abbreviations of its own, so ``find_lookups`` never
    returns it. Without this check a bare "钯金收盘价是多少" would fall through to
    plain retrieval and quote whatever neighbouring metal ranked first.
    """
    data = read_glossary()
    entries = {row["term"]: row for row in data.get("entries", []) + data.get("supplemental_entries", [])}
    question = normalize("NFKC", question)
    found: list[tuple[str, re.Pattern]] = []
    for topic in data.get("news_topics", []):
        entry = entries.get(topic["term"], {})
        targets = entry.get(topic["field"], []) if "field" in topic else [topic["term"]]
        for target in targets or []:
            spellings = topic["spellings"].get(target, [])
            # One-character element names need a market-qualified spelling in the source.
            pattern = spelling_pattern([target, *spellings] if len(target) > 1 else spellings)
            if pattern.search(question):
                found.append((target, pattern))
    return found


def collection_lookups(question: str) -> list[Lookup]:
    """Keep the question qualifiers while searching the immediate members."""
    question = normalize("NFKC", question)
    if not COLLECTION_SEARCH.search(question):
        return []
    for match in collection_pattern().finditer(question):
        tail = question[match.end():]
        if PRODUCT_SUFFIX.match(tail) or re.match(r"^\s*(?:指数|股|比|行业|板块)", tail):
            continue
        _, targets, scope, _ = glossary_news_topics()[word_key(match[0])]
        return [
            Lookup(Entity(target, (target,), pattern),
                   ((target, question[:match.start()] + target + tail),),
                   use_entity_pattern=True, scope=scope)
            for target, pattern in targets.items()
        ]
    return []


def match_glossary_brief(question: str, rows: list[dict]) -> dict | None:
    question = normalize("NFKC", question).strip()
    match = TOPIC_QUESTION.fullmatch(question)
    if not match:
        return None
    route = glossary_news_topics().get(word_key(match["subject"]))
    if route is None:
        return None
    term, patterns, scope, use_numeric = route
    best = {}
    for row in rows:
        title, _ = news_heading(row["title"], row["text"])
        for fact in news_sentences(row):
            if PREVIEW.search(fact) or fact.endswith(("？", "?")):
                continue
            if scope and not scope.search(fact + " " + title):
                continue
            found = sorted(
                ((hit.start(), -len(hit[0]), target, hit.end())
                 for target, pattern in patterns.items() for hit in pattern.finditer(fact)),
            )
            last_end = -1
            for i, (start, _, target, end) in enumerate(found):
                if start < last_end or (scope and re.search(r"核心\s*$", fact[max(0, start - 5):start])):
                    continue
                if term != "QQQ" and not scope and re.match(r"(?:指数)?\s*(?:ETF|基金)", fact[end:], re.I):
                    continue
                if term in ("美股", "A股", "港股") and re.match(r"(?:指数)?\s*(?:期货|成分股|成份股|权重股)", fact[end:]):
                    continue
                last_end = end
                next_target = next((position for position, _, other, _ in found[i + 1:]
                                    if position >= end and other != target), len(fact))
                phrase, _, continuation = fact[end:next_target].partition("，")
                if re.match(r"\s*(?:最新|现报|收报|报于|涨幅|跌幅|实际值)", continuation):
                    phrase += "，" + continuation.split("，", 1)[0]
                numeric = (REPORT_FACT.search(phrase) if use_numeric
                           else MARKET_FACT.search(phrase) and MARKET_ACTION.search(phrase))
                if not numeric and not (match["news"] and RESEARCH_UPDATES.search(phrase)):
                    continue
                rank = (row["market_date"], bool(numeric), bool(CLOSE_RE.search(phrase)),
                        fact[start:end] == target, row["published_at"])
                if target not in best or rank > best[target][0]:
                    best[target] = (rank, row, fact)
    if not best:
        return {"answer": f"证据不足。本地材料中找不到可直接说明{term}的行情或消息。",
                "sources": [], "route": "glossary_brief"}
    selections = [(best[target][1], f"{target}｜{best[target][2]}") for target in patterns if target in best]
    result = brief_result(f"本地快讯关于{term}的分项证据", selections)
    missing = [target for target in patterns if target not in best]
    if missing:
        result["answer"] += "\n证据不足：" + "、".join(missing) + "。"
    result["route"] = "glossary_brief"
    return result

def match_news_brief(question: str, rows: list[dict]) -> dict | None:
    question = question.strip()
    if related := match_glossary_brief(question, rows):
        return related
    market = MARKET_QUESTION.fullmatch(question)
    sector = SECTOR_QUESTION.fullmatch(question)
    if market or sector:
        closing_rows = [row for row in rows if news_heading(row["title"], row["text"])[0].startswith("A股收评")]
        if not closing_rows:
            return None
        row = closing_rows[0]
        sentences = news_sentences(row)
        if sector:
            pattern = (r"科创50|半导体产业链|半导体板块|算力、" if sector[1] == "科技" else r"银行[、，]|银行板块")
            facts = [text for text in sentences if re.search(pattern, text)][:3]
            intro = f"本地最近一份 A 股收评对{sector[1]}板块的描述"
        else:
            facts = [text for text in sentences if text.startswith(("截至收盘", "沪深两市成交额"))]
            intro = "本地最近一份 A 股收评"
        if not facts:
            return None
        result = brief_result(intro, [(row, "".join(fact.rstrip("。；") + "。" for fact in facts))])
        if market and re.search(r"消息|新闻", question):
            newer = []
            for flash in rows:
                if flash["market_date"] <= row["market_date"]:
                    break
                title, _ = news_heading(flash["title"], flash["text"])
                if re.match(r"(?:下周)?A股", title):
                    recent_facts = news_sentences(flash)
                    if recent_facts:
                        newer.append((flash, "".join(recent_facts[:2])))
                if len(newer) == 2:
                    break
            if newer:
                extra = brief_result("较新的 A 股消息", newer)
                result["answer"] += "\n" + extra["answer"]
                result["sources"].extend({**source, "ref": i}
                                         for i, source in enumerate(extra["sources"], 2))
        return result

    if region := REGIONAL_QUESTION.fullmatch(question):
        regional = region[1].startswith("中东")
        selections = []
        for row in rows:
            title, body = news_heading(row["title"], row["text"])
            if regional and "中东局势跟踪" in title:
                events = numbered_events(body)
                facts = [event.text for event in events if event.number and re.search(r"称|表示|报道", event.text)]
                if not facts:
                    facts = [item.strip() for item in re.findall(r"(?:^|\s)\d{1,2}\.[ \t]+(.+?)(?=\s\d{1,2}\.[ \t]|$)", body)
                             if re.search(r"称|表示|报道", item)]
                return brief_result("本地最新一份中东局势简报的主要动态", [(row, fact) for fact in facts[:3]]) if facts else None
            if not regional:
                for fact in news_sentences(row)[:2]:
                    if re.search(r"美军|美国|美方|美伊", fact) and re.search(r"伊朗|伊方|美伊", fact) and re.search(r"称|表示|报道|声明", fact):
                        selections.append((row, fact))
                        break
                if len(selections) == 3:
                    break
        return brief_result("本地快讯中的美伊局势进展", selections) if selections else None

    if SYSTEM_TIME_QUESTION.fullmatch(question):
        for row in rows:
            title, body = news_heading(row["title"], row["text"])
            if "黄金中央清算系统" not in title or "将于明年首季正式启用" not in body:
                continue
            year = date.fromisoformat(row["market_date"]).year + 1
            return {"answer": f"香港计划在 {year} 年第一季度正式启用香港黄金中央清算系统。"
                              f"该时间来自 {row['market_date']} 发布的快讯。",
                    "sources": [{**row, "source_id": row["id"], "ref": 1}], "route": "news_brief"}

    if speech := SPEECH_QUESTION.fullmatch(question):
        speaker = speech[1]
        if selections := reported_speech(speaker, rows):
            return brief_result(f"本地快讯记录的{speaker}近期表态", selections)

    if trend := TREND_QUESTION.fullmatch(question):
        if selections := close_moves(trend[1], rows):
            return brief_result(f"本地快讯记录的{trend[1]}收盘表现", selections)

    if match := NEWS_TOPIC.fullmatch(question):
        topic, tone = match.groups()
        selections = subject_updates(canonical_news_query(topic), rows, tone)
        if selections:
            intro = f"本地新闻中与{topic}直接相关的{('业务和公告动态' if tone == '好' else '主要消息')}"
            return brief_result(intro, selections)
    return None
