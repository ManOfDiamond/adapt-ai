# Local AI Verification, Privacy, and Safety

## What runs on-device

- **Chat inference:** every chat completion (`/api/chat`) is served by a
  locally-running Ollama process on your own machine. No prompt, response,
  or chat history is sent to any cloud AI API.
- **Hardware profiling:** `/api/metrics` and `/api/benchmark` read your
  system's own RAM (`psutil`) and VRAM (`GPUtil`, with an `nvidia-smi`
  fallback on Linux) directly from the host machine.
- **Code execution:** `/api/execute` runs submitted Python in a local
  subprocess on your machine; the code and its output never leave the host.

## Code Execution Guardrails

`/api/execute` applies multiple defense-in-depth safeguards when running submitted Python snippets:

- **Isolated subprocess & timeout:** Code executes in a separate `python -I` subprocess with a configurable timeout (default `5` seconds via `ADAPT_AI_EXEC_TIMEOUT_SECONDS`).
- **Blocked builtins:** A prelude disables `open`, `input`, `exit`, and `quit` before running user code.
- **Working-directory isolation:** Each run uses a dedicated, short-lived temporary directory (`tempfile.TemporaryDirectory`) as `cwd` rather than the server's project directory.
- **Output truncation:** Captured `stdout`/`stderr` is capped to a configurable byte limit (default `16384` bytes / 16 KB via `ADAPT_AI_MAX_EXEC_OUTPUT_BYTES`) with a `[output truncated]` marker if exceeded.
- **User confirmation toggle:** The chat UI includes a **Confirm code execution** toggle (enabled by default) that prompts you to review the snippet before sending it to `/api/execute`.

## What requires internet

- **Model downloads:** The first time you select a model that isn't already
  pulled, Ollama downloads its weights from its own model library. This is
  the only outbound network call the app makes as part of its core
  functionality. Once a model is on disk, chatting with it works fully
  offline.

## Does any user data leave the device?

No. Chat messages, attached files, executed code, and hardware telemetry all
stay local. The app does not call any third-party analytics, logging, or AI
API service.

## Data handling and storage

- Chat session history is kept in the browser's in-memory JS state for the
  current session; it is not written to disk by the backend and is not
  persisted anywhere once the browser tab is closed, beyond what the browser
  itself may cache.
- `/api/execute` does not write submitted code to disk, it's passed directly
  to a subprocess and discarded after execution.
- No user accounts, authentication, or telemetry collection exist in this
  project.

## Permissions

The app itself doesn't request any OS-level permissions beyond what a normal
local web server and subprocess launcher need (opening a port, spawning
`ollama` and `python` subprocesses). File attachments in chat are handled
client-side in the browser; see `js/app.js` for exactly how attached files
are read and sent to `/api/chat`.

## Known risks

See the "Known limitation(s)" section in [README.md](README.md) for the
current state of `/api/execute`'s sandboxing and CORS configuration. While
execution uses subprocess isolation, blocked builtins, a timeout, output caps,
a temporary `cwd`, and UI confirmation, it is not a full container-level
sandbox, so this project should be run locally and not exposed on a shared or
public network.
