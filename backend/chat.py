"""Chat inference: context trimming, model download and token streaming."""

from typing import Optional

import httpx
import ollama
from fastapi import APIRouter
from fastapi.concurrency import iterate_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.errors import ApiError
from backend.models import DownloadProgress, model_supports_thinking, ollama_address
from backend.sse import sse_error, sse_event

router = APIRouter()


class ChatPayload(BaseModel):
    model: str
    messages: list
    options: Optional[dict] = None


def compress_context_safeguard(messages: list) -> list:
    def estimate_tokens(msg): 
        text_tokens = len(msg.get('content', '').split()) * 1.3
        image_penalty = 1000 if msg.get('images') else 0 
        return text_tokens + image_penalty

    total_tokens = sum(estimate_tokens(msg) for msg in messages)
    
    if total_tokens > 2000 and len(messages) > 3:
        system_prompt = messages[0]
        recent_conversation = messages[-4:] 
        return [system_prompt, {"role": "user", "content": "[Context compressed.]"}, *recent_conversation]
    return messages


def check_chat_payload(payload: ChatPayload) -> None:
    """Reject only what the code below cannot process."""
    if not payload.model.strip():
        raise ApiError(400, "No model selected.")
    for index, message in enumerate(payload.messages):
        if not isinstance(message, dict):
            raise ApiError(400, "Invalid message.", f"messages[{index}] must be an object")
        if not isinstance(message.get("content", ""), str):
            raise ApiError(400, "Invalid message.", f"messages[{index}].content must be a string")


def is_model_downloaded(model: str) -> bool:
    try:
        ollama.show(model)
        return True
    except ollama.ResponseError:
        return False
    except (ConnectionError, httpx.TransportError) as e:
        print(f"[Backend Error] Ollama show failed: {e}")
        raise ApiError(503, f"Ollama is not running at {ollama_address()}.") from e


@router.post("/api/chat")
async def chat_stream(payload: ChatPayload):
    check_chat_payload(payload)
    safe_messages = compress_context_safeguard(payload.messages)
    
    chat_options = {}
    options = payload.options or {}
    if options.get("num_ctx") is not None:
        chat_options["num_ctx"] = options["num_ctx"]

    # Checked before the stream starts, while a 503 can still be sent.
    needs_download = not is_model_downloaded(payload.model)

    async def event_generator():
        if needs_download:
            print(f"\n[Adapt AI] Model '{payload.model}' not found locally. Initiating background pull...")
            
            newline = "\n"
            msg = f"*(Downloading `{payload.model}`. This is only needed once.)*{newline}{newline}"
            yield sse_event({'content': msg})
            
            try:
                download = DownloadProgress()
                yield sse_event({"content": "", "download": {"percent": 0}})
                # In a thread, so the server keeps responding during the download.
                async for progress in iterate_in_threadpool(ollama.pull(payload.model, stream=True)):
                    if download.update(progress):
                        yield sse_event({"content": "", "download": {"percent": download.percent}})
                    status = progress.get('status', '')
                    completed = progress.get('completed')
                    total = progress.get('total')
                    
                    if total is not None and completed is not None and total > 0:
                        percent = int((completed / total) * 100)
                        print(f"\rDownloading: {status} [{percent}%]", end="", flush=True)
                    else:
                        print(f"\rDownloading: {status}", end="", flush=True)
                print(f"\n[Adapt AI] Model '{payload.model}' successfully downloaded!\n")
                if download.percent < 100:
                    yield sse_event({"content": "", "download": {"percent": 100}})
            except Exception as e:
                print(f"\n[Adapt AI] Warning: Pull interrupted: {e}")
                yield sse_error("Model download failed.", content='⚠️ Model download failed. Check VS Code terminal.')
                return

        # Qwen 3 (and other thinking-capable models) would otherwise spend
        # time on a hidden reasoning trace (or leak <think> tags into the
        # reply on some Ollama versions). The UI only renders `content`, so
        # turn thinking off for models that report the capability.
        chat_kwargs = {}
        if model_supports_thinking(payload.model):
            chat_kwargs["think"] = False

        try:
            stream = ollama.chat(model=payload.model, messages=safe_messages, stream=True, options=chat_options, **chat_kwargs)
            for chunk in stream:
                yield sse_event({'content': chunk['message']['content']})
        except Exception as e:
            print(f"[Backend Error] Ollama stream failed: {e}")
            error_msg = "⚠️ **System Alert:** The model failed to load. Ensure Ollama is running and you have sufficient VRAM."
            yield sse_error("The model failed to load.", content=error_msg)
            
    return StreamingResponse(event_generator(), media_type="text/event-stream")
