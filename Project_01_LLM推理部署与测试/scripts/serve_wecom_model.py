"""Serve a local OpenAI-compatible model with WeCom document routing."""

import argparse
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, Request
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse, Response, StreamingResponse

from wecom_document_middleware import document_completion


def create_app(model: str, backend_port: int) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{backend_port}",
            timeout=httpx.Timeout(180, connect=3),
            trust_env=False,
        ) as client:
            app.state.model_client = client
            yield

    app = FastAPI(lifespan=lifespan)

    async def forward(request: Request, *, body=None, stream=False):
        client = request.app.state.model_client
        outgoing = client.build_request(request.method, request.url.path, json=body)
        try:
            upstream = await client.send(outgoing, stream=stream)
        except httpx.RequestError:
            return JSONResponse({"error": {"message": "Local model endpoint unavailable"}}, status_code=503)
        content_type = upstream.headers.get("content-type", "application/json")
        if stream:
            return StreamingResponse(
                upstream.aiter_bytes(), status_code=upstream.status_code,
                media_type=content_type, background=BackgroundTask(upstream.aclose),
            )
        return Response(upstream.content, status_code=upstream.status_code, media_type=content_type)

    @app.get("/health")
    @app.get("/v1/models")
    async def status(request: Request):
        return await forward(request)

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        try:
            payload = await request.json()
        except ValueError:
            return JSONResponse({"error": {"message": "Invalid JSON request"}}, status_code=400)
        if isinstance(payload, dict) and (routed := document_completion(payload, model=model)):
            return JSONResponse(routed)
        return await forward(request, body=payload, stream=isinstance(payload, dict) and bool(payload.get("stream")))

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--backend-port", required=True, type=int)
    args = parser.parse_args()
    uvicorn.run(create_app(args.model, args.backend_port), host="127.0.0.1", port=args.port)
