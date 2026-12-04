"""Lightweight Laptop Agent (<40 MB RAM) connecting local Windows tools to Sakhi Cloud.

Connects to wss://<SAKHI_CLOUD_URL>/ws/laptop so the cloud backend can execute
Windows actions (open_folder, open_url, manage_windows_app, run_command_prompt,
inspect_screen) and receive live psutil telemetry for the JARVIS HUD.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

import psutil
import websockets

from config import load_config
from tools_pc import PCToolkit, ToolRegistry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("laptop-agent")


def _resolve_cloud_ws_url() -> str:
    url = os.getenv("SAKHI_CLOUD_URL", "").strip()
    if not url:
        cfg_file = Path(__file__).resolve().parent / "cloud_config.json"
        if cfg_file.exists():
            try:
                url = str(json.loads(cfg_file.read_text(encoding="utf-8")).get("cloud_url", "")).strip()
            except Exception:
                pass
    if not url:
        return "ws://127.0.0.1:8765/ws/laptop"
    url = url.rstrip("/")
    if url.startswith("https://"):
        url = "wss://" + url[len("https://") :]
    elif url.startswith("http://"):
        url = "ws://" + url[len("http://") :]
    elif not url.startswith(("ws://", "wss://")):
        url = "wss://" + url
    return f"{url}/ws/laptop"


async def run_agent() -> None:
    cfg = load_config()
    registry = ToolRegistry()
    pc_tools = PCToolkit(cfg.pc_tools, cfg.llm)
    pc_tools.register_into(registry)

    ws_url = _resolve_cloud_ws_url()
    token = os.getenv("BRIDGE_AUTH_TOKEN", cfg.phone_bridge.auth_token)
    headers = {"X-Bridge-Token": token} if token else {}

    while True:
        try:
            logger.info("Connecting laptop agent to %s ...", ws_url)
            async with websockets.connect(ws_url, additional_headers=headers, ping_interval=20, ping_timeout=20) as ws:
                logger.info("Laptop agent connected to Sakhi Cloud.")

                async def _telemetry() -> None:
                    prev_net = psutil.net_io_counters()
                    prev_t = time.monotonic()
                    while True:
                        await asyncio.sleep(2.0)
                        cpu = psutil.cpu_percent(interval=None)
                        vm = psutil.virtual_memory()
                        now_t = time.monotonic()
                        dt = max(0.5, now_t - prev_t)
                        cur_net = psutil.net_io_counters()
                        net_in_kb = (cur_net.bytes_recv - prev_net.bytes_recv) / 1024.0 / dt
                        net_out_kb = (cur_net.bytes_sent - prev_net.bytes_sent) / 1024.0 / dt
                        prev_net, prev_t = cur_net, now_t
                        disks = []
                        for drive in ("C:\\", "D:\\"):
                            try:
                                du = psutil.disk_usage(drive)
                                disks.append({
                                    "drive": drive[0],
                                    "percent": round(du.percent, 1),
                                    "used_gb": round(du.used / (1024**3), 1),
                                    "free_gb": round(du.free / (1024**3), 1),
                                })
                            except Exception:
                                pass
                        bat = psutil.sensors_battery()
                        gpu_temp_c = None
                        nvidia_smi = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
                        try:
                            out = subprocess.check_output(
                                [nvidia_smi, "--query-gpu=temperature.gpu", "--format=csv,noheader"],
                                timeout=3.0,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                text=True,
                            ).strip()
                            if out:
                                gpu_temp_c = int(float(out.splitlines()[0].strip()))
                        except Exception:
                            pass

                        cpu_temp_c = None
                        try:
                            ps_cmd = (
                                "$t = Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature "
                                "-ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty CurrentTemperature; "
                                "if ($t) { [math]::Round(($t / 10.0) - 273.15, 1) }"
                            )
                            tout = subprocess.check_output(
                                ["powershell", "-NoProfile", "-Command", ps_cmd],
                                timeout=3.0,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                text=True,
                            ).strip()
                            if tout:
                                cpu_temp_c = float(tout.splitlines()[0].strip())
                        except Exception:
                            pass

                        await ws.send(
                            json.dumps(
                                {
                                    "type": "telemetry",
                                    "cpu_pct": round(cpu, 1),
                                    "cpu_temp_c": cpu_temp_c,
                                    "ram_pct": round(vm.percent, 1),
                                    "ram_used_gb": round(vm.used / (1024**3), 1),
                                    "ram_total_gb": round(vm.total / (1024**3), 1),
                                    "disks": disks,
                                    "battery": {"percent": round(bat.percent), "plugged": bool(bat.power_plugged)} if bat else {"percent": 100, "plugged": True},
                                    "gpu_temp_c": gpu_temp_c,
                                    "net_in_kb": round(net_in_kb, 1),
                                    "net_out_kb": round(net_out_kb, 1),
                                }
                            )
                        )

                tel_task = asyncio.create_task(_telemetry())
                try:
                    async for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("type") == "tool_call":
                            req_id = msg.get("request_id", "")
                            res = await registry.execute(msg["name"], msg.get("args", {}))
                            await ws.send(json.dumps({"type": "tool_result", "request_id": req_id, "result": res}))
                finally:
                    tel_task.cancel()
        except Exception as exc:
            logger.warning("Laptop agent disconnected (%s). Retrying in 5s...", exc)
            await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(run_agent())
    except KeyboardInterrupt:
        pass
