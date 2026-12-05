"""Fixture generation and execution accuracy for a closed, synthetic SQL exercise."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
import time

from .fixtures import DDL, GLOSSARY, examples, populate


SEEDS = (121, 587)
SYSTEM = (
    "你是 SQLite 企业数据查询助手。根据提供的表结构、字段口径和问题，输出一条完整的只读 SQL。"
    "直接输出 SQL，不要解释、不要 Markdown。严格遵循题目所需的列顺序、过滤条件和结果顺序。"
)
FUNCTIONS = frozenset("""
abs avg cast ceil coalesce count cume_dist date datetime dense_rank floor group_concat ifnull instr
julianday lag lead length lower ltrim max min nth_value nullif percent_rank rank replace round
row_number rtrim strftime substr sum time total trim unixepoch upper first_value last_value
""".split())


def check_sqlite():
    if sqlite3.sqlite_version_info < (3, 38, 0):
        raise RuntimeError(
            f"SQLite >= 3.38 required for the fixture queries, found {sqlite3.sqlite_version}. "
            "Run with the project .venv Python."
        )


def messages(case):
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"表结构\n{DDL[case.schema]}\n字段口径\n{GLOSSARY[case.schema]}\n问题\n{case.question}"},
    ]


def extract_sql(raw):
    text = raw.strip()
    match = re.fullmatch(r"```(?:sql)?\s*\n(.*?)\n?```", text, flags=re.IGNORECASE | re.DOTALL)
    text = match[1].strip() if match else text
    if len(text) > 8192 or not re.match(r"^(?:SELECT|WITH)\b", text, re.IGNORECASE):
        raise ValueError("expected one SELECT or WITH query")
    return text


def allowed(tables, action, one, two, database, trigger):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and one in tables and database in ("main", None):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and two in FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def run_query(db_path, sql):
    deadline = time.monotonic() + 0.25
    uri = db_path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        tables = {name for (name,) in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )}
        db.set_authorizer(lambda *args: allowed(tables, *args))
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        cursor = db.execute(sql)
        rows = cursor.fetchmany(201)
        if len(rows) > 200:
            raise ValueError("result exceeds 200 rows")
        return len(cursor.description), rows


def canonical(row):
    return tuple(round(value, 6) if isinstance(value, float) else value for value in row)


def equivalent(prediction, gold, ordered):
    if prediction[0] != gold[0]:
        return False
    pred_rows = [canonical(row) for row in prediction[1]]
    gold_rows = [canonical(row) for row in gold[1]]
    return pred_rows == gold_rows if ordered else Counter(pred_rows) == Counter(gold_rows)


class Bench:
    def __init__(self, cases, directory):
        check_sqlite()
        self.cases = cases
        self.fixtures = defaultdict(list)
        for schema in sorted({case.schema for case in cases}):
            for seed in SEEDS:
                path = directory / f"{schema}-{seed}.sqlite3"
                with closing(sqlite3.connect(path)) as db:
                    populate(db, schema, seed)
                self.fixtures[schema].append(path)
        self.gold = {case.id: [run_query(path, case.sql) for path in self.fixtures[case.schema]] for case in cases}

    def grade(self, case, raw):
        try:
            sql = extract_sql(raw)
        except ValueError as err:
            return {"status": "format_error", "error": str(err), "fixture_matches": []}
        matches, errors = [], []
        for path, expected in zip(self.fixtures[case.schema], self.gold[case.id], strict=True):
            try:
                actual = run_query(path, sql)
                matches.append(equivalent(actual, expected, case.ordered))
                errors.append(None)
            except (ValueError, sqlite3.Error) as err:
                matches.append(False)
                errors.append(str(err))
        status = "correct" if all(matches) else "execution_error" if any(errors) else "wrong_result"
        return {"status": status, "errors": errors, "fixture_matches": matches}


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["category"]].append(row)
    count = Counter(row["status"] for row in rows)
    result = {
        "cases": len(rows), "correct": count["correct"], "execution_accuracy": count["correct"] / len(rows),
        "executable": count["correct"] + count["wrong_result"], "status_counts": dict(count),
        "by_category": {key: {"cases": len(group), "correct": sum(row["status"] == "correct" for row in group)}
                        for key, group in sorted(groups.items())},
    }
    if "seconds" in rows[0]:
        result["median_generation_seconds"] = round(median(row["seconds"] for row in rows), 3)
    return result


def dataset_sha256():
    from dataclasses import asdict
    payload = {
        "ddl": DDL, "glossary": GLOSSARY, "seeds": SEEDS,
        "examples": {key: [asdict(case) for case in cases] for key, cases in examples().items()},
        "fixtures_source": Path(__file__).with_name("fixtures.py").read_text(encoding="utf-8"),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-data", action="store_true", required=True)
    config = examples()
    assert len({case.id for cases in config.values() for case in cases}) == sum(map(len, config.values()))
    train, dev, test = [{case.schema for case in config[name]} for name in ("train", "dev", "test")]
    assert train.isdisjoint(dev | test) and dev.isdisjoint(test)
    with TemporaryDirectory(prefix="text2sql-fixtures-") as temp:
        bench = Bench([case for cases in config.values() for case in cases], Path(temp))
        for case in bench.cases:
            assert bench.grade(case, case.sql)["status"] == "correct", case.id
        print(json.dumps({"split_sizes": {key: len(value) for key, value in config.items()},
                          "fixture_seeds": SEEDS, "dataset_sha256": dataset_sha256()}, indent=2))


if __name__ == "__main__":
    main()
