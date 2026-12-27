"""Run with python -m zhiyu_finance.meta from a checkout, or supply --data."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from pydantic import ValidationError

from .contracts import Candidate, fingerprint, indexed, load_dataset
from .replay import WARNING, replay, simulate

DEFAULT_DATA = Path("tests/meta_eval/fixtures/dev")


def _export(path, data):
    if path is None:
        print(data)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(data + "\n")


def _template(data, output):
    inputs = indexed(data / "inputs.jsonl", Candidate)
    rows = []
    for key, candidate in inputs.items():
        row = dict(case_id=key, input_hash=fingerprint(candidate.model_dump()),
                   status="provisional", annotator="", version="", verdict=None,
                   answerable=None, refused=None, refusal_correct=None, complete=None,
                   citation_quality=None, reason="", claims=[])
        rows.append(json.dumps(row, ensure_ascii=False))
    _export(output, "\n".join(rows))


def main(argv=None):
    parser = argparse.ArgumentParser(description="知域元评测 · 离线回放，第一阶段仅支持模拟 Judge")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("validate", "校验数据与来源"), ("template", "导出无答案的待填标注表"),
                            ("simulate", "写模拟响应日志"), ("replay", "回放已有模拟日志")):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--data", type=Path, default=DEFAULT_DATA)
        if name in {"simulate", "replay"}:
            cmd.add_argument("--log", type=Path, required=True)
        if name == "simulate":
            cmd.add_argument("--seed", type=int, default=42)
            cmd.add_argument("--repeats", type=int, default=3)
        if name in {"template", "replay"}:
            cmd.add_argument("--out", type=Path, required=name == "template")
        if name == "replay":
            cmd.add_argument("--include-provisional", action="store_true",
                             help="将试标用于统计演练，仍排除争议项")
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            inputs, manifest, labels = load_dataset(args.data)
            print(json.dumps(dict(cases=len(inputs), pairs=len({m.pair_id for m in manifest.values()}),
                                  categories=dict(Counter(m.category for m in manifest.values())),
                                  annotations=dict(Counter(a.status for a in labels.values())))))
        elif args.command == "template":
            _template(args.data, args.out)
        elif args.command == "simulate":
            plan = simulate(args.data / "inputs.jsonl", args.log, args.seed, args.repeats)
            print(WARNING, f"{len(plan.inputs)} 条 × {plan.repeats} 轮")
        else:
            report = replay(args.data, args.log, include_provisional=args.include_provisional)
            _export(args.out, json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
            if args.out:
                print(WARNING, "首轮可评分", report["summary"]["valid"], "条")
            if not report["summary"]["status_counts"]["ok"]:
                print("无可解析的当前版本响应，请检查数据与日志。", file=sys.stderr)
                return 1
        return 0
    except ValidationError:
        print("模拟协议或参数无效，请检查版本、模拟标记及重复次数（1–100）。", file=sys.stderr)
    except (ValueError, OSError) as exc:
        print(f"元评测失败：{exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
