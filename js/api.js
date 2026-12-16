// Centralized backend access.
// All fetch calls to the FastAPI backend and their error handling live here.

const currentHost = window.location.hostname || "127.0.0.1";
export const API_BASE = `http://${currentHost}:8000/api`;

function normalizeError(err, fallback) {
    if (err && err.name === 'AbortError') {
        return { ok: false, aborted: true, error: 'Request aborted.' };
    }
    return { ok: false, error: (err && err.message) || fallback };
}

async function getJson(path, fallback) {
    try {
        const res = await fetch(API_BASE + path);
        if (!res.ok) throw new Error(`Request failed (${res.status})`);
        const data = await res.json();
        return { ok: true, data };
    } catch (err) {
        return normalizeError(err, fallback);
    }
}

export function getBenchmark() {
    return getJson('/benchmark', 'Error connecting to backend.');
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
        if (!res.ok) throw new Error(`Request failed (${res.status})`);
        const data = await res.json();
        return { ok: true, data };
    } catch (err) {
        return normalizeError(err, 'Runtime pipeline handshake dropped.');
    }
}

// Streams the SSE chat response, invoking onChunk(content) for each token.
// Returns { ok, aborted?, error? } so callers never handle raw fetch errors.
export async function streamChat(payload, signal, onChunk) {
    try {
        const response = await fetch(`${API_BASE}/chat`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
            signal,
        });
        if (!response.ok) throw new Error(`Request failed (${response.status})`);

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
                try {
                    const jsonData = JSON.parse(line.slice(6));
                    onChunk(jsonData.content || '');
                } catch (e) {
                    // Skip partial/malformed chunk buffers.
                }
            }
        }
        return { ok: true };
    } catch (err) {
        return normalizeError(err, 'Connection error.');
    }
}
