"""Compare single-request latency, memory and SQL accuracy after changing serving precision."""

import argparse
from dataclasses import asdict
import gc
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from .evaluation import Bench, check_sqlite, dataset_sha256, summarize
from .experiment import generate, save_json
from .fixtures import examples
from .model import load_model, load_tokenizer, locate


def evaluate_precision(precision, root, adapter, tokenizer, bench, warmup):
    import torch
    from peft import PeftModel

    model = PeftModel.from_pretrained(load_model(root, precision), adapter).eval()
    generate(model, tokenizer, warmup)
    torch.cuda.reset_peak_memory_stats()
    rows = []
    for case in bench.cases:
        start = time.perf_counter()
        sql = generate(model, tokenizer, case)
        duration = round(time.perf_counter() - start, 3)
        grade = bench.grade(case, sql)
        rows.append({**asdict(case), "prediction": sql, "seconds": duration, **grade})
        print(precision, case.id, grade["status"], f"{duration:.3f}s", flush=True)
    timings = sorted(row["seconds"] for row in rows)
    return {
        "summary": {
            **summarize(rows),
            "p95_generation_seconds": timings[math.ceil(0.95 * len(timings)) - 1],
            "peak_allocated_mib": round(torch.cuda.max_memory_allocated() / 2**20, 1),
            "peak_reserved_mib": round(torch.cuda.max_memory_reserved() / 2**20, 1),
        },
        "rows": rows,
    }


def main():
    import torch

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--adapter", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path, help="must be a new directory")
    parser.add_argument("--precisions", nargs="+", choices=("nf4", "bf16"), default=["nf4", "bf16"])
    args = parser.parse_args()
    if not (args.adapter / "adapter_config.json").is_file():
        parser.error("adapter directory must contain adapter_config.json")
    check_sqlite()
    root = locate(args.model)
    args.out.mkdir(parents=True, exist_ok=False)
    torch.backends.cuda.matmul.allow_tf32 = True
    tokenizer = load_tokenizer(root)
    corpus = examples()
    results = {"dataset_sha256": dataset_sha256(), "adapter": str(args.adapter), "mode": "single request, warmed up"}
    with TemporaryDirectory(prefix="text2sql-precision-") as temp:
        bench = Bench(corpus["test"], Path(temp))
        for precision in args.precisions:
            try:
                results[precision] = evaluate_precision(precision, root, args.adapter, tokenizer, bench, corpus["dev"][0])
            except torch.OutOfMemoryError:
                results[precision] = {"error": "CUDA out of memory"}
            finally:
                gc.collect()
                torch.cuda.empty_cache()
            save_json(args.out / "precision.json", results)


if __name__ == "__main__":
    main()
