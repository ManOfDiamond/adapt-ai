"""Runs user-submitted Python in a disposable subprocess."""

import errno
import os
import subprocess
import sys
import tempfile

from fastapi import APIRouter
from pydantic import BaseModel

from backend.errors import ApiError

router = APIRouter()

MAX_EXEC_OUTPUT_BYTES = int(os.environ.get("ADAPT_AI_MAX_EXEC_OUTPUT_BYTES", 16384))
EXEC_TIMEOUT_SECONDS = int(os.environ.get("ADAPT_AI_EXEC_TIMEOUT_SECONDS", 5))


class CodePayload(BaseModel):
    code: str


def truncate_execution_output(text: str, max_bytes: int = MAX_EXEC_OUTPUT_BYTES) -> str:
    """Truncate captured subprocess output to max_bytes UTF-8 with a clear marker."""
    limit = max(0, max_bytes)
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return text
    truncated = encoded[:limit].decode("utf-8", errors="ignore").rstrip()
    return f"{truncated}\n\n[output truncated]" if truncated else "[output truncated]"


@router.post("/api/execute")
async def execute_python_code(payload: CodePayload):
    # Run in a separate subprocess (not in-process exec()) so a crash, hang,
    # or attempt to touch the server's own state can't affect this app --
    # the child process is disposable and killed on timeout.
    restricted_prelude = (
        "import builtins\n"
        "_blocked = ('open', 'input', 'exit', 'quit')\n"
        "for _name in _blocked:\n"
        "    if hasattr(builtins, _name):\n"
        "        setattr(builtins, _name, None)\n"
    )
    full_code = restricted_prelude + payload.code

    try:
        with tempfile.TemporaryDirectory(prefix="adapt_ai_exec_") as exec_cwd:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", full_code],
                capture_output=True,
                text=True,
                cwd=exec_cwd,
                timeout=EXEC_TIMEOUT_SECONDS,
            )
        output = proc.stdout
        if proc.returncode != 0:
            output = (output + "\n" + proc.stderr).strip()
            output = truncate_execution_output(output) if output else "Runtime Error: process exited with a non-zero status."
            return {"success": False, "output": output}
        if not output.strip():
            output = "[Execution Successful: No terminal output returned.]"
        else:
            output = truncate_execution_output(output)
        return {"success": True, "output": output}
    except subprocess.TimeoutExpired:
        return {"success": False, "output": f"Runtime Error: execution timed out after {EXEC_TIMEOUT_SECONDS} seconds."}
    except Exception as e:
        # Caused by the submitted code (a null byte, undecodable output, or too
        # long for a command line), so it is a failed run, not a server error.
        too_long = getattr(e, "errno", None) == errno.E2BIG or getattr(e, "winerror", None) == 206
        if isinstance(e, ValueError) or too_long:
            return {"success": False, "output": f"Runtime Error: {str(e)}"}
        print(f"[Backend Error] Could not run submitted code: {e}")
        raise ApiError(500, "Could not start the Python runner.") from e
