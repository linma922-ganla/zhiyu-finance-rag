"""Keep financial news events intact when the source exposes their boundaries."""

from dataclasses import dataclass
import re


INLINE_TITLE = re.compile(r"^\s*[【〖]([^】〗]{2,100})[】〗]\s*")
LIST_MARKER = re.compile(r"(?<![^\s。！？；])([1-9][0-9]?)[.．、](?=\s|[A-Za-z\u3400-\u9fff])")
SECTION_END = re.compile(
    r"(?:^|(?<=[\s。；]))(国内新闻|国际新闻|重要新闻|个股新闻|宏观新闻|"
    r"行业新闻|国内|国际|能源|农业/矿业/贵金属|美元|欧元|日元|英镑|澳元|加元)"
    r"[:：]?\s*$"
)
SENTENCE_END = re.compile(r"(?<=[。！？；!?;])\s*|(?<=\.)\s+|\n+")


@dataclass(frozen=True)
class NewsChunk:
    text: str
    section: str = ""
    group: int = 0
    number: int = 0


def news_heading(title: str, text: str) -> tuple[str, str]:
    match = INLINE_TITLE.match(text)
    if match and (not title or title.strip() == match[1].strip()):
        return title or match[1].strip(), text[match.end():]
    return title, text


def numbered_events(text: str) -> list[NewsChunk]:
    """Split only unambiguous lists with consecutive numbers within each group."""
    marks = list(LIST_MARKER.finditer(text))
    if not marks:
        return []
    pieces: list[NewsChunk] = []
    starts, sections = [], []
    groups, previous = [], 0
    section = ""
    for i, marker in enumerate(marks):
        number = int(marker[1])
        left = marks[i - 1].end() if i else 0
        prefix = text[left:marker.start()]
        heading = SECTION_END.search(prefix) if number == 1 else None
        starts.append(left + heading.start(1) if heading else marker.start())
        if number == 1:
            if i and previous < 2:
                return []
            groups.append(i)
            section = heading[1] if heading else ""
        elif not groups or number != previous + 1:
            return []
        sections.append((section, len(groups)))
        previous = number
    if previous < 2:
        return []
    preamble = text[:starts[0]].strip()
    if preamble:
        pieces.append(NewsChunk(preamble))
    for i, marker in enumerate(marks):
        end = starts[i + 1] if i + 1 < len(marks) else len(text)
        content = text[marker.end():end].strip()
        if not content:
            return []
        section, group = sections[i]
        pieces.append(NewsChunk(content, section, group, int(marker[1])))
    return pieces


def sentence_chunks(text: str, token_count, budget: int, hard_slice) -> list[str]:
    """Use complete sentences when possible and fall back for an oversized sentence."""
    if token_count(text) <= budget:
        return [text]
    chunks, pending = [], ""
    for sentence in filter(None, (part.strip() for part in SENTENCE_END.split(text))):
        if token_count(sentence) > budget:
            if pending:
                chunks.append(pending)
                pending = ""
            chunks.extend(hard_slice(sentence))
            continue
        candidate = f"{pending} {sentence}" if pending else sentence
        if pending and token_count(candidate) > budget:
            chunks.append(pending)
            pending = sentence
        else:
            pending = candidate
    if pending:
        chunks.append(pending)
    return chunks


def event_chunks(text: str, tokenizer, budget: int, hard_slice) -> list[NewsChunk]:
    def token_count(value: str) -> int:
        return len(tokenizer(value, add_special_tokens=False, verbose=False)["input_ids"])

    entries = numbered_events(text) or [NewsChunk(text)]
    chunks = []
    for entry in entries:
        # Keep an event intact whenever it fits within the encoder's context.
        target = min(120, tokenizer.model_max_length - 2) if entry.number else budget
        for part in sentence_chunks(entry.text, token_count, target, hard_slice):
            chunks.append(NewsChunk(part, entry.section, entry.group, entry.number))
    return chunks
