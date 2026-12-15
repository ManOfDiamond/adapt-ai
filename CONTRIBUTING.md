## Contributing to Adapt AI

Thank you for wanting to contribute! This is hardware-aware local AI assistant. Adapt AI profiles your machine's RAM/VRAM recommends a locally-runnable Ollama model based on what your hardware can actually handle, and gives you a full chat workspace: streaming responses,
file attachments, and in-browser Python execution.

## Code of Conduct

Be respectful, be patient with beginners, and keep discussion focused on the work. Harassment or personal attacks will get you removed from the project.

## Labels

Issues are tagged along three axes:

- **Difficulty:** `easy`, `medium`, or `hard`. Pick based on your comfort level, not just to grab something quick.
- **Type:** `enhancement`, `bug`, or `security`. A `security` label means it's a known, scoped piece of hardening work and safe to discuss and work on in the open, unlike an undisclosed vulnerability (see "Reporting bugs" below).
- **Program:** issues tagged `osdc-woc` are part of Winter of Code; issues with no such tag are open to anyone, any time, not tied to the program.

## Before you start

- Check the Issues tab for something labeled `easy` if you're new.
- If you want to work on something not yet filed, open an issue first describing the scope so a maintainer can weigh in before you invest time.
- A few starter issues if you're looking for where to begin:
  - `[chore] Remove main.exe and add CMake build system & .gitignore` [#1]
  - `[feature] Port Tennis and Volleyball modules to the Sport interface` [#2]
  - `[feature] Add keyboard shortcuts and responsive dark/light UI` [#3]

## Prerequisites

- Python 3.10+
- [Ollama](https://ollama.com) installed and running locally
- `pip install -r requirements.txt` to install dependencies

## Local setup

**Fork** this repository to your own GitHub account (the "Fork" button, top right of the repo page). You don't have push access to `ManOfDiamond/adapt-ai` directly, so all work happens on your fork.
Clone **your fork**, not the original:

```bash
git clone https://github.com/<your-username>/adapt-ai
cd adapt-ai

# optional but recommended: track the original repo as "upstream" so you can pull in new changes later
git remote add upstream https://github.com/ManOfDiamond/adapt-ai
```

Build and run:

**LINUX**

1. Create and activate a virtual environment first:
   ```bash
   python -m venv venv && source venv/bin/activate
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Install [Ollama](https://ollama.com).
4. Start:
   ```bash
   python app.py
   ```
   This runs on `http://0.0.0.0:8000` by default. If Ollama is not already
   running, the app will start it automatically and shut it down when the
   server exits.
5. `index.html` opens automatically in your default browser after startup.

**WINDOWS**

1. Create and activate a virtual environment first (Use Windows Powershell):
   ```bash
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   ```
   If you're in PowerShell and .\venv\Scripts\Activate.ps1 gets blocked by script execution policy, run this first:
   ```bash
    Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
   ```

2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Install [Ollama](https://ollama.com).
4. Start:
   ```bash
   python app.py
   ```
   This runs on `http://0.0.0.0:8000` by default. If Ollama is not already
   running, the app will start it automatically and shut it down when the
   server exits.
5. `index.html` opens automatically in your default browser after startup.

**MACOS**

1. Create and activate a virtual environment first:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Install [Ollama](https://ollama.com).
4. Start:
   ```bash
   python3 app.py
   ```
   This runs on `http://0.0.0.0:8000` by default. If Ollama is not already
   running, the app will start it automatically and shut it down when the
   server exits.
5. `index.html` opens automatically in your default browser after startup.



This opens a browser automatically at `http://localhost:8080`. If a CMake build has landed by the time you read this, prefer that, check `README.md` for the current instructions.

## Winter of Code contributors

This project participates in **Winter of Code** by **OSDC**. A few extra rules apply if you're contributing under that program:

- You must claim an issue on [woc.osdc.dev](https://woc.osdc.dev) before you start working on it. A claim made only in a GitHub comment doesn't count.
- Wait for your claim to be approved by a mentor before you begin; starting work before approval risks it being rejected or given to someone else.
- Every PR must mention **"Fixes #x"** (with the real issue number) in its description, so it links correctly and closes the issue automatically on merge.