"""UI projection for scored practice and blind panels. No model or gold access for raters."""
from collections import Counter

from .meta.agreement import compare
from .meta.ballots import Invalid, Store
from .meta.contracts import fingerprint
from .meta.rubric import ERRORS, SCORES, VERSION, validate_answer


class Practice(Store):
    def __init__(self, path, tasks):
        super().__init__(path, tasks)
        self.batch = fingerprint(["practice", VERSION, self.batch])
        self.tasks = {t.case_id: t for t in tasks}

    def _validate(self, answers, submit):
        if (not isinstance(answers, dict) or not answers.keys() <= self.tasks.keys()
                or (submit and answers.keys() != self.tasks.keys())):
            raise Invalid()
        return {k: validate_answer(item, self.tasks[k], draft=not submit) for k, item in answers.items()}


def issues(tasks, answers):
    """Same final validation as the model importer, without echoing submitted values."""
    errors = {}
    for task in tasks:
        if task.case_id not in answers:
            continue
        try:
            validate_answer(answers[task.case_id], task)
        except ValueError as exc:
            errors[task.case_id] = str(exc) if type(exc) is ValueError else "请检查分项评分、断言原文和引文"
    return errors


def _optional_fields(item):
    # Only compare optional fields that both people actually assessed.
    fields = {k: v for k, v in (item.get("dimensions") or {}).items() if v is not None}
    for claim in item.get("claims") or []:
        fields[(claim["id"], claim["text"])] = claim["label"]
    return fields


def view(state, tasks):
    state = dict(state, issues=issues(tasks, state["answers"]))
    if state.get("role") != "reviewer":
        return state
    reviews = state["reviews"]
    state["returned"] = sum(r is not None for r in reviews)
    if not state["ready"]:
        # Do not anchor the reviewer on the first return while the second is pending.
        state.pop("reviews")
        return state
    keys = state["case_order"]
    a, b = reviews
    stats = compare([a[k] for k in keys], [b[k] for k in keys])
    flags, partial = [], []
    for key in keys:
        left, right = a[key], b[key]
        first, second = _optional_fields(left), _optional_fields(right)
        if first.keys() != second.keys():
            partial.append(key)
        if ("UNSURE" in (left["verdict"], right["verdict"])
                or set(left["error_types"]) != set(right["error_types"])
                or any(first[k] != second[k] for k in first.keys() & second.keys())
                or any(left[f] != right[f] for f in ("answerability", "overall_score"))):
            flags.append(key)
    final = state["answers"]
    valid = [v for k, v in final.items() if k not in state["issues"]]
    state["quality"] = dict(
        agreement=stats, conflicts=flags, unmatched_optional=partial, reviewed=len(valid),
        unresolved=sum(r["verdict"] == "UNSURE" for r in valid),
        errors=dict(Counter(e for r in valid for e in r["error_types"])),
        scores=[sum(r["overall_score"] == i for r in valid) for i in range(1, 6)],
        distinct=len({fingerprint(t.visible()) for t in tasks}),
        verified_quotes=sum(bool(c["quotes"]) for r in valid for c in r.get("claims") or []),
        claims=sum(len(r.get("claims") or []) for r in valid),
    )
    return state


def schema():
    return dict(version=VERSION, scores=SCORES, errors=ERRORS)
