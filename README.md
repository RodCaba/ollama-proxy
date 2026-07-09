# ollama-proxy

A transparent metrics proxy for [Ollama](https://ollama.com). Clients talk to the proxy
exactly as they would talk to Ollama (native API and OpenAI-compatible API both work,
streaming included); the proxy forwards everything unchanged and records per-request:

- input / output token counts (parsed from Ollama's own response stats)
- latency and generation speed (tokens/sec)
- CPU %, RAM, GPU utilization % and VRAM (sampled every 0.5s while the request runs)
- model, path, status, client IP, errors

Data is stored in a local SQLite file (`ollama_proxy.db`). A dashboard and JSON stats
API are built in.

## Architecture

```
other devices ──HTTP──▶ proxy (port 11435) ──▶ Ollama (127.0.0.1:11434)
                          │
                          └──▶ SQLite + /_proxy/dashboard
```

With the proxy in place, Ollama itself no longer needs to be exposed to the network —
keep it bound to localhost and only open the proxy port in the firewall. That way no
traffic can bypass metering.

## Setup (Windows)

1. Install [Python 3.11+](https://www.python.org/downloads/) (check "Add to PATH").

2. Clone the repo, then create and activate a virtual environment and install the
   dependencies (the venv is not committed — this must be done once per machine):

   ```powershell
   git clone <repo-url>
   cd ollama-proxy
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. Make sure Ollama listens on localhost only (undo any `OLLAMA_HOST=0.0.0.0` setting):

   ```powershell
   [System.Environment]::SetEnvironmentVariable("OLLAMA_HOST", $null, "Machine")
   ```

   Restart the Ollama service after changing this.

4. Run the proxy. The venv must be active in the current terminal (if it isn't,
   run `.venv\Scripts\activate` first — the prompt shows `(.venv)` when active):

   ```powershell
   uvicorn main:app --host 0.0.0.0 --port 11435
   ```

5. Open the firewall for the proxy port (admin PowerShell) and remove any rule you
   previously added for 11434:

   ```powershell
   New-NetFirewallRule -DisplayName "Ollama Proxy" -Direction Inbound -Protocol TCP -LocalPort 11435 -Action Allow
   ```

6. Point clients at port **11435** instead of 11434:

   ```python
   from openai import OpenAI
   client = OpenAI(base_url="http://<pc-ip>:11435/v1", api_key="unused")
   ```

## Chat UI

http://\<pc-ip\>:11435/_proxy/chat — a browser chat interface with a conversation
sidebar and a model picker (populated from the models installed in Ollama).
Responses stream in live. Conversations are saved in the browser's localStorage,
so each device keeps its own history. Chats made here go through the proxy like
any other client, so they appear in the metrics too.

## Viewing metrics

- **Dashboard**: http://\<pc-ip\>:11435/_proxy/dashboard — totals, per-model and
  per-day breakdowns, recent request log. Auto-refreshes.
- **JSON**: `GET /_proxy/stats` (aggregates), `GET /_proxy/requests?limit=100` (log).
- **Raw data**: query `ollama_proxy.db` with any SQLite client.

## Configuration (environment variables)

| Variable | Default | Purpose |
|----------|---------|---------|
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Upstream Ollama address |
| `PROXY_DB` | `./ollama_proxy.db` | SQLite database path |

## Run at startup

Use Task Scheduler: create a task triggered "At startup", action
`C:\path\to\ollama-proxy\.venv\Scripts\uvicorn.exe`, arguments
`main:app --host 0.0.0.0 --port 11435`, "Start in" set to this folder.
(Or use [NSSM](https://nssm.cc) to install it as a proper Windows service.)

## Notes

- GPU metrics require an NVIDIA card (read via NVML). On AMD/Intel GPUs the proxy
  still works; GPU columns are just empty.
- CPU/RAM/GPU figures are machine-wide, not per-request. With concurrent requests,
  each request records the load of everything running during its window.
- Token counts come from Ollama's response metadata (`eval_count` /
  `prompt_eval_count` on the native API, `usage` on the OpenAI-compatible API), so
  they are exact, not estimates.
