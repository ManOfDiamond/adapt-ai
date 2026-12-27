# Architecture

## Overview

Adapt AI is a two-tier local application: a vanilla JS/HTML/CSS frontend
talking to a FastAPI backend over HTTP, with the backend managing a local
Ollama process for all AI inference. There is no cloud AI component, the
backend either talks to Ollama on `localhost`, or reads the host machine's
own hardware stats.

```mermaid
flowchart TD
    A["Browser<br/>index.html + css + js/app.js"]
    B["FastAPI backend (app.py + backend/)"]
    B1["/api/metrics"]
    B2["/api/benchmark"]
    B3["/api/execute"]
    B4["/api/chat"]
    C["psutil / GPUtil / nvidia-smi"]
    D["subprocess (python -I), 5s timeout"]
    E["Ollama process<br/>(auto-launched by the backend)"]
    F["Local model weights<br/>(downloaded once, cached on disk)"]

    A -->|"fetch() over HTTP, same-origin"| B
    B --- B1
    B --- B2
    B --- B3
    B --- B4
    B1 --> C
    B2 --> C
    B3 --> D
    B4 -->|"ollama Python client"| E
    E --> F
```

*(If Mermaid doesn't render properly, see the plain-text version in
[docs/ARCHITECTURE_DIAGRAM.txt](ARCHITECTURE_DIAGRAM.txt).)*

## Components

### Frontend (`index.html`, `css/style.css`, `js/app.js`)

Static files, no build step or framework. `js/app.js` is organized around
three UI phases:

1. **Scan:** `scanBtn` streams `/api/benchmark/stream`, shows each step as it
   runs, then renders the compatibility score and recommended model. The scan
   can be cancelled with an `AbortController`, like a chat response.
2. **Workspace launch:** `loadChatBtn` reveals the chat UI and starts a
   `setInterval` poll of `/api/metrics` to drive the live RAM/VRAM chart.
3. **Chat:** the chat form streams from `/api/chat` via Server-Sent Events
   and renders tokens as they arrive; a code-sandbox button in chat messages
   posts to `/api/execute` and displays the captured output.

### Backend (`app.py` and `backend/`)

`app.py` is a slim entrypoint: it creates the FastAPI app, starts and stops
Ollama with it, sets up CORS, serves the frontend, registers the error handlers
and includes each module's router. The code behind the endpoints is in
`backend/`:

| Module | Responsibility | Endpoints |
|---|---|---|
| `scanner.py` | RAM/GPU detection, compatibility score | `/api/benchmark`, `/api/benchmark/stream`, `/api/metrics` |
| `models.py` | Model catalog, VRAM bands, recommendation, download progress, Ollama process | none |
| `chat.py` | Context trimming, model download, token streaming | `/api/chat` |
| `executor.py` | Runs submitted Python in a subprocess | `/api/execute` |
| `errors.py` | JSON error body and exception handlers | none |
| `sse.py` | Server-Sent Events formatting | none |

Imports go one way, so there are no cycles: `app.py` imports the modules;
`scanner.py` and `chat.py` import `models.py`, `sse.py` and `errors.py`;
`executor.py` imports only `errors.py`. Nothing in `backend/` imports `app.py`.

Shared state is small and stays next to the functions that change it:
`models.py` holds the Ollama process handle, and `app.py` remembers whether the
browser was opened. Call their functions rather than importing the variables,
because an imported copy goes stale. The app doesn't track loaded models;
Ollama does.

`app.py` also re-exports a few names (such as `get_memory_stats` and
`AVAILABLE_MODELS`) for `scripts/benchmark_models.py` and the tests.

What the modules do:

- **Ollama process management (`models.py`):** `is_ollama_running`,
  `start_ollama_if_needed`, `stop_ollama_if_started`,
  `stop_external_ollama_processes`. The backend launches Ollama itself as a
  subprocess on startup, replacing any Ollama that is already running, and
  shuts it down on exit. `get_preferred_cuda_visible_devices` selects the strongest
  detected NVIDIA GPU and passes it to Ollama via `CUDA_VISIBLE_DEVICES`, so
  inference runs on that GPU rather than defaulting to CPU or the wrong card
  on multi-GPU machines.
- **Hardware profiling (`scanner.py`):** `get_memory_stats` (RAM via `psutil`, VRAM via
  `GPUtil` with an `nvidia-smi` fallback on Linux), `calculate_compatibility_score`,
  and `recommend_model_for_vram` (from `models.py`), exposed via `/api/benchmark` and
  `/api/metrics`. `/api/benchmark/stream` runs the same scan and sends
  `progress` events, then one `result` or `error` event, via Server-Sent
  Events. Its checks run in a thread so events are sent as they happen.
- **AI functionality (`chat.py`, `executor.py`):** `/api/chat` streams from Ollama via Server-Sent
  Events, with `compress_context_safeguard` trimming conversation history
  once it grows past a token estimate, to avoid overflowing the model's
  context window on long sessions. `/api/execute` runs user-submitted Python
  in an isolated subprocess (`python -I`) with a 5-second timeout and a
  blocklist on a few dangerous builtins (see README's Known Limitations for
  the exact scope of this protection).

### Errors

Every HTTP error has the same JSON body, defined in `backend/errors.py`:

```json
{"error": "Ollama is not running at 127.0.0.1:11434.", "detail": null}
```

`error` is a message that can be shown to the user. `detail` holds extra
information, such as the invalid fields, or `null`.

| Status | When |
|---|---|
| 400 | Invalid JSON, a missing or mistyped field, a malformed chat message, or a blank model |
| 404, 405 | Unknown path, or wrong method |
| 500 | The scan or metrics failed, the Python runner could not start, or an unexpected error. The cause is only logged on the server. |
| 503 | `/api/chat` could not reach Ollama |

Three cases are deliberately not HTTP errors:

- **A model that isn't downloaded yet.** `/api/chat` downloads it and streams
  the progress.
- **Submitted code that fails or times out.** `/api/execute` answers 200 with
  `{"success": false, "output": ...}`, because the request itself worked.
- **A failure after a stream has started.** The 200 status is already sent, so
  the stream sends an event with the same `error` and `detail` fields, next to
  the stream's usual ones.

In the frontend, `js/api.js` reads `error` from any failed response.

## Data flow: a chat message, end to end

1. User types a message and submits the chat form.
2. `js/app.js` POSTs the full message history to `/api/chat`.
3. `compress_context_safeguard` trims the history if it's grown too long.
4. The backend checks whether the selected model is already pulled
   (`ollama.show`). If Ollama can't be reached, it answers 503. If the model
   is missing, it streams pull progress back to the frontend
   while downloading.
5. `ollama.chat(..., stream=True)` streams tokens from the local Ollama
   process back through the FastAPI endpoint as Server-Sent Events.
6. `js/app.js` appends each token to the chat UI as it arrives.

At no point does a chat message, a benchmark result, or an executed code
snippet get sent anywhere off the host machine; the only outbound network
call in the whole system is Ollama's one-time model weight download from its
own model library.

## Key design decisions

- **A small `backend/` package, one module per concern.** The backend began as
  a single `app.py` and was split once scanning, model management, chat and
  code execution had grown into separate areas. `app.py` remains the
  entrypoint, so `python app.py` works as before.
- **SSE over WebSockets for chat streaming.** Chat is one-directional
  (server → client, token by token) once the request is sent, so SSE is
  simpler than a full WebSocket connection and needs no extra client-side
  library.
- **Ollama auto-launch instead of requiring the user to start it manually.**
  Reduces setup friction for anyone trying the project, one `python app.py`
  is enough, rather than "install Ollama, remember to run `ollama serve`
  first."
- **Subprocess isolation for `/api/execute` instead of in-process `exec()`.**
  A separate `python -I` process means a crash, infinite loop, or hostile
  builtin call is contained to a disposable child process, cannot access the
  FastAPI server's own memory or state, and is killed outright if it runs
  past the timeout.
