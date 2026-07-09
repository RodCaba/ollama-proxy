"""Transparent metrics proxy for Ollama.

Sits between clients and Ollama, forwards every request unchanged (including
streaming), and records per-request metrics to SQLite: token counts parsed
from Ollama's responses, latency, and CPU/RAM/GPU usage sampled while the
request was in flight.

Endpoints added by the proxy itself:
  GET /_proxy/stats      aggregate metrics (totals, by model, by day)
  GET /_proxy/requests   recent request log
  GET /_proxy/dashboard  HTML dashboard
  GET /_proxy/chat       browser chat UI (conversations + model picker)
"""

import json
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

import db
from sampler import GPU_AVAILABLE, ResourceSampler

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")

# Only buffer this much of a response for token parsing; usage stats live in
# the final chunk, so the tail is what matters, but responses are rarely big.
MAX_PARSE_BYTES = 10 * 1024 * 1024

# Headers we must not forward verbatim. accept-encoding is stripped so the
# upstream response is uncompressed and parseable. origin/referer are stripped
# because Ollama 403s requests whose Origin it doesn't recognize — the proxy is
# the trust boundary, so browser origin headers must not reach it.
SKIP_REQUEST_HEADERS = {
    "host", "content-length", "connection", "keep-alive",
    "transfer-encoding", "accept-encoding", "origin", "referer",
}
SKIP_RESPONSE_HEADERS = {"content-length", "transfer-encoding", "content-encoding", "connection"}

client: httpx.AsyncClient | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global client
    db.init()
    client = httpx.AsyncClient(base_url=OLLAMA_URL, timeout=None)
    yield
    await client.aclose()


app = FastAPI(title="ollama-proxy", lifespan=lifespan)


def _iter_json_objects_reversed(text: str, max_lines: int = 500):
    """Yield JSON objects from the response body, last lines first.

    Handles all three shapes Ollama produces: a single JSON object
    (non-streaming), NDJSON lines (native streaming), and SSE `data: {...}`
    lines (OpenAI-compatible streaming).
    """
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                yield obj
                return
        except json.JSONDecodeError:
            pass
    for line in list(reversed(stripped.splitlines()))[:max_lines]:
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if not line or line == "[DONE]":
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


def extract_usage(body_text: str) -> dict:
    """Pull token counts out of an Ollama response body.

    Native endpoints report prompt_eval_count / eval_count / eval_duration in
    their final object; OpenAI-compatible endpoints report a `usage` object.
    """
    for obj in _iter_json_objects_reversed(body_text):
        if "eval_count" in obj or "prompt_eval_count" in obj:
            completion = obj.get("eval_count")
            tps = None
            if completion and obj.get("eval_duration"):
                tps = round(completion / (obj["eval_duration"] / 1e9), 1)
            return {
                "prompt_tokens": obj.get("prompt_eval_count"),
                "completion_tokens": completion,
                "tokens_per_sec": tps,
            }
        usage = obj.get("usage")
        if isinstance(usage, dict) and ("prompt_tokens" in usage or "completion_tokens" in usage):
            return {
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "tokens_per_sec": None,
            }
    return {}


@app.get("/_proxy/stats")
async def stats():
    totals = db.query(
        """SELECT COUNT(*) AS n_requests,
                  SUM(prompt_tokens) AS prompt_tokens,
                  SUM(completion_tokens) AS completion_tokens,
                  AVG(duration_ms) AS avg_duration_ms
           FROM requests"""
    )[0]
    by_model = db.query(
        """SELECT model, COUNT(*) AS n_requests,
                  SUM(prompt_tokens) AS prompt_tokens,
                  SUM(completion_tokens) AS completion_tokens,
                  AVG(duration_ms) AS avg_duration_ms,
                  AVG(tokens_per_sec) AS avg_tokens_per_sec,
                  AVG(gpu_avg) AS avg_gpu_util,
                  MAX(vram_peak_mb) AS peak_vram_mb,
                  AVG(cpu_avg) AS avg_cpu,
                  MAX(ram_peak_mb) AS peak_ram_mb
           FROM requests WHERE model IS NOT NULL
           GROUP BY model ORDER BY n_requests DESC"""
    )
    by_day = db.query(
        """SELECT substr(ts, 1, 10) AS day, COUNT(*) AS n_requests,
                  SUM(prompt_tokens) AS prompt_tokens,
                  SUM(completion_tokens) AS completion_tokens
           FROM requests GROUP BY day ORDER BY day DESC LIMIT 30"""
    )
    return {"gpu_metrics_available": GPU_AVAILABLE, "totals": totals,
            "by_model": by_model, "by_day": by_day}


@app.get("/_proxy/requests")
async def recent_requests(limit: int = 50):
    return db.query("SELECT * FROM requests ORDER BY id DESC LIMIT ?", (min(limit, 500),))


def _serve_html(filename: str) -> HTMLResponse:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
    with open(path, encoding="utf-8") as f:
        return HTMLResponse(f.read())


@app.get("/_proxy/dashboard")
async def dashboard():
    return _serve_html("dashboard.html")


@app.get("/_proxy/chat")
async def chat_ui():
    return _serve_html("chat.html")


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS", "PATCH"],
)
async def proxy(request: Request, path: str):
    body = await request.body()
    model = None
    if body:
        try:
            payload = json.loads(body)
            if isinstance(payload, dict):
                model = payload.get("model")
        except json.JSONDecodeError:
            pass

    headers = {
        k: v for k, v in request.headers.items() if k.lower() not in SKIP_REQUEST_HEADERS
    }
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    client_ip = request.client.host if request.client else None
    started = time.perf_counter()

    sampler = ResourceSampler()
    sampler.start()

    url = httpx.URL(path="/" + path, query=request.url.query.encode() or None)
    upstream_request = client.build_request(request.method, url, headers=headers, content=body)
    try:
        upstream = await client.send(upstream_request, stream=True)
    except httpx.HTTPError as exc:
        resource_stats = await sampler.stop()
        db.record(
            ts=ts, method=request.method, path="/" + path, model=model,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            client_ip=client_ip, error=str(exc), **resource_stats,
        )
        return JSONResponse({"error": f"upstream unreachable: {exc}"}, status_code=502)

    response_headers = {
        k: v for k, v in upstream.headers.items() if k.lower() not in SKIP_RESPONSE_HEADERS
    }

    async def stream_and_record():
        buffered = bytearray()
        error = None
        try:
            async for chunk in upstream.aiter_bytes():
                if len(buffered) < MAX_PARSE_BYTES:
                    buffered.extend(chunk)
                yield chunk
        except httpx.HTTPError as exc:
            error = str(exc)
            raise
        finally:
            await upstream.aclose()
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            resource_stats = await sampler.stop()
            usage = extract_usage(buffered.decode("utf-8", errors="replace"))
            db.record(
                ts=ts, method=request.method, path="/" + path, model=model,
                status=upstream.status_code, duration_ms=duration_ms,
                client_ip=client_ip, error=error, **usage, **resource_stats,
            )

    return StreamingResponse(
        stream_and_record(), status_code=upstream.status_code, headers=response_headers
    )
