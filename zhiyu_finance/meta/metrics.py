"""Offline metrics for one aligned evaluation run. PASS means accepting the candidate.

Rows represent planned cases, not retries. A claim task with no extracted claims
returns {}, whereas None means the judge did not perform that task.
"""

from collections import Counter, defaultdict
from math import ceil, fsum, sqrt
from statistics import mean


STATUSES = ("ok", "invalid", "timeout", "error", "missing", "stale", "skipped")
CLAIM_LABELS = ("S", "C", "U")


def _ratio(n, d):
    return n / d if d else None


def _wilson(hits, rows):
    """95% interval only for independent cases; never treat pair members as iid."""
    n = len(rows)
    if not n or len({r["event_group_id"] for r in rows}) != n:
        return None
    z = 1.96
    p = hits / n
    center = hits + z * z / 2
    half = z * sqrt(n * p * (1 - p) + z * z / 4)
    return [max(0, (center - half) / (n + z * z)), min(1, (center + half) / (n + z * z))]


def _pairs(eligible):
    grouped = defaultdict(list)
    for row in eligible:
        if row.get("pair_id") is not None:
            grouped[row["pair_id"]].append(row)
    if any(len(group) > 2 for group in grouped.values()):
        raise ValueError("同一反事实对不能包含超过两条样例")
    pairs = [group for group in grouped.values() if len(group) == 2]

    def stats(groups):
        valid = [(a, b) for a, b in groups if a["status"] == b["status"] == "ok"]
        correct = sum(a["predicted"] == a["gold"] and b["predicted"] == b["gold"] for a, b in valid)
        flips = sum(a["predicted"] != b["predicted"] for a, b in valid)
        return dict(
            eligible=len(groups), valid=len(valid), correct=correct, incomplete=len(groups) - len(valid),
            coverage=_ratio(len(valid), len(groups)), accuracy=_ratio(correct, len(valid)),
            end_to_end_accuracy=_ratio(correct, len(groups)), flip_rate=_ratio(flips, len(valid)),
            unchanged_rate=_ratio(len(valid) - flips, len(valid)),
            wilson95=_wilson(correct, [a for a, _ in valid]),
        )

    return dict(
        **stats(pairs),
        singletons=len(grouped) - len(pairs),
        flip=stats([(a, b) for a, b in pairs if a["gold"] != b["gold"]]),
        stable=stats([(a, b) for a, b in pairs if a["gold"] == b["gold"]]),
    )


def _claims(valid):
    # Denominators use explicit claim tasks only; a verdict-only judge has no claim metrics.
    tasks = [(r["gold_claims"], r["predicted_claims"]) for r in valid if r["predicted_claims"] is not None]
    matrix = {g: dict.fromkeys(CLAIM_LABELS, 0) for g in CLAIM_LABELS}
    missed_bad = empty = empty_right = all_missed = 0
    differences = []
    for gold, pred in tasks:
        for key in gold.keys() & pred.keys():
            matrix[gold[key]][pred[key]] += 1
        missed_bad += sum(gold[key] != "S" for key in gold.keys() - pred.keys())
        if not gold:
            empty += 1
            empty_right += not pred
        elif not pred:
            all_missed += 1
        else:
            differences.append(abs(_share(gold) - _share(pred)))

    g = sum(len(gold) for gold, _ in tasks)
    p = sum(len(pred) for _, pred in tasks)
    support, contradiction, unknown = (sum(matrix[label].values()) for label in CLAIM_LABELS)
    matched = support + contradiction + unknown
    agree = sum(matrix[label][label] for label in CLAIM_LABELS)
    false_support = matrix["C"]["S"] + matrix["U"]["S"]
    false_rejection = matrix["S"]["C"] + matrix["S"]["U"]
    return dict(
        tasks=len(tasks), matrix=matrix, gold=g, predicted=p, matched=matched, agreed=agree,
        agreement=_ratio(agree, matched), correct_coverage=_ratio(agree, g),
        recall=_ratio(matched, g), precision=_ratio(matched, p), missed=g - matched, extra=p - matched,
        missed_non_support=missed_bad, false_support=false_support, false_rejection=false_rejection,
        false_support_rate=_ratio(false_support, contradiction + unknown),
        false_support_c_rate=_ratio(matrix["C"]["S"], contradiction),
        false_support_u_rate=_ratio(matrix["U"]["S"], unknown),
        false_rejection_rate=_ratio(false_rejection, support),
        empty_gold=empty, empty_correct=empty_right, empty_recall=_ratio(empty_right, empty),
        all_missed=all_missed, gold_faithfulness=_faithfulness([gold for gold, _ in tasks]),
        predicted_faithfulness=_faithfulness([pred for _, pred in tasks]),
        comparable=len(differences), faithfulness_mae=mean(differences) if differences else None,
    )


def _share(claims):
    return sum(v == "S" for v in claims.values()) / len(claims)


def _faithfulness(items):
    scores = [_share(item) for item in items if item]
    supported = sum(label == "S" for item in items for label in item.values())
    return dict(nonempty=len(scores), supported=supported, macro=mean(scores) if scores else None,
                micro=_ratio(supported, sum(map(len, items))))


def _latency(rows):
    values = sorted(r["latency_ms"] for r in rows if r.get("latency_ms") is not None)
    n = len(values)
    return dict(n=n, p50=values[ceil(n * 0.5) - 1] if n else None,
                p95=values[ceil(n * 0.95) - 1] if n else None)


def _resources(calls):
    result = dict(
        calls=len(calls),
        latency_ms=_latency([r for r in calls if r["status"] == "ok"]),
        failed_latency_ms=_latency([r for r in calls if r["status"] != "ok"]),
    )
    for field in ("input_tokens", "output_tokens", "cost_usd", "peak_vram_mib"):
        known = [r[field] for r in calls if r.get(field) is not None]
        result[field + "_observations"] = len(known)
        if field == "peak_vram_mib":
            result[field] = max(known, default=None)
        else:
            # A partial bill is not a total. Zero cost, if recorded, is a real observation.
            aggregate = fsum if field == "cost_usd" else sum
            result[field] = aggregate(known) if known and len(known) == len(calls) else None
    return result


def summarize(rows: list[dict]) -> dict:
    """Score one run after ID matching and protocol validation, without any I/O.

    Pending labels and stale inputs cannot be evaluated. Missing logs and skipped
    attempts remain uncovered; missing logs do not prove a call was attempted.
    Execution counters include cases with pending labels, unlike correctness.
    """
    if len({r["case_id"] for r in rows}) != len(rows):
        raise ValueError("同一轮中 case_id 不能重复")
    counts = dict.fromkeys(STATUSES, 0)
    for row in rows:
        status = row["status"]
        if status not in counts:
            raise ValueError(f"未知执行状态 {status}")
        if row["gold"] not in ("PASS", "FAIL", None) or (
            status == "ok" and row["predicted"] not in ("PASS", "FAIL")
        ):
            raise ValueError("整体判定必须是 PASS 或 FAIL")
        counts[status] += 1

    calls = [r for r in rows if r["status"] in {"ok", "invalid", "timeout", "error"}]
    received = counts["ok"] + counts["invalid"]
    eligible = [r for r in rows if r["gold"] is not None and r["status"] != "stale"]
    valid = [r for r in eligible if r["status"] == "ok"]
    positive = [r for r in valid if r["gold"] == "PASS"]
    negative = [r for r in valid if r["gold"] == "FAIL"]
    unknown = Counter(r["gold"] for r in eligible if r["status"] != "ok")
    tp = sum(r["predicted"] == "PASS" for r in positive)
    fp = sum(r["predicted"] == "PASS" for r in negative)
    fn, tn = len(positive) - tp, len(negative) - fp
    f1_pass = _ratio(2 * tp, 2 * tp + fp + fn)
    f1_fail = _ratio(2 * tn, 2 * tn + fp + fn)
    both = bool(positive and negative)
    n, e = len(valid), len(eligible)
    return dict(
        total=len(rows), eligible=e, valid=n, coverage=_ratio(n, e), status_counts=counts,
        pending=sum(r["gold"] is None and r["status"] != "stale" for r in rows),
        received=received, invalid_output_rate=_ratio(counts["invalid"], received),
        call_failure_rate=_ratio(len(calls) - received, len(calls)),
        timeout_rate=_ratio(counts["timeout"], len(calls)),
        confusion=dict(tp=tp, tn=tn, fp=fp, fn=fn, unknown_pass=unknown["PASS"], unknown_fail=unknown["FAIL"]),
        pass_coverage=_ratio(len(positive), len(positive) + unknown["PASS"]),
        fail_coverage=_ratio(len(negative), len(negative) + unknown["FAIL"]),
        accuracy=_ratio(tp + tn, n), precision=_ratio(tp, tp + fp), recall=_ratio(tp, tp + fn),
        far=_ratio(fp, fp + tn), frr=_ratio(fn, tp + fn), accepted_error_rate=_ratio(fp, tp + fp),
        f1_pass=f1_pass, f1_fail=f1_fail, macro_f1=(f1_pass + f1_fail) / 2 if both else None,
        balanced_accuracy=(tp / len(positive) + tn / len(negative)) / 2 if both else None,
        always_pass_accuracy=_ratio(len(positive), n), always_fail_accuracy=_ratio(len(negative), n),
        accuracy_bounds=[(tp + tn) / e, (tp + tn + e - n) / e] if e else None,
        wilson95=dict(accuracy=_wilson(tp + tn, valid), far=_wilson(fp, negative), frr=_wilson(fn, positive)),
        pairs=_pairs(eligible), claims=_claims(valid), resources=_resources(calls),
    )
