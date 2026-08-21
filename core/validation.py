from __future__ import annotations

from copy import deepcopy
from typing import Any


def _valid_ids(values: Any, review_ids: set[str]) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for value in values:
        value = str(value)
        if value in review_ids and value not in out:
            out.append(value)
    return out


def validate_traceability(result: dict[str, Any], reviews: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Deterministically validate and lightly revise unsupported trace links.

    We never invent a replacement review ID. Invalid references are removed and the revision is logged.
    Requirements with no evidence are retained only when they are explicitly marked as assumptions.
    """
    cleaned = deepcopy(result)
    logs: list[dict[str, str]] = []
    review_ids = {str(r.get("review_id", "")) for r in reviews if r.get("review_id")}

    valid_findings = []
    for finding in cleaned.get("findings", []) or []:
        original = [str(x) for x in finding.get("source_review_ids", []) or []]
        valid = _valid_ids(original, review_ids)
        if valid != original:
            logs.append({"level": "revision", "message": f"{finding.get('finding_id','finding')}: removed invalid review references."})
        finding["source_review_ids"] = valid
        finding["support_count"] = len(valid)
        finding["conflicting_review_ids"] = _valid_ids(finding.get("conflicting_review_ids", []), review_ids)
        if valid:
            valid_findings.append(finding)
        else:
            logs.append({"level": "revision", "message": f"{finding.get('finding_id','finding')}: removed because it had no supporting review."})
    cleaned["findings"] = valid_findings

    valid_requirements = []
    for req in cleaned.get("requirements", []) or []:
        original = [str(x) for x in req.get("source_review_ids", []) or []]
        valid = _valid_ids(original, review_ids)
        req["source_review_ids"] = valid
        is_assumption = bool(req.get("assumption", False))
        if valid or is_assumption:
            if valid != original:
                logs.append({"level": "revision", "message": f"{req.get('requirement_id','requirement')}: removed invalid source review references."})
            valid_requirements.append(req)
        else:
            logs.append({"level": "revision", "message": f"{req.get('requirement_id','requirement')}: removed because it had no source evidence and was not marked as an assumption."})
    cleaned["requirements"] = valid_requirements
    requirement_ids = {str(r.get("requirement_id")) for r in valid_requirements}

    valid_tests = []
    for tc in cleaned.get("test_cases", []) or []:
        rid = str(tc.get("requirement_id", ""))
        if rid not in requirement_ids:
            logs.append({"level": "revision", "message": f"{tc.get('test_id','test')}: removed because requirement {rid!r} does not exist."})
            continue
        tc["source_review_ids"] = _valid_ids(tc.get("source_review_ids", []), review_ids)
        if not tc["source_review_ids"]:
            req = next(r for r in valid_requirements if str(r.get("requirement_id")) == rid)
            tc["source_review_ids"] = list(req.get("source_review_ids", []))
            logs.append({"level": "revision", "message": f"{tc.get('test_id','test')}: inherited requirement evidence to preserve traceability."})
        valid_tests.append(tc)
    cleaned["test_cases"] = valid_tests

    for topic in cleaned.get("topics", []) or []:
        topic["source_review_ids"] = _valid_ids(topic.get("source_review_ids", []), review_ids)
        topic["support_count"] = len(topic["source_review_ids"])
        topic["conflicting_review_ids"] = _valid_ids(topic.get("conflicting_review_ids", []), review_ids)

    if not logs:
        logs.append({"level": "ok", "message": "All traceability references passed deterministic validation."})
    return cleaned, logs


def trace_rows(result: dict[str, Any]) -> list[dict[str, str]]:
    findings = result.get("findings", []) or []
    requirements = result.get("requirements", []) or []
    test_cases = result.get("test_cases", []) or []

    rows: list[dict[str, str]] = []
    for req in requirements:
        req_ids = set(map(str, req.get("source_review_ids", []) or []))
        matched_findings = []
        for finding in findings:
            if req_ids.intersection(map(str, finding.get("source_review_ids", []) or [])):
                matched_findings.append(str(finding.get("finding_id", "")))
        matched_tests = [str(tc.get("test_id", "")) for tc in test_cases if str(tc.get("requirement_id", "")) == str(req.get("requirement_id", ""))]
        rows.append({
            "source_review_ids": ", ".join(sorted(req_ids)),
            "finding_ids": ", ".join(matched_findings),
            "requirement_id": str(req.get("requirement_id", "")),
            "test_case_ids": ", ".join(matched_tests),
        })
    return rows
