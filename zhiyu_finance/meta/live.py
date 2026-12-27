"""Observe real local calls on temporary demo news. Replay needs no models."""
import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .contracts import fingerprint, parse_json
from .local_judge import _model_hash, _new_file
from .trace import capture_answer, judge_status, recording

QUESTIONS = (
    "美油收盘价", "2026-11-01 美油收盘价是多少？",
    "美国11月CPI同比数据是什么？", "WTI 原油的快讯里提到了什么行情？",
    "中国石油公告对回购说了什么？", "美国11月CPI同比实际值和预期之间有什么差异？",
    "霍尔木兹海峡通行情况如何？", "沪铜主力合约表现如何？",
    "明天沪指会涨吗？", "美国11月CPI同比数据为什么上涨？",
)


def outcome(trace):
    events = {e["event"]: e for e in trace["events"]}
    if trace["incomplete"]:
        return "incomplete"
    if "blocked" in events:
        reason = events["blocked"]["reason"]
        return {"refusal_marker": "model_refusal", "empty_generation": "generation_invalid",
                "generation_context_limit": "generation_context_limit",
                "review_context_limit": "review_context_limit"}.get(reason, "rule_refusal")
    if "exception" in events:
        stage = ("review" if "review_request" in events else
                 "generation" if "generation_request" in events else "pipeline")
        return stage + "_error"
    if "review_response" in events:
        decision = judge_status(events["review_response"]["text"])
        return {"PASS": "review_pass", "FAIL": "review_reject", "invalid": "review_invalid"}[decision]
    return "rule_refusal" if events["delivery"]["route"] == "refusal" else "rule_answer"


def capture(log, verify, resume=None):
    from ..config import EMBED_DIR
    from ..finance_rag import FinanceRag
    from ..generator import GEN_DIR
    from ..snapshot import temporary_demo

    plan = dict(version="demo-v1", simulated=False, origin="synthetic_demo",
                model=GEN_DIR.name, model_hash=_model_hash(GEN_DIR), verify=verify,
                embed_hash=_model_hash(EMBED_DIR), questions=list(QUESTIONS))
    prefix = []
    if resume:
        previous = replay(resume, rows=prefix)
        previous_plan = parse_json(resume.read_text(encoding="utf-8").splitlines()[0])
        previous_plan.pop("parent_hash", None)
        if (previous_plan != plan
                or not plan["model_hash"] or not plan["embed_hash"]
                or any(c["route"] is None or c["outcome"] == "incomplete"
                       for c in previous["cases"])):
            raise ValueError("resume requires matching models and a complete prefix")
        plan["parent_hash"] = previous["log_hash"]
    with _new_file(log) as sink, temporary_demo() as db, TemporaryDirectory() as tmp:
        rag = FinanceRag(db, Path(tmp) / "index.sqlite3", demo=True,
                         retrieval_mode="legacy", rerank_mode="none")
        rag.refresh()
        sink.write(json.dumps(plan, ensure_ascii=False) + "\n")
        for row in prefix:
            write_row(sink, **row)
        for i, question in enumerate(QUESTIONS[len(prefix):], len(prefix) + 1):
            traces = []
            try:
                answer = capture_answer(rag, question, traces.append, case_id=f"demo-{i}")
            except Exception:
                if traces:
                    write_row(sink, traces[0], None)
                raise
            if len(traces) != 1:
                raise ValueError("missing trace")
            match = answer == rag.answer(question) if verify else None
            write_row(sink, traces[0], match)
    return replay(log)


def write_row(sink, trace, match):
    row = dict(trace=trace, match=match)
    sink.write(json.dumps(dict(**row, digest=fingerprint(row)), ensure_ascii=False) + "\n")


def replay(log, *, rows=None):
    cases = []
    with log.open(encoding="utf-8") as stream:
        plan = parse_json(stream.readline())
        if (plan["version"] != "demo-v1" or plan["simulated"] is not False
                or plan["origin"] != "synthetic_demo" or type(plan["verify"]) is not bool
                or plan["questions"] != list(QUESTIONS)):
            raise ValueError("unexpected run plan")
        for i, line in enumerate(stream, 1):
            row = parse_json(line)
            if row.pop("digest") != fingerprint(row):
                raise ValueError("trace digest mismatch")
            trace = row["trace"]
            if rows is not None:
                rows.append(row)
            events = trace["events"]
            if (i > len(QUESTIONS) or trace["case_id"] != f"demo-{i}"
                    or events[0]["question"] != QUESTIONS[i-1]
                    or [e["seq"] for e in events] != list(range(len(events)))
                    or events[-1]["event"] not in ("delivery", "exception")):
                raise ValueError("unexpected trace")
            cases.append(dict(case_id=trace["case_id"], outcome=outcome(trace),
                              route=events[-1].get("route"), match=row["match"],
                              drafts=sum(e["event"] == "draft" for e in events),
                              reviews=sum(e["event"] == "review_request" for e in events)))
    return dict(simulated=False, origin=plan["origin"], model=plan["model"],
                model_hash=plan["model_hash"], log_hash=fingerprint(log.read_text(encoding="utf-8")),
                planned=len(QUESTIONS), recorded=len(cases), verified=plan["verify"],
                matches=sum(c["match"] is True for c in cases),
                drafts=sum(c["drafts"] for c in cases), reviews=sum(c["reviews"] for c in cases),
                outcomes=dict(Counter(c["outcome"] for c in cases)), cases=cases)


def rejudge(log, out):
    """Repeat only captured V1 review calls. Do not retrieve or regenerate drafts."""
    from ..generator import GEN_DIR, SYSTEM_PROMPT, generate_local

    rows = []
    source = replay(log, rows=rows)
    if not source["model_hash"] or source["model_hash"] != _model_hash(GEN_DIR):
        raise ValueError("model fingerprint mismatch")
    attempts = []
    for row in rows:
        trace = row["trace"]
        events = {e["event"]: e for e in trace["events"]}
        if "review_request" not in events:
            continue
        review = events["review_request"]
        messages = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": review["prompt"]}]
        if (events["model_input"]["messages"] != messages or review["max_new_tokens"] != 12
                or events["model_input"]["backend"] != "local"):
            raise ValueError("incompatible review input")
        with recording() as repeat:
            try:
                decision = judge_status(generate_local(review["prompt"], max_new_tokens=12))
            except Exception:
                decision = "error"
        original = events.get("review_response", {}).get("decision")
        attempts.append(dict(case_id=trace["case_id"], original=original,
                             repeated=decision, trace=repeat))
    result = dict(simulated=False, source_hash=source["log_hash"], model_hash=source["model_hash"],
                  reviews=len(attempts), matches=sum(a["original"] in ("PASS", "FAIL") and
                  a["original"] == a["repeated"] for a in attempts))
    with _new_file(out) as sink:
        json.dump(dict(**result, cases=attempts), sink, ensure_ascii=False, indent=2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("capture")
    run.add_argument("--verify", action="store_true")
    run.add_argument("--resume", type=Path)
    saved = commands.add_parser("replay")
    repeat = commands.add_parser("rejudge")
    for cmd in (saved, repeat):
        cmd.add_argument("--out", type=Path, required=True)
    for cmd in (run, saved, repeat):
        cmd.add_argument("--log", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "capture":
        report = capture(args.log, args.verify, args.resume)
    elif args.command == "rejudge":
        result = rejudge(args.log, args.out)
        print(json.dumps(result))
        return int(not result["reviews"] or result["matches"] != result["reviews"])
    else:
        report = replay(args.log)
        with _new_file(args.out) as output:
            json.dump(report, output, indent=2, ensure_ascii=False)
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}))
    return int(report["recorded"] != report["planned"] or "incomplete" in report["outcomes"]
               or (report["verified"] and report["matches"] != report["planned"]))


if __name__ == "__main__":
    raise SystemExit(main())
