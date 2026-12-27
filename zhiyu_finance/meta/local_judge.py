"""Run the local V1 verdict judge on synthetic candidates or replay without a model."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, NonNegativeFloat, NonNegativeInt, model_validator

from .contracts import Candidate, Digest, Record, Text, fingerprint, indexed, load_dataset, parse_json
from .metrics import summarize
from .replay import diagnostics
from .trace import judge_status, recording

ROOT = Path(__file__).resolve().parents[2]
WARNING = "本地真实 Judge，合成开发集候选与全部给定证据，非线上草稿或端到端问答。"


class LocalRecord(Record):
    simulated: bool = Field(strict=True)

    @model_validator(mode="after")
    def real_only(self):
        if self.simulated:
            raise ValueError("simulated records are not local judge outputs")
        return self


class Plan(LocalRecord):
    kind: Literal["plan"]
    version: Literal["local-judge-v1"]
    judge: Literal["review_prompt-v1"]
    model: Text
    model_hash: Digest | None
    started_at: Text
    max_new_tokens: Literal[12]
    inputs: dict[Text, Digest] = Field(min_length=1)


class Attempt(LocalRecord):
    kind: Literal["attempt"]
    case_id: Text
    input_hash: Digest
    messages: list[dict[str, str]]
    model: Text | None
    raw: str | None
    failure_kind: Text | None
    finish_reason: Text | None
    latency_ms: NonNegativeFloat | None
    input_tokens: NonNegativeInt | None
    output_tokens: NonNegativeInt | None

    @model_validator(mode="after")
    def response_or_failure(self):
        if (self.raw is None) == (self.failure_kind is None):
            raise ValueError("expected exactly one of response or error")
        if self.raw is not None and (not self.messages or not self.model):
            raise ValueError("missing local model trace")
        return self


def _model_hash(folder):
    """Fingerprint local weights and configuration without exporting paths."""
    files = sorted(folder.glob("*.safetensors"))
    if not files:
        return None
    hashes = {}
    for path in files + sorted(folder.glob("*.json")):
        with path.open("rb") as stream:
            hashes[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return fingerprint(hashes)


def _new_file(path):
    path = path.resolve()
    if path.is_relative_to(ROOT):
        raise ValueError("评测输出必须位于仓库外")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("x", encoding="utf-8", buffering=1)


def _attempt(candidate, plan):
    from ..finance_rag import review_prompt
    from ..generator import generate_local

    raw = " ".join([candidate.answer, *(f"[{n}]" for n in candidate.citations)])
    evidence = "\n".join(f"[{item.ref}] {item.text}" for item in candidate.evidence)
    prompt = review_prompt(candidate.question, raw, evidence)
    failure = None
    with recording() as trace:
        try:
            generate_local(prompt, max_new_tokens=plan.max_new_tokens)
        except Exception as exc:
            # Never export exception messages (configuration, private paths, etc.).
            failure = "timeout" if isinstance(exc, TimeoutError) else "generation_error"
    events = {e["event"]: e for e in trace["events"]}
    messages = events.get("model_input", {}).get("messages", [])
    final = events.get("model_output", events.get("model_error", {}))
    if trace["incomplete"] or not messages or not final:
        failure = "incomplete_trace"
    elif failure != "timeout":
        failure = final.get("failure_kind", failure)
    return Attempt(kind="attempt", simulated=False, case_id=candidate.case_id,
                   input_hash=plan.inputs[candidate.case_id], messages=messages,
                   model=final.get("model"), raw=final.get("raw") if not failure else None,
                   failure_kind=failure, finish_reason=final.get("finish_reason"),
                   latency_ms=final.get("latency_ms"), input_tokens=final.get("input_tokens"),
                   output_tokens=final.get("output_tokens"))


def run(folder: Path, log: Path):
    """Only inputs.jsonl is opened from the dataset. Labels are replay-only."""
    from ..generator import GEN_DIR

    inputs = indexed(folder / "inputs.jsonl", Candidate)
    responses = parsed = 0
    failures = Counter()
    with _new_file(log) as sink:
        plan = Plan(kind="plan", version="local-judge-v1", judge="review_prompt-v1",
                    simulated=False, model=GEN_DIR.name, model_hash=_model_hash(GEN_DIR),
                    started_at=datetime.now(timezone.utc).isoformat(), max_new_tokens=12,
                    inputs={k: fingerprint(v.model_dump()) for k, v in inputs.items()})
        sink.write(plan.model_dump_json() + "\n")
        for candidate in inputs.values():
            attempt = _attempt(candidate, plan)
            sink.write(attempt.model_dump_json() + "\n")
            responses += attempt.raw is not None
            if attempt.failure_kind:
                failures[attempt.failure_kind] += 1
            elif judge_status(attempt.raw) == "invalid":
                failures["invalid_verdict"] += 1
            else:
                parsed += 1
            if attempt.failure_kind == "model_unavailable":
                break  # Preserve the full plan and avoid repeated failed loads.
    return dict(simulated=False, planned=len(inputs), responses=responses, parsed=parsed,
                failures=dict(failures),
                warning=WARNING, model=plan.model, model_hash=plan.model_hash)


def _read_log(log):
    attempts = {}
    with log.open(encoding="utf-8-sig") as source:
        plan = Plan.model_validate(parse_json(source.readline()))
        for line in source:
            item = Attempt.model_validate(parse_json(line))
            if item.case_id in attempts or plan.inputs.get(item.case_id) != item.input_hash:
                raise ValueError("duplicate, unknown or inconsistent local attempt")
            attempts[item.case_id] = item
    return plan, attempts


def _decision(item, stale):
    if stale:
        return "stale", None, "input_changed"
    if item is None:
        return "missing", None, "no_log_entry"
    if item.failure_kind:
        status = {"timeout": "timeout", "context_limit": "skipped"}.get(item.failure_kind, "error")
        return status, None, item.failure_kind
    verdict = judge_status(item.raw)
    if verdict == "invalid":
        return "invalid", None, "invalid_verdict"
    return "ok", verdict, None


def replay(folder: Path, log: Path, *, include_provisional=False):
    """Score saved raw answers, including planned examples with no response."""
    inputs, manifest, labels = load_dataset(folder)
    plan, attempts = _read_log(log)
    if inputs.keys() != plan.inputs.keys():
        raise ValueError("dataset membership differs from log plan")
    if any((m.origin, m.split) != ("synthetic", "dev") for m in manifest.values()):
        raise ValueError("this baseline only accepts the synthetic development set")
    rows = []
    for key, meta in manifest.items():
        label, item = labels[key], attempts.get(key)
        status, prediction, failure = _decision(item, plan.inputs[key] != meta.input_hash)
        use = label.status == "adjudicated" or (include_provisional and label.status == "provisional")
        gold = label.verdict if use else None
        if gold is None:
            outcome = "unresolved"
        elif prediction is None:
            outcome = "unavailable"
        elif prediction == gold:
            outcome = "agreement"
        else:
            outcome = "false_accept" if prediction == "PASS" else "false_reject"
        row = dict(case_id=key, input_hash=meta.input_hash, pair_id=meta.pair_id,
                   event_group_id=meta.event_group_id, category=meta.category,
                   status=status, predicted=prediction, gold=gold, outcome=outcome,
                   predicted_claims=None, annotation_status=label.status, failure_kind=failure,
                   annotation_reason=label.reason if use else None)
        for name in ("input_tokens", "output_tokens", "latency_ms", "finish_reason"):
            row[name] = getattr(item, name, None)
        rows.append(row)
    warning = WARNING + (" 包含未裁决试标，仅供诊断。" if include_provisional else "")
    return dict(**plan.model_dump(exclude={"kind", "inputs"}), warning=warning,
                include_provisional=include_provisional, annotations=dict(Counter(a.status for a in labels.values())),
                dataset_hash=fingerprint({k: v.model_dump() for k, v in manifest.items()}),
                annotation_hash=fingerprint({k: v.model_dump() for k, v in labels.items()}),
                log_hash=fingerprint([plan.model_dump(), *[a.model_dump() for a in attempts.values()]]),
                summary=summarize(rows), diagnostics=diagnostics(rows), cases=rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_cmd = commands.add_parser("run", help="本地生成审核日志，仅加载开发集 inputs.jsonl")
    replay_cmd = commands.add_parser("replay", help="离线回放审核日志，不加载模型")
    for cmd in (run_cmd, replay_cmd):
        cmd.add_argument("--data", required=True, type=Path)
        cmd.add_argument("--log", required=True, type=Path)
    replay_cmd.add_argument("--out", required=True, type=Path)
    replay_cmd.add_argument("--include-provisional", action="store_true", help="包含未裁决试标，仅供诊断")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            result = run(args.data, args.log)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["responses"] == result["planned"] and result["parsed"] else 1
        report = replay(args.data, args.log, include_provisional=args.include_provisional)
        with _new_file(args.out) as output:
            json.dump(report, output, indent=2, ensure_ascii=False, allow_nan=False)
        print(json.dumps(dict(warning=report["warning"], include_provisional=args.include_provisional,
                              status_counts=report["summary"]["status_counts"]), ensure_ascii=False))
        return 0 if report["summary"]["status_counts"]["ok"] else 1
    except (OSError, ValueError) as exc:
        parser.error(f"{type(exc).__name__}，请检查数据和日志格式，输出须为仓库外新文件。")


if __name__ == "__main__":
    raise SystemExit(main())
