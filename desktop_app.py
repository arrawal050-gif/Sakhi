"""Sakhi — Independent Native Windows Desktop Application (WebView2).

Runs completely standalone (no Chrome/Edge browser window), with its own
taskbar icon, dark splash screen while models boot, and clean shutdown.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import webview

PROJECT_DIR = (
    Path(r"D:\My Stuff\ai\CompanionAssistant")
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
VOICEBOX_DIR = Path(r"D:\My Stuff\ai\voicebox")
HEALTH_URL = "http://127.0.0.1:8765/health"
VOICEBOX_HEALTH_URL = "http://127.0.0.1:17493/health"
APP_URL = "http://127.0.0.1:8765"


def _get_cloud_url() -> str:
    url = os.getenv("SAKHI_CLOUD_URL", "").strip()
    if not url:
        cfg_path = PROJECT_DIR / "cloud_config.json"
        if cfg_path.exists():
            try:
                url = str(json.loads(cfg_path.read_text(encoding="utf-8")).get("cloud_url", "")).strip()
            except Exception:
                pass
    return url.rstrip("/")

_SPLASH_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
  html, body {
    margin: 0; height: 100%; background: #0b0b0e; color: #f3f4f6;
    font-family: "Segoe UI", system-ui, sans-serif;
    display: grid; place-items: center; user-select: none;
  }
  .wrap { text-align: center; }
  .ring {
    width: 72px; height: 72px; margin: 0 auto 20px;
    border-radius: 50%;
    border: 3px solid rgba(139, 92, 246, 0.25);
    border-top-color: #00e5ff;
    animation: spin 1s linear infinite;
  }
  h1 {
    margin: 0; font-size: 28px; font-weight: 700;
    background: linear-gradient(90deg, #60a5fa, #c084fc);
    -webkit-background-clip: text; background-clip: text; color: transparent;
  }
  p { margin: 8px 0 0; font-size: 13px; color: #9ca3af; }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
  <div class="wrap">
    <div class="ring"></div>
    <h1>Sakhi</h1>
    <p id="msg">Starting local AI services...</p>
  </div>
</body>
</html>"""


def _is_alive(url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _is_cloud_reachable(cloud_url: str) -> bool:
    """Return True if internet is up and the Sakhi Cloud /health endpoint responds OK."""
    try:
        with urllib.request.urlopen(f"{cloud_url}/health", timeout=4.0) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("status") == "ok"
    except Exception:
        return False


def _start_voicebox_if_needed() -> None:
    vb_py = VOICEBOX_DIR / "backend" / "venv" / "Scripts" / "pythonw.exe"
    if not vb_py.exists():
        vb_py = VOICEBOX_DIR / "backend" / "venv" / "Scripts" / "python.exe"
    if not vb_py.exists() or _is_alive(VOICEBOX_HEALTH_URL):
        return

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [str(vb_py), "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "17493"],
        cwd=str(VOICEBOX_DIR),
        creationflags=creationflags,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def main() -> int:
    spawned_backend: subprocess.Popen[bytes] | None = None

    def _boot_and_navigate(win: webview.Window) -> None:
        nonlocal spawned_backend
        cloud_url = _get_cloud_url()

        pythonw = PROJECT_DIR / ".venv" / "Scripts" / "pythonw.exe"
        if not pythonw.exists():
            pythonw = PROJECT_DIR / ".venv" / "Scripts" / "python.exe"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        if cloud_url and _is_cloud_reachable(cloud_url):
            # Cloud mode (<40 MB RAM): internet & cloud link are healthy
            agent_py = str(PROJECT_DIR / "laptop_agent.py")
            spawned_backend = subprocess.Popen(
                [str(pythonw), agent_py],
                cwd=str(PROJECT_DIR),
                creationflags=creationflags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            win.load_url(cloud_url)
        else:
            # Offline / cloud unreachable fallback: start local backend & local LLM model
            _start_voicebox_if_needed()

            if not _is_alive(HEALTH_URL):
                main_py = str(PROJECT_DIR / "main.py")

                env = os.environ.copy()
                env.setdefault("HF_HOME", r"D:\My Stuff\ai\caches\huggingface")
                env.setdefault("TORCH_HOME", r"D:\My Stuff\ai\caches\torch")
                env.setdefault("PIP_CACHE_DIR", r"D:\My Stuff\ai\caches\pip")
                env.setdefault("OLLAMA_MODELS", r"D:\My Stuff\ai\caches\ollama")
                env.setdefault("HF_HUB_DISABLE_XET", "1")
                env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

                spawned_backend = subprocess.Popen(
                    [str(pythonw), main_py, "--no-mic"],
                    cwd=str(PROJECT_DIR),
                    env=env,
                    creationflags=creationflags,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

                for _ in range(90):
                    if _is_alive(HEALTH_URL):
                        break
                    time.sleep(0.5)

            win.load_url(APP_URL)

    def _on_closed() -> None:
        if spawned_backend is not None and spawned_backend.poll() is None:
            try:
                spawned_backend.terminate()
                spawned_backend.wait(timeout=3.0)
            except Exception:
                try:
                    spawned_backend.kill()
                except Exception:
                    pass

    window = webview.create_window(
        title="Sakhi — Personal AI Companion",
        html=_SPLASH_HTML,
        width=1180,
        height=760,
        min_size=(820, 580),
        background_color="#0b0b0e",
    )
    window.events.closed += _on_closed

    threading.Thread(target=_boot_and_navigate, args=(window,), daemon=True, name="sakhi-boot").start()
    webview.start(private_mode=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
