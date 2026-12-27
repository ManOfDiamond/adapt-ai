"""Chat inference: context trimming, model download and token streaming."""

from typing import Optional

import ollama
from fastapi import APIRouter
from fastapi.concurrency import iterate_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.models import DownloadProgress, model_supports_thinking
from backend.sse import sse_event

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


@router.post("/api/chat")
async def chat_stream(payload: ChatPayload):
    safe_messages = compress_context_safeguard(payload.messages)
    
    chat_options = {}
    options = payload.options or {}
    if options.get("num_ctx") is not None:
        chat_options["num_ctx"] = options["num_ctx"]

    async def event_generator():
        try:
            ollama.show(payload.model)
        except ollama.ResponseError:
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
                yield sse_event({'content': '⚠️ Model download failed. Check VS Code terminal.'})
                return
        except Exception as e:
            # Ollama may be entirely unreachable (not just missing the model).
            # Yield a clean SSE error instead of crashing the stream, which
            # would otherwise produce an incomplete-chunked-encoding error.
            print(f"[Backend Error] Ollama show failed: {e}")
            yield sse_event({'content': '⚠️ **System Alert:** Ollama is not reachable. Ensure it is running.'})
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
            yield sse_event({'content': error_msg})
            
    return StreamingResponse(event_generator(), media_type="text/event-stream")
