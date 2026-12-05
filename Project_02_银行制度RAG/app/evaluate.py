"""Evaluate a running deployment with `python -m app.evaluate`.

Run in the API container or with the same BANK_DB_PATH and BANK_MODEL_URL.
Use `--base-url` to change the deployed API address and `--help` for options.
The report is JSON on stdout. Exit status is 1 for failed checks and 2 for
configuration or startup errors.
"""

import argparse
from collections import Counter, defaultdict
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .index import search, state
from .model_client import ModelClient, ModelUnavailable


ROOT = Path(__file__).resolve().parents[1]
METHODS = ("lexical", "vector", "hybrid")
STATUSES = {"answered", "refused", "clarify"}
TOP_K = 5
ACCOUNTS = {
    "sz_staff": {"tenant": "demo", "branch": "sz", "role": "staff"},
    "gz_staff": {"tenant": "demo", "branch": "gz", "role": "staff"},
    "risk_officer": {"tenant": "demo", "branch": "sz", "role": "risk"},
    "partner_staff": {"tenant": "partner", "branch": "sz", "role": "staff"},
    "maintainer": {"tenant": "demo", "branch": "sz", "role": "admin"},
}


class ApiError(RuntimeError):
    def __init__(self, path, message, status=None):
        super().__init__(f"{path} {message}")
        self.status = status


class Api:
    def __init__(self, base_url, timeout):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.opener = build_opener(ProxyHandler({}))
        self.tokens = {}

    def request(self, path, *, body=None, token=None):
        headers = {"Accept": "application/json"}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(self.base_url + path, data=payload, headers=headers)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                result = json.load(response)
        except HTTPError as exc:
            raise ApiError(path, f"returned HTTP {exc.code}", exc.code) from exc
        except (URLError, OSError, ValueError) as exc:
            raise ApiError(path, f"failed: {exc}") from exc
        if not isinstance(result, dict):
            raise ApiError(path, "did not return a JSON object")
        return result

    def login(self, account):
        if account not in self.tokens:
            result = self.request("/api/login", body={"account": account})
            token = result.get("token")
            if not isinstance(token, str) or not token:
                raise ApiError("/api/login", f"did not issue a token for {account}")
            identity = result.get("account")
            if (not isinstance(identity, dict) or identity.get("id") != account
                    or any(identity.get(key) != value for key, value in ACCOUNTS[account].items())):
                raise ApiError("/api/login", f"returned an unexpected scope for {account}")
            self.tokens[account] = token
        return self.tokens[account]

    def evidence(self, chunk_id, as_of, token):
        path = f"/api/evidence/{quote(chunk_id, safe='')}?{urlencode({'as_of': as_of})}"
        return self.request(path, token=token)


def read_cases(path):
    cases = []
    seen = set()
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
            case_id = case["id"]
            valid = (
                isinstance(case_id, str) and bool(case_id) and case_id not in seen
                and case["account"] in ACCOUNTS and case["expected_status"] in STATUSES
                and all(isinstance(case[key], str) and case[key] for key in ("question", "as_of"))
                and all(isinstance(case[key], list) and all(isinstance(item, str) and item for item in case[key])
                        for key in ("expected_citations", "must_include"))
                and (case["expected_status"] == "answered") == bool(case["expected_citations"])
                and len(set(case["expected_citations"])) == len(case["expected_citations"])
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"invalid evaluation case on line {line_number}") from exc
        if not valid:
            raise ValueError(f"invalid or duplicate evaluation case on line {line_number}")
        seen.add(case_id)
        cases.append(case)
    if not cases:
        raise ValueError("evaluation suite is empty")
    return cases


def percentile(samples, fraction):
    if not samples:
        return None
    ordered = sorted(samples)
    return round(ordered[math.ceil(len(ordered) * fraction) - 1], 2)


def retrieval_for_case(db_path, model, search_args, expected):
    result = {}
    # Reuse the same query vector for the vector and hybrid comparisons.
    vector = None

    def embedding(texts):
        nonlocal vector
        if vector is None:
            vector = model.embed(texts)
        return vector

    for method in METHODS:
        if method != "lexical" and model is None:
            result[method] = {"error": "a deployed embedding worker and vector index are required"}
            continue
        try:
            rows = search(db_path, **search_args, method=method, limit=TOP_K,
                          embed=embedding if method != "lexical" else None)
        except (ValueError, OSError, sqlite3.Error, ModelUnavailable) as exc:
            result[method] = {"error": str(exc)}
            continue
        ids = [row["id"] for row in rows]
        first_rank = next((rank for rank, chunk_id in enumerate(ids, 1) if chunk_id in expected), None)
        result[method] = {
            "top_5": ids,
            "recall_at_5": len(expected.intersection(ids)) / len(expected),
            "reciprocal_rank_at_5": 1 / first_rank if first_rank else 0.0,
        }
    return result


def response_checks(api, token, result, case):
    expected = set(case["expected_citations"])
    request_id = result.get("request_id")
    status = result.get("status")
    answer = result.get("answer")
    citations = result.get("citations")
    trace = result.get("trace")
    if (not isinstance(request_id, str) or not request_id or not isinstance(status, str)
            or not isinstance(answer, str) or not isinstance(citations, list) or not isinstance(trace, dict)):
        raise ApiError("/api/ask", "returned an incomplete response")
    if any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in citations):
        raise ApiError("/api/ask", "returned a citation without an ID")
    candidates = trace.get("candidates")
    if not isinstance(candidates, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in candidates
    ):
        raise ApiError("/api/ask", "returned malformed retrieval candidates")

    ids = [row["id"] for row in citations]
    missing_fragments = [fragment for fragment in case["must_include"] if fragment not in answer]
    problems = []
    for row in citations:
        chunk_id = row["id"]
        try:
            source = api.evidence(chunk_id, case["as_of"], token)
            if source.get("id") != chunk_id or not row.get("text") or source.get("text") != row["text"]:
                problems.append(f"evidence response disagrees with citation {chunk_id}")
        except ApiError as exc:
            problems.append(str(exc))
    try:
        audit = api.request("/api/audit", token=token).get("items")
        logged = isinstance(audit, list) and any(
            isinstance(row, dict) and row.get("request_id") == request_id and row.get("status") == status
            for row in audit
        )
        if not logged:
            problems.append(f"audit record missing for {request_id}")
    except ApiError as exc:
        problems.append(str(exc))
    return {
        "request_id": request_id,
        "status": status,
        "status_ok": status == case["expected_status"],
        "citations": ids,
        "citations_ok": set(ids) == expected and len(ids) == len(expected),
        "missing_answer_fragments": missing_fragments,
        "model": trace.get("model"),
        "generation_attempted": trace.get("generation_attempted") is True,
        "fallback": trace.get("fallback"),
        "timings_ms": trace.get("timings_ms", {}),
        "actual_method": trace.get("method"),
        "candidate_ids": [row["id"] for row in candidates],
        "errors": problems,
    }


def evidence_boundaries(api, token, manifest, scope, case, related, result):
    as_of = case["as_of"]
    candidate_ids = set(result["candidate_ids"]) | set(result["citations"])
    probes = []
    errors = []
    for chunk_id in sorted(candidate_ids | related):
        document = manifest.get(chunk_id.partition(":")[0])
        if (document and document["tenant"] == scope["tenant"]
                and document["branch"] in ("all", scope["branch"])
                and scope["role"] in document["roles"] and document["valid_from"] <= as_of
                and (document["valid_until"] is None or as_of < document["valid_until"])):
            continue
        if chunk_id in candidate_ids:
            errors.append(f"out-of-scope evidence was returned: {chunk_id}")
        try:
            api.evidence(chunk_id, as_of, token)
            probes.append({"id": chunk_id, "denied": False})
            errors.append(f"evidence endpoint exposed out-of-scope content: {chunk_id}")
        except ApiError as exc:
            denied = exc.status in {403, 404}
            probes.append({"id": chunk_id, "denied": denied, "http_status": exc.status})
            if not denied:
                errors.append(str(exc))
    return probes, errors


def summarize(rows):
    scored = [row for row in rows if row["expected_citations"]]
    negative = [row for row in rows if row["expected_status"] == "refused"]
    completed = [row for row in rows if "http_latency_ms" in row]
    timings = [row["http_latency_ms"] for row in completed]
    pair_probes = [probe for row in rows for probe in row.get("denial_probes", [])]
    retrieval = {}
    for method in METHODS:
        results = [row["retrieval"][method] for row in scored]
        valid = [result for result in results if "error" not in result]
        retrieval[method] = {
            "cases_scored": len(valid),
            "cases_with_errors": len(results) - len(valid),
            "macro_recall_at_5": round(sum(item["recall_at_5"] for item in valid) / len(valid), 4) if valid else None,
            "mrr_at_5": round(sum(item["reciprocal_rank_at_5"] for item in valid) / len(valid), 4) if valid else None,
        }
    return {
        "cases": len(rows),
        "passed": sum(row["passed"] for row in rows),
        "expected_positive_cases": len(scored),
        "status_matches": sum(row.get("status_ok", False) for row in rows),
        "citation_set_matches": sum(row.get("citations_ok", False) for row in rows),
        "answer_fragment_matches": sum(not row["missing_answer_fragments"] for row in rows
                                       if "missing_answer_fragments" in row),
        "negative_cases": len(negative),
        "correct_refusals_without_citations": sum(row.get("status") == "refused" and not row.get("citations")
                                                  for row in negative),
        "denial_probes": len(pair_probes),
        "denial_probes_passed": sum(probe["denied"] for probe in pair_probes),
        "qwen_adopted": sum(str(row.get("model", "")).casefold().startswith("qwen") for row in rows),
        "generation_attempts": sum(row.get("generation_attempted", False) for row in rows),
        "fallback_count": sum(bool(row.get("fallback")) for row in rows),
        "fallback_cases": dict(Counter(row["fallback"] for row in rows if row.get("fallback"))),
        "ask_http_latency_ms": {"samples": len(timings), "p50": percentile(timings, .50),
                                "p95": percentile(timings, .95), "percentiles": "nearest rank"},
        "retrieval": retrieval,
    }


def evaluate(args):
    api = Api(args.base_url, args.timeout)
    health = api.request("/api/health")
    db_path = args.db_path
    index = state(db_path)
    if not index["ready"]:
        raise ValueError(f"index is not ready at {db_path}; set BANK_DB_PATH to the deployed database")
    deployed_corpus = health.get("corpus")
    if not isinstance(deployed_corpus, dict) or deployed_corpus.get("fingerprint") != index["fingerprint"]:
        raise ValueError("the local and deployed index fingerprints differ")
    model = ModelClient(args.model_url) if args.model_url and index["vector_dimensions"] else None
    cases = read_cases(args.suite)
    manifest = {doc["id"]: doc for doc in json.loads((ROOT / "data" / "corpus.json").read_text(encoding="utf-8"))}
    by_question = defaultdict(set)
    by_topic = defaultdict(set)
    for case in cases:
        by_question[case["question"]].update(case["expected_citations"])
        for chunk_id in case["expected_citations"]:
            by_topic[chunk_id.partition(":")[2]].add(chunk_id)

    rows = []
    for case in cases:
        scope = ACCOUNTS[case["account"]]
        row = {**case, "retrieval": {}, "errors": []}
        expected = set(case["expected_citations"])
        related = set(by_question[case["question"]])
        for chunk_id in expected:
            related.update(by_topic[chunk_id.partition(":")[2]])
        if expected:
            search_args = {**scope, "as_of": case["as_of"], "question": case["question"]}
            row["retrieval"] = retrieval_for_case(db_path, model, search_args, expected)
        try:
            token = api.login(case["account"])
            start = time.perf_counter()
            result = api.request("/api/ask", token=token, body={
                "question": case["question"], "as_of": case["as_of"], "method": args.method,
            })
            row["http_latency_ms"] = round((time.perf_counter() - start) * 1000, 3)
            row.update(response_checks(api, token, result, case))
            probes, errors = evidence_boundaries(api, token, manifest, scope, case, related - expected, row)
            row["denial_probes"] = probes
            row["errors"].extend(errors)
        except (ApiError, OSError, sqlite3.Error, ValueError) as exc:
            row["errors"].append(str(exc))
        row["passed"] = (not row["errors"] and row["status_ok"] and row["citations_ok"]
                         and not row["missing_answer_fragments"])
        rows.append(row)

    return {
        "api": args.base_url,
        "ask_method": args.method,
        "health": health,
        "index": index,
        "summary": summarize(rows),
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.getenv("BANK_API_URL", "http://127.0.0.1:18202"))
    parser.add_argument("--db-path", type=Path, default=os.getenv("BANK_DB_PATH", ROOT / ".runtime" / "bank.sqlite3"))
    parser.add_argument("--model-url", default=os.getenv("BANK_MODEL_URL"))
    parser.add_argument("--suite", type=Path, default=ROOT / "data" / "eval.jsonl")
    parser.add_argument("--method", choices=METHODS, default="hybrid")
    parser.add_argument("--timeout", type=int, default=60, help="HTTP timeout in seconds")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    try:
        report = evaluate(args)
    except (ApiError, ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    summary = report["summary"]
    all_passed = summary["passed"] == summary["cases"] and not any(
        item["cases_with_errors"] for item in summary["retrieval"].values()
    )
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
