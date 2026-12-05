"""Run one natural-language query against a disposable, synthetic database."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from .evaluation import check_sqlite, extract_sql, run_query
from .experiment import generate
from .fixtures import DDL, Example, populate
from .model import load_model, load_tokenizer, locate


def main():
    from peft import PeftModel, prepare_model_for_kbit_training

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--model", type=Path)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--schema", choices=sorted(DDL), default="service")
    parser.add_argument("--seed", type=int, default=121)
    args = parser.parse_args()

    check_sqlite()
    root = locate(args.model)
    tokenizer = load_tokenizer(root)
    model = load_model(root)
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=False)
    if args.adapter:
        model = PeftModel.from_pretrained(model, args.adapter)
    model.eval()
    case = Example("interactive", args.schema, "manual", args.question, "")
    raw = generate(model, tokenizer, case)
    try:
        sql = extract_sql(raw)
        with TemporaryDirectory(prefix="text2sql-demo-") as temp:
            path = Path(temp) / "demo.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                populate(db, args.schema, args.seed)
            columns, rows = run_query(path, sql)
    except (sqlite3.Error, ValueError) as err:
        print(json.dumps({"status": "error", "raw": raw, "error": str(err)}, ensure_ascii=False))
        return 1
    print(json.dumps({"status": "executed", "schema": args.schema, "fixture_seed": args.seed,
                      "sql": sql, "columns": columns, "rows": rows}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
