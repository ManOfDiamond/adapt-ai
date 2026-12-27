// Chat workspace: sessions, rendering, streaming replies, code sandbox,
// attachments, export/clear, and execution-confirmation gate.

import { state, persistSessions, getActiveSession, generateId, CONFIRM_EXEC_STORAGE_KEY } from './state.js';
import { executePython, streamChat } from './api.js';
import { getSelectedModelId } from './models.js';

// ---------- Session persistence & navigation ----------

export function saveSessions() {
    persistSessions();
    renderSidebar();
    renderChatHistoryUI();
}

export function createNewWorkspace() {
    const newSession = {
        id: generateId(),
        title: "New Workspace",
        messages: [{ role: "system", content: "You are a helpful AI assistant." }],
        updatedAt: Date.now()
    };
    state.chatSessions.unshift(newSession);
    switchWorkspace(newSession.id);
}

export function switchWorkspace(id) {
    if (state.abortController) state.abortController.abort();
    state.currentSessionId = id;
    saveSessions();
}

export function deleteWorkspace(id, event) {
    event.stopPropagation();
    state.chatSessions = state.chatSessions.filter(s => s.id !== id);
    if (state.currentSessionId === id) {
        state.currentSessionId = state.chatSessions.length > 0 ? state.chatSessions[0].id : null;
        if (!state.currentSessionId) createNewWorkspace();
        else switchWorkspace(state.currentSessionId);
    } else {
        saveSessions();
    }
}

export function renderSidebar() {
    const listContainer = document.getElementById('sidebarChatList');
    if (!listContainer) return;
    listContainer.innerHTML = "";

    state.chatSessions.forEach(session => {
        const isActive = session.id === state.currentSessionId;
        const activeClasses = isActive ? "ai-chat-item-active" : "ai-chat-item";

        listContainer.insertAdjacentHTML('beforeend', `
        <div onclick="switchWorkspace('${session.id}')" class="group flex items-center justify-between p-3 rounded-lg border ${activeClasses} cursor-pointer transition-all">
            <div class="truncate text-sm flex-1 pr-2">${session.title}</div>
            <button onclick="deleteWorkspace('${session.id}', event)" class="opacity-0 group-hover:opacity-100 text-slate-500 hover:text-red-400 transition-opacity">
            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path></svg>
            </button>
        </div>
        `);
    });
}

// Inline onclick handlers in the DOM require these to be global.
window.switchWorkspace = switchWorkspace;
window.deleteWorkspace = deleteWorkspace;
window.saveSessions = saveSessions;

window.editMessage = function (index) {
    const activeSession = getActiveSession();
    if (!activeSession) return;
    const originalText = activeSession.messages[index].content;
    const container = document.getElementById(`msg-${index}-container`);
    if (!container) return;

    container.innerHTML = `
        <textarea id="edit-input-${index}" class="w-full bg-slate-100 text-slate-900 p-3 rounded-lg border focus:outline-cyan-500 min-h-[100px] shadow-inner font-mono text-xs">${originalText}</textarea>
        <div class="flex justify-end gap-3 mt-3">
        <button onclick="saveSessions()" class="text-xs text-slate-500 hover:text-slate-700 font-bold transition-colors">Cancel</button>
        <button onclick="submitEdit(${index})" class="text-xs bg-cyan-600 text-white px-4 py-2 rounded-lg hover:bg-cyan-500 font-bold shadow-md transition-colors">Save & Send</button>
        </div>
    `;
};

window.submitEdit = async function (index) {
    const activeSession = getActiveSession();
    if (!activeSession) return;
    const newText = document.getElementById(`edit-input-${index}`).value.trim();
    if (!newText) return;

    activeSession.messages[index].content = newText;
    activeSession.messages = activeSession.messages.slice(0, index + 1);

    saveSessions();
    await generateResponse(activeSession);
};

// ---------- Rendering ----------

async function copyTextToClipboard(text, btn, defaultLabel) {
    try {
        if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(text);
        } else {
            const textarea = document.createElement('textarea');
            textarea.value = text;
            textarea.style.position = 'fixed';
            textarea.style.opacity = '0';
            document.body.appendChild(textarea);
            textarea.select();
            document.execCommand('copy');
            document.body.removeChild(textarea);
        }
        if (btn._copyTimer) clearTimeout(btn._copyTimer);
        btn.innerText = "Copied!";
        btn.classList.add('copied');
        btn._copyTimer = setTimeout(() => {
            btn.innerText = defaultLabel;
            btn.classList.remove('copied');
        }, 1500);
    } catch (err) {
        console.error("Failed to copy text:", err);
    }
}

export function attachCodeSandboxActionButtons(containerId) {
    const bubble = document.getElementById(containerId);
    if (!bubble) return;
    const preBlocks = bubble.querySelectorAll('pre');

    preBlocks.forEach((pre) => {
        if (pre.querySelector('.sandbox-mount')) return;
        const codeElement = pre.querySelector('code');
        const pureCodeString = codeElement ? codeElement.innerText : pre.innerText;

        const widget = document.createElement('div');
        widget.className = "sandbox-mount mt-2 flex flex-col border-t border-white/10 pt-2";
        widget.innerHTML = `
            <div class="flex items-center gap-2 flex-wrap">
                <button type="button" class="run-code-btn bg-emerald-400/10 hover:bg-emerald-400/20 text-emerald-400 text-[10px] font-mono font-semibold px-2.5 py-1 rounded border border-emerald-400/20 active:scale-95 transition-all">▶ Execute Python</button>
                <button type="button" class="copy-btn copy-code-btn ai-btn-ghost">Copy</button>
            </div>
            <div class="console-wrapper hidden mt-2 bg-slate-950 border border-white/5 rounded-lg p-2 shadow-inner">
                <div class="flex items-center justify-between border-b border-white/5 pb-1 mb-1.5">
                    <span class="text-[10px] font-mono uppercase tracking-wider text-slate-500">Output</span>
                    <button type="button" class="copy-btn copy-output-btn ai-btn-ghost">Copy</button>
                </div>
                <div class="console-output font-mono text-[11px] text-emerald-400 whitespace-pre-wrap"></div>
            </div>
        `;

        const copyCodeBtn = widget.querySelector('.copy-code-btn');
        copyCodeBtn.onclick = () => copyTextToClipboard(pureCodeString, copyCodeBtn, "Copy");

        const consoleWrapper = widget.querySelector('.console-wrapper');
        const consoleBox = widget.querySelector('.console-output');
        const copyOutputBtn = widget.querySelector('.copy-output-btn');
        copyOutputBtn.onclick = () => copyTextToClipboard(consoleBox.innerText, copyOutputBtn, "Copy");

        widget.querySelector('.run-code-btn').onclick = async (e) => {
            const btn = e.target;
            btn.innerText = "⏳ Executing...";
            consoleWrapper.classList.remove('hidden');
            consoleBox.innerText = "Initializing runtime space...";

            const result = await executePython(pureCodeString);
            if (result.ok) {
                consoleBox.innerText = result.data.output;
                consoleBox.className = `console-output font-mono text-[11px] whitespace-pre-wrap ${result.data.success ? 'text-emerald-400' : 'text-rose-400'}`;
            } else {
                consoleBox.innerText = result.error;
                consoleBox.className = "console-output font-mono text-[11px] whitespace-pre-wrap text-rose-400";
            }
            btn.innerText = "▶ Execute Python";
        };
        pre.appendChild(widget);
    });
}

export function renderChatHistoryUI() {
    const chatHistory = document.getElementById('chatHistory');
    if (!chatHistory) return;
    chatHistory.innerHTML = "";

    const activeSession = getActiveSession();
    if (!activeSession) return;

    if (activeSession.messages.length <= 1) {
        chatHistory.insertAdjacentHTML('beforeend', `
            <div class="flex items-start gap-4">
            <div class="w-8 h-8 rounded-full bg-gradient-to-br from-cyan-400 to-emerald-500 flex items-center justify-center text-white shrink-0">V</div>
            <div class="ai-surface p-4 rounded-2xl rounded-tl-sm text-sm text-ai-text border ai-border">Hardware guardrails active. Ready for new queries.</div>
            </div>
        `);
        return;
    }

    activeSession.messages.forEach((msg, index) => {
        if (msg.role === 'system') return;

        let displayContent = msg.content;
        if (msg.images && msg.images.length > 0) {
            displayContent = `<div class="mb-2 text-xs text-emerald-400 border border-emerald-500/30 bg-emerald-900/20 px-2 py-1 rounded inline-block">📸 Image Attached</div><br>${displayContent}`;
        }

        const bubbleId = `bubble-${state.currentSessionId}-${index}`;

        if (msg.role === 'user') {
            chatHistory.insertAdjacentHTML('beforeend', `
                <div class="flex items-start gap-4 justify-end w-full group">
                <button onclick="editMessage(${index})" class="opacity-0 group-hover:opacity-100 text-slate-500 hover:text-cyan-400 mt-2 p-2 transition-opacity" title="Edit Message">✏️</button>
                <div id="msg-${index}-container" class="ai-chat-bubble-user p-4 rounded-2xl rounded-tr-sm text-sm font-medium max-w-[85%] whitespace-pre-wrap">${displayContent}</div>
                </div>
            `);
        } else {
            chatHistory.insertAdjacentHTML('beforeend', `
                <div class="flex items-start gap-4 w-full">
                <div class="w-8 h-8 rounded-full bg-gradient-to-br from-cyan-400 to-emerald-500 flex items-center justify-center text-white shrink-0">V</div>
                <div id="${bubbleId}" class="ai-chat-bubble-assistant p-4 rounded-2xl rounded-tl-sm text-sm border prose max-w-[85%] overflow-x-auto">${marked.parse(msg.content)}</div>
                </div>
            `);
            attachCodeSandboxActionButtons(bubbleId);
        }
    });
    chatHistory.scrollTop = chatHistory.scrollHeight;
}

// ---------- Streaming chat ----------

function createDownloadStatus({ percent }) {
    const downloaded = percent >= 100;
    const container = document.createElement('div');
    container.className = 'model-download';

    const label = document.createElement('div');
    label.textContent = downloaded ? 'Loading model...' : `Downloading model: ${percent}%`;

    const bar = document.createElement('progress');
    bar.max = 100;
    bar.setAttribute('aria-label', 'Model download');
    // Without a value the bar shows activity instead of an amount.
    if (!downloaded) bar.value = percent;

    container.append(label, bar);
    return container;
}

export async function generateResponse(activeSession) {
    const chatHistory = document.getElementById('chatHistory');
    const selectedModelId = getSelectedModelId();

    document.getElementById('sendBtn').classList.add('hidden');
    document.getElementById('stopBtn').classList.remove('hidden');
    document.getElementById('chatInput').disabled = true;

    const aiResponseId = "ai-" + Date.now();
    chatHistory.insertAdjacentHTML('beforeend', `
        <div class="flex items-start gap-4 w-full">
        <div class="w-8 h-8 rounded-full bg-gradient-to-br from-cyan-400 to-emerald-500 flex items-center justify-center text-white shrink-0 shadow-lg shadow-cyan-500/20">V</div>
        <div id="${aiResponseId}" class="ai-chat-bubble-assistant p-4 rounded-2xl rounded-tl-sm text-sm border prose">
            <span class="animate-pulse">Initializing request...</span>
        </div>
        </div>
    `);
    chatHistory.scrollTop = chatHistory.scrollHeight;
    const aiBubble = document.getElementById(aiResponseId);

    state.abortController = new AbortController();
    const signal = state.abortController.signal;

    const payload = {
        model: selectedModelId,
        messages: activeSession.messages,
        options: { num_ctx: parseInt(document.getElementById('slider-num_ctx').value) }
    };

    let currentReply = "";

    const result = await streamChat(payload, signal, (content, download) => {
        currentReply += content;
        aiBubble.innerHTML = marked.parse(currentReply);
        if (download) aiBubble.appendChild(createDownloadStatus(download));
        chatHistory.scrollTop = chatHistory.scrollHeight;
    });
    // Not part of the reply, so keep it out of the saved message.
    aiBubble.querySelector('.model-download')?.remove();

    if (result.ok) {
        activeSession.messages.push({ role: "assistant", content: currentReply });
        activeSession.updatedAt = Date.now();
        saveSessions();
        attachCodeSandboxActionButtons(aiResponseId);
    } else if (result.aborted) {
        aiBubble.innerHTML += "<br><br><em class='text-amber-500'>[Generation safely interrupted.]</em>";
        activeSession.messages.push({ role: "assistant", content: aiBubble.innerText });
        saveSessions();
    } else {
        const errorLine = document.createElement('div');
        errorLine.className = 'text-red-400 mt-2';
        errorLine.textContent = result.status ? `[Error] ${result.error}` : '[Connection Error] Ensure backend is running.';
        aiBubble.appendChild(errorLine);
    }

    document.getElementById('chatInput').disabled = false;
    document.getElementById('chatInput').focus();
    document.getElementById('sendBtn').classList.remove('hidden');
    document.getElementById('stopBtn').classList.add('hidden');
}

// ---------- Execution confirmation gate ----------

function shouldConfirmExecution() {
    const toggle = document.getElementById('confirmExecToggle');
    return toggle ? toggle.checked : true;
}

function extractCodeFromPre(pre) {
    if (!pre) return '';
    const codeElement = pre.querySelector('code');
    if (codeElement) return codeElement.innerText;
    const clone = pre.cloneNode(true);
    clone.querySelectorAll('.sandbox-mount').forEach(el => el.remove());
    return clone.innerText;
}

function confirmCodeExecution(code) {
    return new Promise((resolve) => {
        const modal = document.getElementById('execConfirmModal');
        const preview = document.getElementById('execConfirmPreview');
        const cancelBtn = document.getElementById('execConfirmCancelBtn');
        const runBtn = document.getElementById('execConfirmRunBtn');

        if (!modal || !preview || !cancelBtn || !runBtn) {
            resolve(true);
            return;
        }

        preview.textContent = code;

        const cleanup = (value) => {
            modal.classList.add('hidden');
            runBtn.removeEventListener('click', onRun);
            cancelBtn.removeEventListener('click', onCancel);
            modal.removeEventListener('click', onBackdrop);
            document.removeEventListener('keydown', onKeyDown);
            resolve(value);
        };

        const onRun = () => cleanup(true);
        const onCancel = () => cleanup(false);
        const onBackdrop = (e) => { if (e.target === modal) cleanup(false); };
        const onKeyDown = (e) => { if (e.key === 'Escape') cleanup(false); };

        runBtn.addEventListener('click', onRun);
        cancelBtn.addEventListener('click', onCancel);
        modal.addEventListener('click', onBackdrop);
        document.addEventListener('keydown', onKeyDown);

        modal.classList.remove('hidden');
    });
}

function initExecutionConfirmationGate() {
    const chatHistory = document.getElementById('chatHistory');
    if (!chatHistory) return;

    chatHistory.addEventListener('click', async (e) => {
        const runBtn = e.target.closest('.run-code-btn');
        if (!runBtn || !shouldConfirmExecution()) return;

        if (runBtn.dataset.execConfirmed === '1') {
            delete runBtn.dataset.execConfirmed;
            return;
        }

        e.preventDefault();
        e.stopImmediatePropagation();

        const pre = runBtn.closest('pre');
        const code = extractCodeFromPre(pre);
        const approved = await confirmCodeExecution(code);
        if (approved) {
            runBtn.dataset.execConfirmed = '1';
            runBtn.click();
        }
    }, true);
}

// ---------- Export / clear / modal ----------

function sanitizeFilename(name) {
    return (name || "chat-session")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-+|-+$/g, "") || "chat-session";
}

function downloadFile(content, filename, mimeType) {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
}

function showAppModal({ title, message, confirmText = "OK", isConfirm = false, isDanger = false }) {
    return new Promise((resolve) => {
        const modal = document.getElementById('appModal');
        const titleEl = document.getElementById('appModalTitle');
        const msgEl = document.getElementById('appModalMessage');
        const cancelBtn = document.getElementById('appModalCancelBtn');
        const confirmBtn = document.getElementById('appModalConfirmBtn');
        if (!modal || !titleEl || !msgEl || !cancelBtn || !confirmBtn) {
            resolve(false);
            return;
        }

        titleEl.innerText = title;
        msgEl.innerText = message;
        confirmBtn.innerText = confirmText;

        cancelBtn.classList.toggle('hidden', !isConfirm);
        confirmBtn.className = isDanger
            ? "px-4 py-2 rounded-lg text-xs font-semibold bg-red-600 hover:bg-red-500 text-white transition-colors"
            : "px-4 py-2 rounded-lg text-xs font-semibold bg-cyan-600 hover:bg-cyan-500 text-white transition-colors";

        const cleanup = (value) => {
            modal.classList.add('hidden');
            confirmBtn.removeEventListener('click', onConfirm);
            cancelBtn.removeEventListener('click', onCancel);
            modal.removeEventListener('click', onBackdrop);
            document.removeEventListener('keydown', onKeyDown);
            resolve(value);
        };

        const onConfirm = () => cleanup(true);
        const onCancel = () => cleanup(false);
        const onBackdrop = (e) => { if (e.target === modal) cleanup(false); };
        const onKeyDown = (e) => { if (e.key === 'Escape') cleanup(false); };

        confirmBtn.addEventListener('click', onConfirm);
        cancelBtn.addEventListener('click', onCancel);
        modal.addEventListener('click', onBackdrop);
        document.addEventListener('keydown', onKeyDown);

        modal.classList.remove('hidden');
    });
}

export async function exportCurrentChat(format) {
    const activeSession = getActiveSession();
    if (!activeSession || activeSession.messages.length <= 1) {
        await showAppModal({
            title: "Nothing to Export",
            message: "Send at least one message before exporting this chat session."
        });
        return;
    }

    const exportedAt = new Date().toISOString();
    const dateStamp = exportedAt.slice(0, 10);
    const baseName = `${sanitizeFilename(activeSession.title)}-${dateStamp}`;
    const model = document.getElementById('chatModelDropdown')?.value || null;

    if (format === 'json') {
        const payload = {
            id: activeSession.id,
            title: activeSession.title,
            model,
            updatedAt: new Date(activeSession.updatedAt).toISOString(),
            exportedAt,
            messages: activeSession.messages
        };
        downloadFile(JSON.stringify(payload, null, 2), `${baseName}.json`, "application/json;charset=utf-8");
        return;
    }

    const lines = [
        `# ${activeSession.title}`,
        "",
        `- **Exported:** ${exportedAt}`,
        ...(model ? [`- **Model:** \`${model}\``] : []),
        ""
    ];

    activeSession.messages.forEach(msg => {
        if (msg.role === 'system') return;
        const roleLabel = msg.role === 'user' ? 'User' : 'Assistant';
        lines.push(`## ${roleLabel}`, "");
        if (msg.images && msg.images.length > 0) {
            lines.push(`*[${msg.images.length} image(s) attached]*`, "");
        }
        lines.push(msg.content || "", "");
    });

    downloadFile(lines.join("\n"), `${baseName}.md`, "text/markdown;charset=utf-8");
}

// ---------- Wiring ----------

export function initChat() {
    const newWorkspaceBtn = document.getElementById('newWorkspaceBtn');
    if (newWorkspaceBtn) newWorkspaceBtn.addEventListener('click', createNewWorkspace);

    const fileUpload = document.getElementById('fileUpload');
    const attachmentPreview = document.getElementById('attachmentPreview');
    const attachmentName = document.getElementById('attachmentName');
    const attachBtn = document.getElementById('attachBtn');
    const removeAttachmentBtn = document.getElementById('removeAttachmentBtn');

    if (attachBtn && fileUpload) attachBtn.onclick = () => fileUpload.click();
    if (removeAttachmentBtn && fileUpload && attachmentPreview) {
        removeAttachmentBtn.onclick = () => {
            fileUpload.value = "";
            state.pendingAttachmentText = null;
            state.pendingAttachmentImageBase64 = null;
            attachmentPreview.classList.add('hidden');
        };
    }
    if (fileUpload && attachmentName && attachmentPreview) {
        fileUpload.addEventListener('change', (e) => {
            const file = e.target.files[0];
            if (!file) return;
            attachmentName.innerText = `📎 ${file.name}`;
            attachmentPreview.classList.remove('hidden');
            const reader = new FileReader();

            if (file.type.startsWith('image/')) {
                reader.onload = (event) => {
                    state.pendingAttachmentImageBase64 = event.target.result.split(',')[1];
                    state.pendingAttachmentText = null;
                };
                reader.readAsDataURL(file);
            } else {
                reader.onload = (event) => {
                    state.pendingAttachmentText = `\n\n--- [FILE ATTACHMENT: ${file.name}] ---\n${event.target.result}\n---------------------------\n`;
                    state.pendingAttachmentImageBase64 = null;
                };
                reader.readAsText(file);
            }
        });
    }

    const stopBtn = document.getElementById('stopBtn');
    if (stopBtn) {
        stopBtn.addEventListener('click', () => {
            if (state.abortController) {
                state.abortController.abort();
                state.abortController = null;
            }
        });
    }

    const chatForm = document.getElementById('chatForm');
    if (chatForm) {
        chatForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const chatInput = document.getElementById('chatInput');
            let promptText = chatInput.value.trim();
            const rawUserText = promptText;

            if (state.pendingAttachmentText) promptText += state.pendingAttachmentText;
            if (!promptText && !state.pendingAttachmentImageBase64) return;

            const activeSession = getActiveSession();
            if (!activeSession) return;

            if (activeSession.title === "New Workspace") {
                let newTitle = rawUserText || "Image Analysis";
                if (newTitle.length > 25) newTitle = newTitle.substring(0, 25) + '...';
                activeSession.title = newTitle;
            }

            const newMessage = { role: "user", content: promptText };
            if (state.pendingAttachmentImageBase64) newMessage.images = [state.pendingAttachmentImageBase64];

            activeSession.messages.push(newMessage);
            activeSession.updatedAt = Date.now();

            saveSessions();

            chatInput.value = '';
            const removeBtn = document.getElementById('removeAttachmentBtn');
            if (removeBtn) removeBtn.click();

            await generateResponse(activeSession);
        });
    }

    // Export menu
    const exportChatBtn = document.getElementById('exportChatBtn');
    const exportChatMenu = document.getElementById('exportChatMenu');
    if (exportChatBtn && exportChatMenu) {
        exportChatBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            exportChatMenu.classList.toggle('hidden');
        });
        document.addEventListener('click', (e) => {
            if (!exportChatMenu.classList.contains('hidden') && !exportChatMenu.contains(e.target) && e.target !== exportChatBtn) {
                exportChatMenu.classList.add('hidden');
            }
        });
    }
    const exportMarkdownBtn = document.getElementById('exportMarkdownBtn');
    if (exportMarkdownBtn && exportChatMenu) {
        exportMarkdownBtn.addEventListener('click', () => {
            exportChatMenu.classList.add('hidden');
            exportCurrentChat('md');
        });
    }
    const exportJsonBtn = document.getElementById('exportJsonBtn');
    if (exportJsonBtn && exportChatMenu) {
        exportJsonBtn.addEventListener('click', () => {
            exportChatMenu.classList.add('hidden');
            exportCurrentChat('json');
        });
    }

    const clearChatBtn = document.getElementById('clearChatBtn');
    if (clearChatBtn) {
        clearChatBtn.addEventListener('click', async () => {
            const activeSession = getActiveSession();
            if (!activeSession || activeSession.messages.length <= 1) {
                await showAppModal({
                    title: "Chat Already Empty",
                    message: "There are no messages to clear in this workspace."
                });
                return;
            }

            const confirmed = await showAppModal({
                title: "Clear Chat Session?",
                message: "This will permanently remove all messages in the current workspace.",
                confirmText: "Clear Chat",
                isConfirm: true,
                isDanger: true
            });
            if (!confirmed) return;

            if (state.abortController) {
                state.abortController.abort();
                state.abortController = null;
            }

            activeSession.messages = [{ role: "system", content: "You are a helpful AI assistant." }];
            activeSession.title = "New Workspace";
            activeSession.updatedAt = Date.now();
            saveSessions();
        });
    }

    // Preference for the Python execution confirmation gate.
    const confirmToggle = document.getElementById('confirmExecToggle');
    if (confirmToggle) {
        const savedPref = localStorage.getItem(CONFIRM_EXEC_STORAGE_KEY);
        confirmToggle.checked = savedPref === null ? true : savedPref === 'true';
        confirmToggle.addEventListener('change', (e) => {
            localStorage.setItem(CONFIRM_EXEC_STORAGE_KEY, String(e.target.checked));
        });
    }

    initExecutionConfirmationGate();
}
