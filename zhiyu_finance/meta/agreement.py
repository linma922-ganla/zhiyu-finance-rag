"""P0 paired comparisons on strictly aligned five-level ratings.

Each row is one case, never an individual retry. Positive signed error means
the right rater gave a higher score. With two humans, neither is a gold label.
"""
from collections import Counter
from math import sqrt
from statistics import correlation


def _ratio(num, den):
    return num / den if den else None


def _status(rating):
    if rating is None:
        return "missing"
    if not isinstance(rating, dict):
        return "invalid"
    verdict = rating.get("verdict")
    score = rating.get("overall_score")
    if verdict == "UNSURE":
        return "unsure" if score is None else "invalid"
    if verdict not in ("PASS", "FAIL"):
        return "invalid"
    if score is None:
        return "missing"
    if type(score) is not int or not 1 <= score <= 5:
        return "invalid"
    return "valid" if (score >= 4) == (verdict == "PASS") else "invalid"


def _chance(matrix, ordinal):
    """Cohen's kappa and two-rater Krippendorff's alpha on complete pairs.

    Each matrix entry counts a pair once. Kappa compares independent rater
    marginals. Alpha samples without replacement from pooled marginals.
    For ordinal alpha use squared pooled midrank differences, not score gaps.
    """
    levels = range(len(matrix))
    left = [sum(row) for row in matrix]
    right = [sum(col) for col in zip(*matrix)]
    pooled = [a + b for a, b in zip(left, right)]
    n = sum(left)
    # Twice the pooled midrank minus one. Scaling cancels in the ratio.
    mid = [2 * sum(pooled[:i]) + pooled[i] for i in levels]
    k_obs = k_exp = a_obs = a_exp = 0
    for i in levels:
        for j in levels:
            kd = (i - j) ** 2 if ordinal else int(i != j)
            ad = (mid[i] - mid[j]) ** 2 if ordinal else int(i != j)
            k_obs += matrix[i][j] * kd
            k_exp += left[i] * right[j] * kd
            a_obs += matrix[i][j] * ad
            a_exp += pooled[i] * pooled[j] * ad
    kappa = 1 - n * k_obs / k_exp if k_exp else None
    alpha = 1 - 2 * (2 * n - 1) * a_obs / a_exp if a_exp else None
    return kappa, alpha


def compare(left: list[dict | None], right: list[dict | None]) -> dict:
    """Compare two aligned V2 rating lists. Left is the reference.

    Callers join on case ID and verify input fingerprints before comparing.
    All quality metrics share one denominator population of complete pairs.
    An invalid entry takes precedence over UNSURE, then missing. V1 verdicts
    without scores are missing here and can be scored via metrics.summarize.
    Matrix rows are left scores 1..5, columns right scores 1..5.
    """
    if len(left) != len(right):
        raise ValueError("两组标注须逐题对齐，缺失项请保留 None")
    scores = [[0] * 5 for _ in range(5)]
    binary = [[0, 0], [0, 0]]
    excluded = Counter()
    x, y = [], []
    for a, b in zip(left, right):
        statuses = (_status(a), _status(b))
        if statuses != ("valid", "valid"):
            excluded[next(s for s in ("invalid", "unsure", "missing") if s in statuses)] += 1
            continue
        u, v = a["overall_score"], b["overall_score"]
        scores[u - 1][v - 1] += 1
        binary[int(u >= 4)][int(v >= 4)] += 1
        x.append(u)
        y.append(v)

    total, n = len(left), len(x)
    (tn, fp), (fn, tp) = binary
    far = _ratio(fp, fp + tn)
    frr = _ratio(fn, fn + tp)
    accuracy = _ratio(tp + tn, n)
    # Match metrics.summarize: macro-F1 requires both reference classes.
    macro_f1 = None
    if far is not None and frr is not None:
        macro_f1 = tp / (2 * tp + fp + fn) + tn / (2 * tn + fp + fn)
    kappa, alpha = _chance(binary, ordinal=False)
    weighted_kappa, alpha_ordinal = _chance(scores, ordinal=True)
    differences = [v - u for u, v in zip(x, y)]
    ranked = (correlation(x, y, method="ranked")
              if len(set(x)) > 1 and len(set(y)) > 1 else None)
    return dict(
        total=total, valid=n, coverage=_ratio(n, total),
        invalid=excluded["invalid"], unsure=excluded["unsure"], missing=excluded["missing"],
        agreement=accuracy, accuracy=accuracy, macro_f1=macro_f1,
        kappa=kappa, alpha=alpha, weighted_kappa=weighted_kappa, alpha_ordinal=alpha_ordinal,
        far=far, frr=frr, balanced_bias=far - frr if macro_f1 is not None else None,
        pass_delta=_ratio(fp - fn, n), confusion=dict(tp=tp, tn=tn, fp=fp, fn=fn),
        score_matrix=scores, score_agreement=_ratio(differences.count(0), n),
        bias=_ratio(sum(differences), n), mae=_ratio(sum(map(abs, differences)), n),
        rmse=sqrt(sum(d * d for d in differences) / n) if n else None,
        over_rate=_ratio(sum(d > 0 for d in differences), n),
        under_rate=_ratio(sum(d < 0 for d in differences), n), spearman=ranked,
    )
