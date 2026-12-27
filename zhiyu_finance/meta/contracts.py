"""Version 1 data contract. Only Candidate is visible to a judge."""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Annotated, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Verdict = Literal["PASS", "FAIL"]
Support = Literal["S", "C", "U"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class Evidence(Record):
    ref: PositiveInt
    text: Text


class Candidate(Record):
    case_id: Text
    question: Text
    evidence: list[Evidence]
    answer: Text
    citations: list[PositiveInt]

    @model_validator(mode="after")
    def unique_refs(self):
        if len({e.ref for e in self.evidence}) != len(self.evidence):
            raise ValueError("duplicate evidence ref")
        # Out-of-range citations can be deliberate errors in a candidate.
        return self

    def visible(self) -> dict:
        return self.model_dump(exclude={"case_id"})


class Manifest(Record):
    case_id: Text
    input_hash: Digest
    pair_id: Text
    event_group_id: Text
    doc_family_id: Text
    table_family_id: Text | None
    origin: Literal["synthetic", "historical", "reconstructed", "observed"]
    split: Literal["dev", "blind", "audit"]
    intervention: Literal["answer", "evidence", "citation"]
    category: Annotated[str, StringConstraints(pattern=r"^M(0[1-9]|1[0-2])$")]
    doc_version: Text
    source_note: Text


class Claim(Record):
    id: Text
    text: Text
    label: Support
    evidence_refs: list[PositiveInt]
    quotes: list[Text]


class Annotation(Record):
    case_id: Text
    input_hash: Digest
    status: Literal["provisional", "disputed", "adjudicated"]
    annotator: Text
    version: Text
    verdict: Verdict | None
    answerable: bool
    refused: bool
    refusal_correct: bool | None
    complete: bool | None
    citation_quality: Literal["supported", "wrong", "missing", "redundant", "na"]
    reason: Text
    claims: list[Claim]

    def check(self, candidate: Candidate):
        if self.status != "disputed" and self.verdict is None:
            raise ValueError("missing verdict")
        if self.refused != (self.refusal_correct is not None):
            raise ValueError("refusal_correct applies only to refusals")
        if len({c.id for c in self.claims}) != len(self.claims):
            raise ValueError("duplicate claim id")
        evidence = {e.ref: e.text for e in candidate.evidence}
        for claim in self.claims:
            if claim.label != "U" and not claim.quotes:
                raise ValueError("supported/contradicted claims require evidence")
            for ref, quote in zip(claim.evidence_refs, claim.quotes, strict=True):
                if ref not in evidence or quote not in evidence[ref]:
                    raise ValueError(f"unlocatable quote: {claim.id}")


def fingerprint(value) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _unique(pairs):
    result = {}
    for key, val in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = val
    return result


def parse_json(text: str):
    return json.loads(text, object_pairs_hook=_unique)


T = TypeVar("T", bound=Record)


def records(path: Path, model: type[T]):
    with path.open(encoding="utf-8-sig") as source:
        for line_no, line in enumerate(source, 1):
            try:
                yield model.model_validate(parse_json(line))
            except ValueError as exc:
                # Do not echo the record, which can include unpublished source material.
                raise ValueError(f"{path.name}:{line_no}: invalid {model.__name__}") from exc


def indexed(path: Path, model: type[T]) -> dict[str, T]:
    rows = {}
    for record in records(path, model):
        if record.case_id in rows:
            raise ValueError(f"{path.name}: duplicate case_id {record.case_id}")
        rows[record.case_id] = record
    if not rows:
        raise ValueError(f"empty file: {path.name}")
    return rows


def load_dataset(folder: Path):
    inputs = indexed(folder / "inputs.jsonl", Candidate)
    manifest = indexed(folder / "manifest.jsonl", Manifest)
    annotations = indexed(folder / "annotations.jsonl", Annotation)
    if not inputs.keys() == manifest.keys() == annotations.keys():
        raise ValueError("case IDs differ across inputs, manifest and annotations")

    families, pairs = {}, defaultdict(list)
    for key, candidate in inputs.items():
        meta, label = manifest[key], annotations[key]
        if not meta.input_hash == label.input_hash == fingerprint(candidate.model_dump()):
            raise ValueError(f"{key}: stale manifest or annotation")
        label.check(candidate)
        pairs[meta.pair_id].append(key)
        for field in ("event_group_id", "doc_family_id", "table_family_id"):
            family = getattr(meta, field)
            if family and families.setdefault((field, family), meta.split) != meta.split:
                raise ValueError(f"split leakage: {field}")

    for pair, keys in pairs.items():
        if len(keys) != 2:
            raise ValueError(f"{pair}: expected two candidates")
        left, right = keys
        a, b = manifest[left], manifest[right]
        for field in ("category", "intervention", "event_group_id", "split", "origin"):
            if getattr(a, field) != getattr(b, field):
                raise ValueError(f"{pair}: inconsistent {field}")
        x, y = inputs[left].visible(), inputs[right].visible()
        changed = {field for field in x if x[field] != y[field]}
        if changed != {"citations" if a.intervention == "citation" else a.intervention}:
            raise ValueError(f"{pair}: expected only {a.intervention} to change")
    return inputs, manifest, annotations
