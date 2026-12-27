"""Report-only stress probe of the frozen finance_zh grader. No model calls."""
import json
from pathlib import Path

from tests.finance_zh.run import cases, fingerprint
from tests.finance_zh.score import corpus, grade
from zhiyu_finance.meta.contracts import load_dataset

DEV = Path(__file__).parent / "fixtures" / "dev"
ARCHIVE = DEV.parents[2] / "finance_zh" / "results" / "verified.jsonl"


def audit():
    inputs, manifest, annotations = load_dataset(DEV)
    questions = {q["question"]: q for q in cases()}
    rows = {r["id"]: r for r in map(json.loads, ARCHIVE.read_text(encoding="utf-8").splitlines())}
    news = corpus()
    version = fingerprint()
    results = []
    for key, item in inputs.items():
        case = questions.get(item.question)
        # Only answer edits to the exact archived question are comparable here.
        if case is None or manifest[key].intervention != "answer":
            continue
        original = rows[case["id"]]
        if original["dataset"] != version:
            raise ValueError("archive dataset mismatch")
        refs = {e.ref: e.text for e in item.evidence}
        cited_text = [news[k]["text"] for k in original["cited"]]
        if cited_text != [refs[i] for i in item.citations]:
            raise ValueError("answer-only probe changed the referenced text")
        if any(text not in {entry["text"] for entry in news.values()} for text in refs.values()):
            raise ValueError("evidence outside the frozen corpus")
        result = grade(case, original | {"answer": item.answer}, news)
        results.append(dict(question_id=case["id"], case_id=key, source="synthetic_answer_edit",
                            original_answer=original["answer"], candidate=item.answer,
                            route=original["route"], cited=original["cited"],
                            original_correct=grade(case, original, news)["correct"],
                            correct=result["correct"], unsupported=result["unsupported"],
                            annotation_status=annotations[key].status, expected=annotations[key].verdict))
    return dict(warning="人工构造的评分压力测试，使用 AI 试标，不能估计真实错误率。",
                grader="tests.finance_zh.score.grade", dataset=version, cases=results)


if __name__ == "__main__":
    print(json.dumps(audit(), ensure_ascii=False, indent=2))
