"""Loopback-only GPU worker. Models are loaded from explicit local directories."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock

import torch
from fastapi import FastAPI
from pydantic import BaseModel, Field
from transformers import AutoModel, AutoModelForCausalLM, AutoTokenizer


class EmbeddingRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=32)


class GenerationRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=12000)


def model_path(name: str) -> Path:
    path = Path(os.environ[name]).resolve(strict=True)
    if not (path / "config.json").is_file():
        raise RuntimeError(f"{name} must point to a local model directory")
    return path


@asynccontextmanager
async def lifespan(app: FastAPI):
    embed_path = model_path("BANK_BGE_PATH")
    generator_path = model_path("BANK_QWEN_PATH")
    device = os.getenv("BANK_MODEL_DEVICE", "cuda")
    dtype = torch.float16 if device.startswith("cuda") else torch.float32
    app.state.device = device
    app.state.embedding_name = embed_path.name
    app.state.generator_name = generator_path.name
    app.state.embed_tokenizer = AutoTokenizer.from_pretrained(embed_path, local_files_only=True)
    app.state.embed_model = AutoModel.from_pretrained(
        embed_path, local_files_only=True, torch_dtype=dtype
    ).to(device).eval()
    app.state.generator_tokenizer = AutoTokenizer.from_pretrained(generator_path, local_files_only=True)
    app.state.generator_model = AutoModelForCausalLM.from_pretrained(
        generator_path, local_files_only=True, torch_dtype=dtype
    ).to(device).eval()
    app.state.lock = Lock()
    yield


app = FastAPI(title="Bank RAG local model worker", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.get("/health")
def health():
    return {"embedding": app.state.embedding_name, "generator": app.state.generator_name}


@app.post("/embed")
def embed(body: EmbeddingRequest):
    with app.state.lock, torch.inference_mode():
        inputs = app.state.embed_tokenizer(
            body.texts, padding=True, truncation=True, max_length=384, return_tensors="pt"
        ).to(app.state.device)
        vectors = app.state.embed_model(**inputs).last_hidden_state[:, 0].float()
        normalized = torch.nn.functional.normalize(vectors, dim=1)
        return {"vectors": normalized.cpu().tolist()}


@app.post("/generate")
def generate(body: GenerationRequest):
    messages = [
        {"role": "system", "content": "你是银行制度演练的证据选择器。按要求选择候选编号，只输出 JSON。"},
        {"role": "user", "content": body.prompt},
    ]
    tokenizer = app.state.generator_tokenizer
    with app.state.lock, torch.inference_mode():
        prompt = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        tokens = tokenizer(prompt, return_tensors="pt").to(app.state.device)
        output = app.state.generator_model.generate(
            **tokens, do_sample=False, max_new_tokens=64, pad_token_id=tokenizer.eos_token_id
        )
        text = tokenizer.decode(output[0, tokens.input_ids.shape[1]:], skip_special_tokens=True)
    return {"text": text}
