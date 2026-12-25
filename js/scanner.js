// Hardware scan, live telemetry, and workspace launch.

import { streamBenchmark, getMetrics } from './api.js';
import { state } from './state.js';
import { populateModelDropdowns } from './models.js';
import { switchWorkspace, createNewWorkspace } from './chat.js';

export function log(message, colorClass = 'text-slate-400') {
    const logsContainer = document.getElementById('terminalLogs');
    if (!logsContainer) return;
    logsContainer.insertAdjacentHTML('beforeend', `<div><span class="text-slate-600 mr-2 opacity-50">></span><span class="${colorClass}">${message}</span></div>`);
    logsContainer.scrollTop = logsContainer.scrollHeight;
}

export function initTelemetryLiveGraphChart() {
    const canvas = document.getElementById('telemetryLiveGraphCanvas');
    if (!canvas || typeof Chart === 'undefined') return;
    const ctx = canvas.getContext('2d');
    state.telemetryHistoryChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: Array(15).fill(''),
            datasets: [
                { label: 'RAM', data: Array(15).fill(0), borderColor: '#94a3b8', borderWidth: 1.5, pointRadius: 0, tension: 0.3 },
                { label: 'VRAM', data: Array(15).fill(0), borderColor: '#22d3ee', borderWidth: 1.5, pointRadius: 0, tension: 0.3 }
            ]
        },
        options: {
            responsive: true, maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: { x: { display: false }, y: { grid: { color: 'rgba(255,255,255,0.05)' }, ticks: { color: '#475569', font: { size: 9 } } } }
        }
    });
}

const STEP_ICONS = { running: '…', done: '✓', failed: '✗', cancelled: '–' };

function setStepLine(line, status, message) {
    line.dataset.status = status;
    line.textContent = `${STEP_ICONS[status]} ${message}`;
}

// One line per step: it is added when the step starts and updated when it ends.
function createStepList() {
    const logs = document.getElementById('terminalLogs');
    let current = null;
    return {
        update({ status, message }) {
            if (status === 'running') {
                current = document.createElement('div');
                current.className = 'scan-step';
                logs.appendChild(current);
            }
            if (current) setStepLine(current, status, message);
            logs.scrollTop = logs.scrollHeight;
        },
        // Marks the step that was still running when the scan stopped.
        stop(status) {
            if (current?.dataset.status === 'running') {
                setStepLine(current, status, current.textContent.slice(2));
            }
        },
    };
}

function setScanning(isScanning) {
    document.getElementById('scanBtn').classList.toggle('hidden', isScanning);
    document.getElementById('cancelScanBtn').classList.toggle('hidden', !isScanning);
}

function setHeaderStatus(text) {
    document.getElementById('headerStatus').innerText = `Status: ${text}`;
}

function renderScanResult(data) {
    document.getElementById('resultsCard').classList.remove('dimmed');
    document.getElementById('sysRamLabel').innerText = `${data.memory.available_ram_gb} GB / ${data.memory.total_ram_gb} GB`;

    if (data.memory.has_gpu) {
        document.getElementById('vramContainer').classList.remove('hidden');
        document.getElementById('liveVramContainer').classList.remove('hidden');
        document.getElementById('vramLabel').innerText = `${data.memory.gpu_free_vram_gb} GB / ${data.memory.gpu_total_vram_gb} GB`;
    }

    const scoreContainer = document.getElementById('scoreContainer');
    scoreContainer.classList.remove('hidden');
    document.getElementById('scoreNumber').innerText = data.compatibility_score + "%";
    setTimeout(() => {
        const circle = document.getElementById('scoreCircle');
        circle.style.strokeDashoffset = 100 - data.compatibility_score;
    }, 100);

    populateModelDropdowns(data);
}

async function runScan() {
    if (state.scanAbortController) return;
    const controller = new AbortController();
    state.scanAbortController = controller;
    document.getElementById('terminalLogs').innerHTML = '';
    setScanning(true);
    setHeaderStatus('Scanning');

    const steps = createStepList();
    const result = await streamBenchmark(controller.signal, (event) => steps.update(event));

    state.scanAbortController = null;
    setScanning(false);
    if (result.ok) {
        renderScanResult(result.data);
        const { catalog, recommendation } = result.data;
        const model = catalog.find(m => m.id === recommendation);
        log("Scan complete.", "ai-accent");
        log(`Recommended model: ${model ? model.name : recommendation}`, "ai-accent");
        setHeaderStatus('Scan complete');
    } else if (result.aborted) {
        steps.stop('cancelled');
        log("Scan cancelled.", "text-amber-500");
        setHeaderStatus('Standby');
    } else {
        steps.stop('failed');
        log(result.error, "text-red-400");
        setHeaderStatus('Scan failed');
    }
}

export function initScanner() {
    document.getElementById('scanBtn')?.addEventListener('click', runScan);
    document.getElementById('cancelScanBtn')?.addEventListener('click', () => state.scanAbortController?.abort());

    const loadChatBtn = document.getElementById('loadChatBtn');
    if (loadChatBtn) loadChatBtn.addEventListener('click', launchWorkspace);
}

function launchWorkspace() {
    document.getElementById('profilerSection').classList.add('hidden');
    const chatSection = document.getElementById('chatSection');
    chatSection.classList.remove('hidden');
    chatSection.classList.add('flex');

    const sidebar = document.getElementById('appSidebar');
    sidebar.classList.remove('hidden');
    sidebar.classList.add('flex');

    const rightSidebar = document.getElementById('appRightSidebar');
    rightSidebar.classList.remove('hidden');
    rightSidebar.classList.add('flex');

    if (!state.currentSessionId) {
        if (state.chatSessions.length > 0) switchWorkspace(state.chatSessions[0].id);
        else createNewWorkspace();
    }

    // Avoid stacking intervals if the workspace is launched more than once.
    if (state.telemetryInterval) clearInterval(state.telemetryInterval);

    state.telemetryInterval = setInterval(async () => {
        const result = await getMetrics();
        if (!result.ok) return;
        const mem = result.data;

        document.getElementById('liveRam').innerText = mem.available_ram_gb + " GB";

        let vramUsed = 0;
        if (mem.has_gpu) {
            document.getElementById('liveVram').innerText = mem.gpu_free_vram_gb + " GB";
            vramUsed = mem.gpu_used_vram_gb;
        }

        if (state.telemetryHistoryChart) {
            state.telemetryHistoryChart.data.datasets[0].data.push(mem.used_ram_gb);
            state.telemetryHistoryChart.data.datasets[0].data.shift();
            state.telemetryHistoryChart.data.datasets[1].data.push(vramUsed);
            state.telemetryHistoryChart.data.datasets[1].data.shift();
            state.telemetryHistoryChart.update();
        }
    }, 2500);
}
