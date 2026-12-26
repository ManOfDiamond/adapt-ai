// Shared application state. ES module exports are live bindings, so importers
// always see the current values held in the `state` object.

export const STORAGE_KEY = 'adapt_ai_sessions';
export const CONFIRM_EXEC_STORAGE_KEY = 'adapt_ai_confirm_exec';
export const THEME_STORAGE_KEY = 'adapt_ai_theme';

export const state = {
    chatSessions: [],
    currentSessionId: null,
    abortController: null,
    scanAbortController: null,
    telemetryInterval: null,
    pendingAttachmentText: null,
    pendingAttachmentImageBase64: null,
    telemetryHistoryChart: null,
    currentTheme: 'dark',
};

export const generateId = () => Math.random().toString(36).substr(2, 9);

export function loadSessions() {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (!saved) return;
    try {
        state.chatSessions = JSON.parse(saved);
        state.chatSessions.sort((a, b) => b.updatedAt - a.updatedAt);
    } catch (e) {
        console.warn('Could not parse saved chat sessions:', e);
    }
}

export function persistSessions() {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state.chatSessions));
}

export function getActiveSession() {
    return state.chatSessions.find(s => s.id === state.currentSessionId);
}
