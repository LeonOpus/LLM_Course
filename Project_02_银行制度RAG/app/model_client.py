"""Small HTTP client for the local model worker."""

import json
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


class ModelUnavailable(RuntimeError):
    pass


class ModelClient:
    def __init__(self, base_url: str):
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.port is None
            or parsed.username
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("BANK_MODEL_URL must be an http://127.0.0.1:PORT address")
        self.base_url = base_url.rstrip("/")
        self.opener = build_opener(ProxyHandler({}))

    def request(self, path: str, body: dict | None = None, timeout: int = 30) -> dict:
        headers = {"Content-Type": "application/json"}
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            with self.opener.open(Request(self.base_url + path, data=data, headers=headers), timeout=timeout) as response:
                result = json.load(response)
        except (URLError, TimeoutError, ValueError, OSError) as exc:
            raise ModelUnavailable(path) from exc
        if not isinstance(result, dict):
            raise ModelUnavailable(path)
        return result

    def health(self) -> dict:
        try:
            return self.request("/health", timeout=2)
        except ModelUnavailable:
            return {}

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = self.request("/embed", {"texts": texts}).get("vectors")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise ModelUnavailable("invalid embedding response")
        return vectors

    def generate(self, prompt: str) -> str:
        text = self.request("/generate", {"prompt": prompt}).get("text")
        if not isinstance(text, str):
            raise ModelUnavailable("invalid generation response")
        return text
