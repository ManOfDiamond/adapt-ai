// Centralized backend access.
// All fetch calls to the FastAPI backend and their error handling live here.

const currentHost = window.location.hostname || "127.0.0.1";
export const API_BASE = `http://${currentHost}:8000/api`;

function normalizeError(err, fallback) {
    if (err && err.name === 'AbortError') {
        return { ok: false, aborted: true, error: 'Request aborted.' };
    }
    return { ok: false, error: (err && err.message) || fallback, status: err && err.status };
}

// Backend errors are JSON: { error, detail }. `status` marks that the backend
// did answer, unlike a dropped connection.
async function throwIfNotOk(res) {
    if (res.ok) return;
    const body = await res.json().catch(() => null);
    const err = new Error((body && body.error) || `Request failed (${res.status})`);
    err.status = res.status;
    throw err;
}

async function getJson(path, fallback) {
    try {
        const res = await fetch(API_BASE + path);
        await throwIfNotOk(res);
        const data = await res.json();
        return { ok: true, data };
    } catch (err) {
        return normalizeError(err, fallback);
    }
}

// Reads a Server-Sent Events response, invoking onEvent(json) for each event.
async function readEventStream(response, onEvent) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
        const { value, done } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop();

        for (const line of lines) {
            if (!line.startsWith('data: ')) continue;
            let event;
            try {
                event = JSON.parse(line.slice(6));
            } catch (e) {
                continue; // Skip partial/malformed chunk buffers.
            }
            onEvent(event);
        }
    }
}

// Runs the hardware scan, invoking onProgress(event) as each step starts and
// ends. Returns { ok, data?, aborted?, error? }.
export async function streamBenchmark(signal, onProgress) {
    const fallback = 'Error connecting to backend.';
    try {
        const response = await fetch(`${API_BASE}/benchmark/stream`, { signal });
        await throwIfNotOk(response);

        let outcome = { ok: false, error: 'The scan ended before it finished.' };
        await readEventStream(response, (event) => {
            if (event.type === 'progress') onProgress(event);
            else if (event.type === 'result') outcome = { ok: true, data: event.data };
            else if (event.type === 'error') outcome = { ok: false, error: event.message };
        });
        return outcome;
    } catch (err) {
        return normalizeError(err, fallback);
    }
}

export function getMetrics() {
    return getJson('/metrics', 'Metrics unavailable.');
}

export async function executePython(code) {
    try {
        const res = await fetch(`${API_BASE}/execute`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ code }),
        });
        await throwIfNotOk(res);
        const data = await res.json();
        return { ok: true, data };
    } catch (err) {
        return normalizeError(err, 'Runtime pipeline handshake dropped.');
    }
}

// Streams the SSE chat response, invoking onChunk(content, download) for each
// token. `download` is only set while a missing model is being downloaded.
// Returns { ok, aborted?, error? } so callers never handle raw fetch errors.
export async function streamChat(payload, signal, onChunk) {
    try {
        const response = await fetch(`${API_BASE}/chat`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
            signal,
        });
        await throwIfNotOk(response);

        await readEventStream(response, (event) => onChunk(event.content || '', event.download));
        return { ok: true };
    } catch (err) {
        return normalizeError(err, 'Connection error.');
    }
}
