"""Resolve financial vocabulary into evidence search terms."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import cache
import json
import logging
import re
from unicodedata import normalize

from .config import GLOSSARY_PATH


RELATION_FIELDS = ("representative_indicators", "direct_subcategories", "price_benchmarks")
# These labels need a market, an issuer or a product to identify a single entity.
CONTEXT_NAMES = {"央行", "证监会", "财政部", "商务部", "发改委", "国资委", "收益",
                 "美国银行", "非农", "现货", "市场", "银行", "通胀", "repo"}
PRODUCT_SUFFIX = re.compile(r"^\s*(?:指数)?\s*(?:ETF|基金|期货|期权|成分股|成份股)", re.I)


@cache
def read_glossary() -> dict:
    try:
        return json.loads(GLOSSARY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("无法读取金融词典。%s", exc)
        return {}


def word_key(word: str) -> str:
    return normalize("NFKC", word).strip().casefold()


def spelling_pattern(names: list[str]) -> re.Pattern:
    spellings = sorted(set(names), key=lambda name: (-len(name), name))
    alternatives = [
        (r"(?<![0-9A-Za-z])" if name[0].isascii() else "") + re.escape(name)
        + (r"(?![0-9A-Za-z])" if name[-1].isascii() else "")
        for name in spellings
    ]
    return re.compile("|".join(alternatives) or r"(?!)", re.I)


@dataclass(frozen=True)
class Entity:
    name: str
    spellings: tuple[str, ...]
    pattern: re.Pattern


@cache
def entities() -> tuple[dict[str, Entity], re.Pattern]:
    data = read_glossary()
    exact = defaultdict(set)
    family = defaultdict(dict)
    ambiguous = {word_key(word) for word in CONTEXT_NAMES}
    for entry in data.get("entries", []) + data.get("supplemental_entries", []):
        if entry.get("requires_disambiguation"):
            ambiguous.add(word_key(entry["term"]))
            continue
        name = entry.get("full_name")
        if not name:
            continue
        key = word_key(name)
        for spelling in (name, entry["term"], *entry.get("abbreviations", []), *entry.get("aliases", [])):
            normalized = normalize("NFKC", spelling).strip()
            folded = word_key(normalized)
            if len(folded) > 1:
                family[key].setdefault(folded, normalized)
                exact[folded].add(key)
    lookup = {}
    for canonical, variants in family.items():
        names = [value for key, value in variants.items()
                 if len(exact[key]) == 1 and key not in ambiguous]
        if not names:
            continue
        entity = Entity(variants.get(canonical, names[0]), tuple(names), spelling_pattern(names))
        for name in names:
            lookup[word_key(name)] = entity
    masked = [*lookup, *ambiguous]
    return lookup, spelling_pattern(masked)


@dataclass(frozen=True)
class Lookup:
    entity: Entity
    queries: tuple[tuple[str, str], ...]
    use_entity_pattern: bool = False
    scope: re.Pattern | None = None


def find_lookups(question: str) -> list[Lookup]:
    question = normalize("NFKC", question)
    lookup, pattern = entities()
    results = []
    seen = set()
    for match in pattern.finditer(question):
        entity = lookup.get(word_key(match[0]))
        if entity is None or entity.name in seen or len(entity.spellings) < 2:
            continue
        if PRODUCT_SUFFIX.match(question[match.end():]):
            continue
        seen.add(entity.name)
        other = sorted((name for name in entity.spellings if word_key(name) != word_key(match[0])),
                       key=lambda name: (name != entity.name, len(name), name))
        queries = [(match[0], question)]
        queries.extend((name, question[:match.start()] + name + question[match.end():]) for name in other)
        results.append(Lookup(entity, tuple(queries)))
        if len(results) == 4:
            break
    return results

