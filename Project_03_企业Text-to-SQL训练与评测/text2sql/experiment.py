"""Train and evaluate Qwen3.5-9B QLoRA on the synthetic Text-to-SQL task."""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import statistics
from tempfile import TemporaryDirectory
import time

from .evaluation import Bench, check_sqlite, dataset_sha256, summarize
from .fixtures import examples
from .model import END, MAX_INPUT, MAX_NEW, load_model, load_tokenizer, locate, prompt_ids


TARGETS = ["q_proj", "v_proj", "in_proj_qkv", "gate_proj", "up_proj", "down_proj"]


def save_json(path, content):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def train(model, tokenizer, cases, args, output):
    import torch
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training

    source = [prompt_ids(tokenizer, case) for case in cases]
    completion = [tokenizer(case.sql + END, add_special_tokens=False).input_ids for case in cases]
    if any(len(ids) > MAX_NEW for ids in completion):
        raise ValueError("a gold completion exceeds the generation budget")
    if any(ids[-1] != tokenizer.convert_tokens_to_ids(END) for ids in completion):
        raise ValueError("missing SQL end-of-turn token")

    model = prepare_model_for_kbit_training(model, gradient_checkpointing_kwargs={"use_reentrant": False})
    model = get_peft_model(model, LoraConfig(
        task_type="CAUSAL_LM", r=8, lora_alpha=16, lora_dropout=0.05, target_modules=TARGETS,
    ))
    trainable, _ = model.get_nb_trainable_parameters()
    model.print_trainable_parameters()
    parameters = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(parameters, lr=args.lr, weight_decay=0.01)
    rng = random.Random(args.seed)
    indices = list(range(len(cases)))
    cursor = len(indices)
    steps, elapsed = [], 0.0
    model.train()
    torch.cuda.reset_peak_memory_stats()
    for step in range(1, args.steps + 1):
        started = time.perf_counter()
        warmup = max(1, min(4, args.steps // 6))
        rate = args.lr * min(1.0, step / warmup) * (1 - 0.6 * max(0, step - warmup) / max(1, args.steps - warmup))
        optimizer.param_groups[0]["lr"] = rate
        optimizer.zero_grad(set_to_none=True)
        total_loss = 0
        for _ in range(args.accumulation):
            if cursor == len(indices):
                rng.shuffle(indices)
                cursor = 0
            index = indices[cursor]
            cursor += 1
            prefix, target = source[index], completion[index]
            input_ids = torch.tensor([prefix + target], device="cuda")
            predict = torch.arange(len(prefix) - 1, len(prefix) + len(target) - 1, device="cuda")
            with torch.autocast("cuda", dtype=torch.bfloat16):
                logits = model(
                    input_ids=input_ids, attention_mask=torch.ones_like(input_ids),
                    use_cache=False, logits_to_keep=predict,
                ).logits
                loss = torch.nn.functional.cross_entropy(logits[0].float(), input_ids[0, len(prefix):])
            if not torch.isfinite(loss):
                raise RuntimeError(f"nonfinite loss at step {step} for {cases[index].id}")
            (loss / args.accumulation).backward()
            total_loss += loss.item()
        norm = torch.nn.utils.clip_grad_norm_(parameters, 1.0, error_if_nonfinite=True).item()
        optimizer.step()
        torch.cuda.synchronize()
        duration = time.perf_counter() - started
        elapsed += duration
        item = {"step": step, "loss": round(total_loss / args.accumulation, 6),
                "grad_norm": round(norm, 6), "lr": rate, "seconds": round(duration, 3)}
        steps.append(item)
        print(json.dumps(item), flush=True)

    model.gradient_checkpointing_disable()
    peak_allocated = torch.cuda.max_memory_allocated()
    peak_reserved = torch.cuda.max_memory_reserved()
    adapter = output / "adapter"
    model.save_pretrained(adapter, safe_serialization=True)
    metadata = {
        "dataset_sha256": dataset_sha256(), "train_cases": len(cases), "seed": args.seed,
        "steps": len(steps), "train_visits": len(steps) * args.accumulation,
        "micro_batch": 1, "accumulation": args.accumulation, "initial_lr": args.lr,
        "lora_rank": 8, "lora_alpha": 16, "trainable_parameters": trainable, "targets": TARGETS,
        "peak_train_allocated_mib": round(peak_allocated / 2**20, 1),
        "peak_train_reserved_mib": round(peak_reserved / 2**20, 1),
        "optimizer_seconds": round(elapsed, 2),
        "max_prompt_tokens_seen": max(map(len, source)), "max_target_tokens_seen": max(map(len, completion)),
        "median_step_seconds": round(statistics.median(row["seconds"] for row in steps), 3),
        "step_log": steps,
    }
    save_json(output / "training.json", metadata)
    return model, adapter


def generate(model, tokenizer, case):
    import torch

    ids = prompt_ids(tokenizer, case)
    inputs = torch.tensor([ids], device="cuda")
    with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
        completion = model.generate(
            input_ids=inputs, attention_mask=torch.ones_like(inputs), use_cache=True,
            do_sample=False, max_new_tokens=MAX_NEW, pad_token_id=tokenizer.pad_token_id,
            eos_token_id=tokenizer.convert_tokens_to_ids(END),
        )
    return tokenizer.decode(completion[0, len(ids):], skip_special_tokens=True)


def compare(model, tokenizer, corpus, splits, output):
    model.eval()
    report = {}
    with TemporaryDirectory(prefix="text2sql-eval-") as temp:
        bench = Bench([case for name in splits for case in corpus[name]], Path(temp))
        for split in splits:
            rows = {}
            for mode in ("without_adapter", "with_adapter"):
                mode_rows = []
                for case in corpus[split]:
                    start = time.perf_counter()
                    if mode == "without_adapter":
                        with model.disable_adapter():
                            prediction = generate(model, tokenizer, case)
                    else:
                        prediction = generate(model, tokenizer, case)
                    seconds = round(time.perf_counter() - start, 3)
                    grade = bench.grade(case, prediction)
                    mode_rows.append({**asdict(case), "prediction": prediction, **grade, "seconds": seconds})
                    print(split, mode, case.id, grade["status"], f"{seconds:.2f}s", flush=True)
                rows[mode] = {"summary": summarize(mode_rows), "rows": mode_rows}
            base_by_id = {row["id"]: row["status"] for row in rows["without_adapter"]["rows"]}
            rows["changed"] = {
                "fixed": [row["id"] for row in rows["with_adapter"]["rows"]
                          if row["status"] == "correct" and base_by_id[row["id"]] != "correct"],
                "regressed": [row["id"] for row in rows["with_adapter"]["rows"]
                              if row["status"] != "correct" and base_by_id[row["id"]] == "correct"],
            }
            report[split] = rows
            save_json(output / "comparison.json", report)
    return report


def main():
    import bitsandbytes
    import peft
    import torch
    import transformers

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--out", required=True, type=Path, help="must be a new directory")
    parser.add_argument("--steps", type=int, default=36)
    parser.add_argument("--accumulation", type=int, default=4)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--seed", type=int, default=71)
    parser.add_argument("--eval", nargs="+", choices=("dev", "test"), default=["dev", "test"])
    parser.add_argument("--adapter", type=Path, help="evaluate an existing adapter instead of training")
    args = parser.parse_args()
    if args.steps < 1 or args.accumulation < 1 or not 0 < args.lr <= 0.01:
        parser.error("expected positive steps and accumulation, and 0 < lr <= 0.01")

    check_sqlite()
    root = locate(args.model)
    if args.adapter and not (args.adapter / "adapter_config.json").is_file():
        parser.error("adapter directory must contain adapter_config.json")
    args.out.mkdir(parents=True, exist_ok=False)
    torch.manual_seed(args.seed)
    torch.cuda.manual_seed_all(args.seed)
    torch.backends.cuda.matmul.allow_tf32 = True
    save_json(args.out / "environment.json", {
        "at": datetime.now(timezone.utc).isoformat(), "official_model": "Qwen/Qwen3.5-9B",
        "weights": str(root), "gpu": torch.cuda.get_device_name(),
        "gpu_total_mib": torch.cuda.get_device_properties(0).total_memory // 2**20,
        "torch": torch.__version__, "torch_cuda": torch.version.cuda,
        "transformers": transformers.__version__, "peft": peft.__version__,
        "bitsandbytes": bitsandbytes.__version__, "quantization": "NF4, double quantization, BF16 compute",
        "max_input_tokens": MAX_INPUT, "max_new_tokens": MAX_NEW, "dataset_sha256": dataset_sha256(),
        "decoding": "greedy, thinking disabled", "adapter_source": str(args.adapter) if args.adapter else None,
    })
    corpus = examples()
    tokenizer = load_tokenizer(root)
    model = load_model(root)
    if args.adapter:
        model = peft.prepare_model_for_kbit_training(model, use_gradient_checkpointing=False)
        model = peft.PeftModel.from_pretrained(model, args.adapter)
    else:
        model, _ = train(model, tokenizer, corpus["train"], args, args.out)
    report = compare(model, tokenizer, corpus, args.eval, args.out)
    print(json.dumps({split: {key: value["summary"] for key, value in modes.items() if "summary" in value}
                      for split, modes in report.items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
