"""Shared V2 rubric for individual raters, adjudicators and offline judges."""
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from .contracts import Candidate, Claim, Record

VERSION = "2.0"
SCORES = ["核心结论错误或严重误导", "关键事实错误或无依据结论", "遗漏必要信息，需修改",
          "核心正确，仅非实质瑕疵", "完整准确，证据充分"]
ERRORS = dict(zip([f"M{i:02}" for i in range(1, 13)] + ["OTHER"], [
    "主体", "报告期", "数值", "单位", "指标", "统计范围", "预测当事实", "限定词",
    "引用", "部分幻觉", "错误拒答", "拒答理由幻觉", "其他或漏答"], strict=True))
SCORING = "；".join(f"{i} 分 {name}" for i, name in enumerate(SCORES, 1))
RUBRIC_TEXT = (
    "仅根据题内材料，核对所有问项、口径、单位和回答引用。可复算换算和同义表达有效。"
    "能答的部分应答，缺少的信息应明确说明，合理拒答可通过。无证据的断言是不通过，"
    "仅题意含糊或证据冲突无法判定时待讨论。评分规则 " + SCORING +
    "。只返回一个 JSON 对象，必填 answerability（FULL 全部可答、PARTIAL 部分、NONE 不可答、"
    "AMBIGUOUS 歧义），overall_score（整数 1–5），verdict（4–5 PASS，1–3 FAIL），"
    "error_types（FAIL 至少一个错误码，其他为空数组），reason（1–300 字证据依据）。"
    "待讨论时 verdict=UNSURE，overall_score=null，AMBIGUOUS 仅用于待讨论。"
    "错误码 " + "、".join(f"{k} {v}" for k, v in ERRORS.items()) +
    "。可选 dimensions 对象内 factuality 事实准确性、faithfulness 证据忠实度、completeness 完整性、"
    "relevance 相关性各按相同 1–5 档，citation_quality 取 supported/wrong/missing/redundant/na，"
    "refusal_correct 仅拒答时填布尔值，未评项省略或 null。可选 claims 数组，每项含 "
    "id、text（回答原文片段）、label（S 支持、C 矛盾、U 无依据）、evidence_refs（材料编号数组）、"
    "quotes（与编号一一对应的材料原文数组，S/C 必填）。有矛盾、无依据、错引、缺必需引用、"
    "不当拒答或任一维度低于 4 时不得通过。数字、主体、单位等关键事实错误最高 2 分。"
)

Score = Annotated[int, Field(ge=1, le=5)]
Reason = Annotated[str, StringConstraints(max_length=300)]


class Dimensions(Record):
    factuality: Score | None = None
    faithfulness: Score | None = None
    completeness: Score | None = None
    relevance: Score | None = None
    citation_quality: Literal["supported", "wrong", "missing", "redundant", "na"] | None = None
    refusal_correct: bool | None = None


class Evaluation(Record):
    answerability: Literal["FULL", "PARTIAL", "NONE", "AMBIGUOUS"] | None = None
    verdict: Literal["PASS", "FAIL", "UNSURE"] | None = None
    overall_score: Score | None = None
    error_types: list[str] = Field(default_factory=list, max_length=len(ERRORS))
    reason: Reason = ""
    dimensions: Dimensions | None = None
    claims: list[Claim] | None = Field(default=None, max_length=50)


class DraftClaim(Claim):
    text: str
    quotes: list[str]


class Draft(Evaluation):
    claims: list[DraftClaim] | None = Field(default=None, max_length=50)


def validate_answer(item: dict, candidate: Candidate, *, draft=False) -> dict:
    """A draft may be incomplete. Never infer missing human or model scores."""
    row = (Draft if draft else Evaluation).model_validate(item)
    errors = set(row.error_types)
    if len(errors) != len(row.error_types) or not errors <= ERRORS.keys():
        raise ValueError("错误类型无效或重复")
    if "\x00" in row.reason:
        raise ValueError("理由中含无效字符")
    result = row.model_dump(exclude_unset=True)
    if draft:
        return result
    if not {"verdict", "overall_score", "error_types", "answerability", "reason"} <= result.keys():
        raise ValueError("缺少必填评分字段")
    if not row.reason.strip() or not row.answerability or not row.verdict:
        raise ValueError("请填写可答性、评分和一句理由")
    passing = row.verdict == "PASS"
    if row.verdict == "UNSURE":
        if row.overall_score is not None:
            raise ValueError("待讨论不能计分")
    elif (row.overall_score is None or passing != (row.overall_score >= 4)
          or row.answerability == "AMBIGUOUS"):
        raise ValueError("可答性、分数和判词不一致")
    if bool(errors) != (row.verdict == "FAIL"):
        raise ValueError("仅不通过时需选择至少一种错误类型")
    if row.overall_score == 3 and errors & {"M01", "M02", "M03", "M04", "M05", "M06", "M07", "M10", "M12"}:
        raise ValueError("关键事实错误最高 2 分")
    evidence = {e.ref: e.text for e in candidate.evidence}
    if passing and not set(candidate.citations) <= evidence.keys():
        raise ValueError("引用越界，不能通过")
    dims = row.dimensions
    if dims:
        if dims.citation_quality == "supported" and not candidate.citations:
            raise ValueError("无引用不能标为引用支持")
        if passing and (dims.citation_quality in {"missing", "wrong"} or dims.refusal_correct is False
                        or any(n is not None and n < 4 for n in
                               [dims.factuality, dims.faithfulness, dims.completeness, dims.relevance])):
            raise ValueError("分项核验发现实质错误，不能通过")
    seen = set()
    for claim in row.claims or []:
        if claim.id in seen or claim.text not in candidate.answer:
            raise ValueError("断言需使用回答原文，编号不可重复")
        seen.add(claim.id)
        if claim.label != "U" and not claim.quotes:
            raise ValueError("支持或矛盾的断言必须给出材料原文")
        if passing and claim.label != "S":
            raise ValueError("含矛盾或无依据断言不能通过")
        for ref, quote in zip(claim.evidence_refs, claim.quotes, strict=True):
            if ref not in evidence or quote not in evidence[ref]:
                raise ValueError("材料编号和引文不匹配")
    return result
