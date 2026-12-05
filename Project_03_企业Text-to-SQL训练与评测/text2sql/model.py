"""Load the language half of Qwen3.5-9B on a single CUDA GPU."""

import os
from pathlib import Path

DEFAULT_WEIGHTS = Path("/home/leon/Model/ModelScope/Qwen/Qwen3.5-9B")
MAX_INPUT = 768
MAX_NEW = 192
END = "<|im_end|>"


def locate(value):
    root = Path(value or os.getenv("TEXT2SQL_MODEL", str(DEFAULT_WEIGHTS))).expanduser().resolve()
    if not (root / "model.safetensors.index.json").exists():
        raise FileNotFoundError(f"Requires the original Qwen3.5-9B Safetensors checkpoint: {root}")
    return root


def load_tokenizer(root):
    from transformers import AutoTokenizer
    return AutoTokenizer.from_pretrained(root, local_files_only=True)


def load_model(root, precision="nf4"):
    import torch
    from transformers import AutoConfig, BitsAndBytesConfig, Qwen3_5ForCausalLM
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise RuntimeError("A BF16-capable CUDA GPU is required for this profile")
    config = AutoConfig.from_pretrained(root, local_files_only=True)
    if config.model_type != "qwen3_5" or config.text_config.hidden_size != 4096:
        raise ValueError("Expected the official Qwen3.5-9B checkpoint")
    if precision not in ("nf4", "bf16"):
        raise ValueError(f"Unsupported inference precision: {precision}")
    quant = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=torch.bfloat16,
    ) if precision == "nf4" else None
    return Qwen3_5ForCausalLM.from_pretrained(
        root, config=config.text_config, local_files_only=True, use_safetensors=True,
        device_map={"": 0}, dtype=torch.bfloat16, quantization_config=quant,
        attn_implementation="sdpa",
    )


def prompt_ids(tokenizer, case):
    from .evaluation import messages
    prompt = tokenizer.apply_chat_template(messages(case), tokenize=False,
                                           add_generation_prompt=True, enable_thinking=False)
    ids = tokenizer(prompt, add_special_tokens=False).input_ids
    if len(ids) > MAX_INPUT:
        raise ValueError(f"{case.id}: prompt has {len(ids)} tokens, budget is {MAX_INPUT}")
    return ids
