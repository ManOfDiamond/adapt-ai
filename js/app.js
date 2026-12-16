// Application entry point: wires the DOM together and owns app-shell UI
// (theme toggle, mobile navigation). Feature logic lives in focused modules.

import { state, loadSessions, THEME_STORAGE_KEY } from './state.js';
import { initTelemetryLiveGraphChart, initScanner } from './scanner.js';
import { renderSidebar, initChat } from './chat.js';

// ---------- Theme ----------

const MOON_ICON = '<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z"/>';
const SUN_ICON = '<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 3v1m0 16v1m9-9h-1M4 12H3m15.364 6.364l-.707-.707M6.343 6.343l-.707-.707m12.728 0l-.707.707M6.343 17.657l-.707.707M16 12a4 4 0 11-8 0 4 4 0 018 0z"/>';

function initTheme() {
    const stored = localStorage.getItem(THEME_STORAGE_KEY);
    const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    state.currentTheme = stored || (prefersDark ? 'dark' : 'light');
    applyTheme();
}

function applyTheme() {
    const html = document.documentElement;
    html.setAttribute('data-theme', state.currentTheme);

    const btn = document.getElementById('themeToggle');
    const icon = document.getElementById('themeIcon');
    if (btn) btn.setAttribute('aria-pressed', state.currentTheme === 'dark');
    if (icon) icon.innerHTML = state.currentTheme === 'dark' ? MOON_ICON : SUN_ICON;

    localStorage.setItem(THEME_STORAGE_KEY, state.currentTheme);
}

function toggleTheme() {
    state.currentTheme = state.currentTheme === 'dark' ? 'light' : 'dark';
    applyTheme();
}

// ---------- Mobile navigation ----------

function toggleMobileMenu() {
    const sidebar = document.getElementById('appSidebar');
    const backdrop = document.getElementById('mobileBackdrop');
    const btn = document.getElementById('mobileMenuBtn');
    if (!sidebar || !backdrop || !btn) return;

    if (sidebar.classList.contains('open')) {
        closeMobileMenu();
    } else {
        sidebar.classList.remove('hidden');
        sidebar.classList.add('open');
        backdrop.classList.add('open');
        btn.setAttribute('aria-expanded', 'true');
    }
}

function closeMobileMenu() {
    const sidebar = document.getElementById('appSidebar');
    const backdrop = document.getElementById('mobileBackdrop');
    const btn = document.getElementById('mobileMenuBtn');
    if (!sidebar || !backdrop || !btn) return;

    sidebar.classList.remove('open');
    backdrop.classList.remove('open');
    btn.setAttribute('aria-expanded', 'false');
    setTimeout(() => {
        if (!sidebar.classList.contains('open')) sidebar.classList.add('hidden');
    }, 300);
}

// ---------- Boot ----------

window.addEventListener('DOMContentLoaded', () => {
    initTelemetryLiveGraphChart();

    const slider = document.getElementById('slider-num_ctx');
    const label = document.getElementById('label-num_ctx');
    if (slider && label) {
        slider.oninput = (e) => { label.innerText = e.target.value; };
    }

    loadSessions();
    renderSidebar();

    initTheme();
    initScanner();
    initChat();

    const themeBtn = document.getElementById('themeToggle');
    const menuBtn = document.getElementById('mobileMenuBtn');
    const backdrop = document.getElementById('mobileBackdrop');
    if (themeBtn) themeBtn.addEventListener('click', toggleTheme);
    if (menuBtn) menuBtn.addEventListener('click', toggleMobileMenu);
    if (backdrop) backdrop.addEventListener('click', closeMobileMenu);
});
