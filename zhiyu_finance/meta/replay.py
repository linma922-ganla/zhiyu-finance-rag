"""Offline replay of simulated responses. Never send annotations to a judge."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from random import Random
from typing import Annotated, Literal

from pydantic import Field, PositiveInt, ValidationError, model_validator

from .contracts import (Candidate, Digest, Record, Support, Text, Verdict, fingerprint,
                        indexed, load_dataset, parse_json)
from .metrics import summarize

VERSION = "meta-v1"
SIMULATOR = "mock-protocol-v1"
WARNING = "模拟 Judge · 仅验证统计逻辑，不代表真实模型表现"
Nonnegative = Annotated[float, Field(ge=0)]


class Reply(Record):
    verdict: Verdict
    # None means verdict-only; {} means the judge explicitly found no claims.
    claims: dict[Text, Support] | None = None


class Plan(Record):
    kind: Literal["plan"]
    version: Literal["meta-v1"]
    judge: Literal["mock-protocol-v1"]
    simulated: bool = Field(strict=True)
    seed: int
    repeats: PositiveInt = Field(le=100)
    inputs: dict[Text, Digest] = Field(min_length=1)

    @model_validator(mode="after")
    def only_simulated(self):
        if not self.simulated:
            raise ValueError("simulation only")
        return self


class Attempt(Record):
    kind: Literal["attempt"]
    simulated: bool = Field(strict=True)
    case_id: Text
    replicate: PositiveInt
    input_hash: Digest
    outcome: Literal["response", "timeout", "error", "skipped"]
    raw: str | None
    latency_ms: Nonnegative | None = None
    input_tokens: Annotated[int, Field(ge=0)] | None = None
    output_tokens: Annotated[int, Field(ge=0)] | None = None
    peak_vram_mib: Nonnegative | None = None
    cost_usd: Nonnegative | None = None

    @model_validator(mode="after")
    def check_payload(self):
        if not self.simulated or (self.outcome == "response") != (self.raw is not None):
            raise ValueError("inconsistent outcome and raw response")
        return self


def _write_line(stream, record):
    stream.write(record.model_dump_json() + "\n")


def simulate(inputs_path: Path, log: Path, seed: int = 42, repeats: int = 3):
    """A shuffled test pattern, not a language model or a scoring heuristic."""
    inputs = indexed(inputs_path, Candidate)
    plan = Plan(kind="plan", version=VERSION, judge=SIMULATOR, simulated=True,
                seed=seed, repeats=repeats,
                inputs={key: fingerprint(row.model_dump()) for key, row in inputs.items()})
    rng = Random(seed)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("x", encoding="utf-8", newline="\n") as stream:
        _write_line(stream, plan)
        for trial in range(1, repeats + 1):
            keys = sorted(inputs)
            rng.shuffle(keys)
            for index, key in enumerate(keys):
                # Include faulty protocol paths without peeking at answers or labels.
                slot = index % 24
                outcome = {20: "timeout", 21: "error", 22: "skipped"}.get(slot, "response")
                raw = None
                if outcome == "response":
                    claims = {f"c{i+1}": rng.choice(("S", "C", "U")) for i in range(index % 4)}
                    raw = ("{broken" if slot == 23 else
                           Reply(verdict=rng.choice(("PASS", "FAIL")), claims=claims).model_dump_json())
                _write_line(stream, Attempt(kind="attempt", simulated=True, case_id=key,
                                            replicate=trial, input_hash=plan.inputs[key],
                                            outcome=outcome, raw=raw))
    return plan


def read_log(path: Path):
    attempts = {}
    with path.open(encoding="utf-8-sig") as stream:
        plan = Plan.model_validate(parse_json(stream.readline()))
        for line_no, line in enumerate(stream, 2):
            try:
                item = Attempt.model_validate(parse_json(line))
            except ValueError as exc:
                raise ValueError(f"corrupt log envelope at line {line_no}") from exc
            key = item.case_id, item.replicate
            if item.replicate > plan.repeats or plan.inputs.get(item.case_id) != item.input_hash:
                raise ValueError(f"unplanned attempt at line {line_no}")
            if key in attempts:
                raise ValueError(f"duplicate attempt at line {line_no}")
            attempts[key] = item
    return plan, attempts


def _parse(item, stale):
    if stale:
        return "stale", None, "input_changed"
    if item is None:
        return "missing", None, "no_log_entry"
    if item.outcome != "response":
        return item.outcome, None, item.outcome
    try:
        value = parse_json(item.raw)
    except ValueError:
        return "invalid", None, "invalid_json"
    try:
        return "ok", Reply.model_validate(value), None
    except ValidationError:
        return "invalid", None, "invalid_schema"


def _row(meta, label, item, include_provisional, stale):
    status, reply, reason = _parse(item, stale)
    use = label.status == "adjudicated" or (include_provisional and label.status == "provisional")
    gold = label.verdict if use else None
    predicted = reply.verdict if reply else None
    gold_claims = {c.id: c.label for c in label.claims} if use else {}
    predicted_claims = reply.claims if reply else None
    if not use:
        result = "unresolved"
    elif not reply:
        result = "unavailable"
    elif predicted == gold:
        result = "agreement"
    else:
        result = "false_accept" if predicted == "PASS" else "false_reject"
    row = dict(case_id=meta.case_id, pair_id=meta.pair_id, event_group_id=meta.event_group_id,
               category=meta.category, origin=meta.origin, split=meta.split, status=status,
               annotation_status=label.status, gold=gold, predicted=predicted,
               gold_claims=gold_claims, predicted_claims=predicted_claims, outcome=result,
               failure_kind=reason, annotation_reason=label.reason if use else None,
               input_hash=meta.input_hash, intervention=meta.intervention)
    if use:
        row["review"] = label.model_dump(include={
            "refused", "refusal_correct", "answerable", "complete", "citation_quality"})
    for field in ("latency_ms", "input_tokens", "output_tokens", "peak_vram_mib", "cost_usd"):
        row[field] = getattr(item, field, None)
    if use and predicted_claims is not None:
        row["claim_errors"] = {
            "missed": sorted(gold_claims.keys() - predicted_claims.keys()),
            "extra": sorted(predicted_claims.keys() - gold_claims.keys()),
            "disagree": sorted(k for k in gold_claims.keys() & predicted_claims.keys()
                               if gold_claims[k] != predicted_claims[k]),
        }
    return row


def stability(trials):
    """Equal weight per candidate. Never count two failing calls as agreement."""
    predictions = defaultdict(list)
    for trial in trials:
        for row in trial:
            if row["status"] == "ok":
                predictions[row["case_id"]].append(row["predicted"])
    rates = []
    for values in predictions.values():
        if len(values) >= 2:
            n = len(values)
            rates.append(sum(v * (v - 1) for v in Counter(values).values()) / (n * (n - 1)))
    return dict(eligible=len(rates), total=len(trials[0]), unanimous=rates.count(1.0),
                agreement=sum(rates) / len(rates) if rates else None)


def diagnostics(rows):
    """Index semantic mistakes separately from malformed or absent decisions."""
    groups = defaultdict(list)
    claim_groups = defaultdict(list)
    pairs = defaultdict(list)
    for row in rows:
        key = row["case_id"]
        pairs[row["pair_id"]].append(row)
        groups[row["outcome"]].append(key)
        for kind, ids in row.get("claim_errors", {}).items():
            for claim in ids:
                if kind == "disagree":
                    want, got = row["gold_claims"][claim], row["predicted_claims"][claim]
                    if got == "S":
                        kind_name = "false_support"
                    elif want == "S":
                        kind_name = "false_rejection"
                    else:
                        kind_name = "contradiction_vs_insufficient"
                else:
                    kind_name = kind
                claim_groups[kind_name].append([key, claim])
    pair_results = {}
    for pair, (a, b) in pairs.items():
        if any(r["gold"] is None or r["status"] == "stale" for r in (a, b)):
            decision = "excluded"
        elif any(r["status"] != "ok" for r in (a, b)):
            decision = "incomplete"
        elif a["outcome"] == b["outcome"] == "agreement":
            decision = "correct"
        elif a["gold"] == b["gold"]:
            decision = "changed" if a["predicted"] != b["predicted"] else "consistently_wrong"
        else:
            decision = "reversed" if a["predicted"] != b["predicted"] else "missed_flip"
        pair_results[pair] = dict(result=decision, ids=[a["case_id"], b["case_id"]])
    return dict(by_outcome=dict(groups), claim_errors=dict(claim_groups), pairs=pair_results)


def replay(folder: Path, log: Path, *, include_provisional=False):
    inputs, manifest, labels = load_dataset(folder)
    plan, attempts = read_log(log)
    if inputs.keys() != plan.inputs.keys():
        raise ValueError("dataset membership differs from log plan")
    if len({(m.origin, m.split) for m in manifest.values()}) != 1:
        raise ValueError("replay each origin and split separately")
    trials = []
    for trial in range(1, plan.repeats + 1):
        trials.append([_row(manifest[key], labels[key], attempts.get((key, trial)),
                             include_provisional, plan.inputs[key] != manifest[key].input_hash)
                       for key in sorted(inputs)])
    first = trials[0]
    groups = defaultdict(list)
    for row in first:
        groups[row["category"]].append(row)
    return dict(version=VERSION, simulated=True, warning=WARNING, judge=plan.judge, seed=plan.seed,
                include_provisional=include_provisional,
                annotations=dict(Counter(label.status for label in labels.values())),
                dataset_hash=fingerprint({key: m.model_dump() for key, m in manifest.items()}),
                annotation_hash=fingerprint({key: a.model_dump() for key, a in labels.items()}),
                log_hash=fingerprint([plan.model_dump(), *[attempts[k].model_dump() for k in sorted(attempts)]]),
                primary_replicate=1, summary=summarize(first),
                by_category={name: summarize(rows) for name, rows in sorted(groups.items())},
                stability=stability(trials), diagnostics=diagnostics(first), cases=first,
                repetitions=[dict(replicate=i, statuses=dict(Counter(r["status"] for r in rows)),
                                  decisions={r["case_id"]: (r["predicted"] or r["status"]) for r in rows})
                             for i, rows in enumerate(trials, 1)])
