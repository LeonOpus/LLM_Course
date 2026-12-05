#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
: "${BANK_BGE_PATH:?请设置 BANK_BGE_PATH 指向 BGE-M3 模型目录}"
: "${BANK_QWEN_PATH:?请设置 BANK_QWEN_PATH 指向 Qwen2.5-1.5B-Instruct 模型目录}"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
exec "${BANK_MODEL_PYTHON:-python}" -m uvicorn app.model_server:app --host 127.0.0.1 --port 18203
