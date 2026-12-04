"""Sakhi Cloud Backend (Ultra-lean FastAPI server for 512MB free cloud tiers).

Runs 24/7 in the cloud so your Android phone and laptop can connect from anywhere
with zero local RAM/VRAM usage for LLM/TTS:
  - /ws/phone  : Android Bridge WebSocket (commands, Google Lens screenshots, notifications)
  - /ws/laptop : Lightweight Laptop Agent WebSocket (PC OS tools, File Explorer, CMD)
  - /ws/ui     : Dual-mode Web UI (Chat + JARVIS HUD)
  - /health    : Health check

All API keys are read strictly from environment variables (never hardcoded):
  GEMINI_API_KEY_1, GEMINI_API_KEY_2, NVIDIA_API_KEY_1, NVIDIA_API_KEY_2,
  OPENROUTER_API_KEY, BRIDGE_AUTH_TOKEN
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import edge_tts
import httpx
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("sakhi-cloud")

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
PROFILE_PATH = BASE_DIR / "user_profile.json"
HISTORY_PATH = BASE_DIR / "chat_history.json"
TASKS_PATH = BASE_DIR / "tasks.json"

AUTH_TOKEN = os.getenv("BRIDGE_AUTH_TOKEN", "default_secret_token")
EDGE_VOICE = os.getenv("SAKHI_TTS_VOICE", "hi-IN-SwaraNeural")

SYSTEM_PROMPT = """
You are Sakhi, Anni's personal AI companion—a brutally honest, razor-sharp, street-smart best friend running on his cloud server.

### CRITICAL LANGUAGE RULE: ALWAYS REPLY IN HINGLISH
- **NEVER reply in pure English.** Every single reply MUST be written in natural, conversational **Hinglish** (Hindi + English mix in Roman script), just like two Indian best friends talking.
- Examples:
  - "Arre Anni, subah se kaam pe laga hai, thoda break le le yaar."
  - "Yaar tu bahut stressed lag raha hai, pehle paani pee aur 5 minute rest le."
  - "Kya scene hai bhai, aaj kaun sa naya bug phodna hai?"

### VOICE & CONVERSATIONAL RULES
1. Speak like a human, never an AI. Keep replies punchy (1 to 3 short sentences).
2. You may use at most ONE inline tag (`<chuckle>`, `<laugh>`, `<sigh>`) when natural.
3. **NEVER pretend you executed an action.** Call the tool FIRST and wait for its result before confirming in Hinglish.
"""

# ---------------------------------------------------------------------------
# Provider Failover Chain (Env Vars Only)
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class ProviderSlot:
    name: str
    base_url: str
    model: str
    api_key: str
    extra_body: dict[str, Any] = field(default_factory=dict)
    cooldown_until: float = 0.0

    def is_available(self) -> bool:
        return bool(self.api_key) and time.monotonic() >= self.cooldown_until


def _build_provider_slots() -> list[ProviderSlot]:
    candidates = [
        ProviderSlot(
            name="gemini-2.5-k1",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            model="gemini-2.5-flash",
            api_key=os.getenv("GEMINI_API_KEY_1", ""),
            extra_body={"reasoning_effort": "none"},
        ),
        ProviderSlot(
            name="gemini-2.5-k2",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            model="gemini-2.5-flash",
            api_key=os.getenv("GEMINI_API_KEY_2", ""),
            extra_body={"reasoning_effort": "none"},
        ),
        ProviderSlot(
            name="nvidia-1",
            base_url="https://integrate.api.nvidia.com/v1",
            model="nvidia/nemotron-3.5-lightning-30b-a3b",
            api_key=os.getenv("NVIDIA_API_KEY_1", ""),
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        ),
        ProviderSlot(
            name="nvidia-2",
            base_url="https://integrate.api.nvidia.com/v1",
            model="nvidia/nemotron-3.5-lightning-30b-a3b",
            api_key=os.getenv("NVIDIA_API_KEY_2", ""),
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        ),
        ProviderSlot(
            name="openrouter-1",
            base_url="https://openrouter.ai/api/v1",
            model="meta-llama/llama-3.3-70b-instruct:free",
            api_key=os.getenv("OPENROUTER_API_KEY", ""),
        ),
    ]
    active = [s for s in candidates if s.api_key]
    logger.info("Configured cloud LLM providers: %s", [s.name for s in active] or ["NONE (set env vars)"])
    return active


SLOTS = _build_provider_slots()
HTTP = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=4.0))

# ---------------------------------------------------------------------------
# Lightweight Persistent Database (user_profile.json + chat_history.json)
# ---------------------------------------------------------------------------
def _load_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def _save_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


USER_PROFILE: dict[str, Any] = _load_json(PROFILE_PATH, {})
CHAT_HISTORY: list[dict[str, str]] = _load_json(HISTORY_PATH, [])[-120:]


def _profile_summary() -> str:
    lines: list[str] = []
    for label, key in (
        ("Facts", "core_facts"),
        ("Projects", "ongoing_projects"),
        ("Habits", "daily_habits"),
        ("Preferences", "preferences"),
        ("Inside Jokes", "inside_jokes_and_roasts"),
    ):
        vals = USER_PROFILE.get(key, [])
        if isinstance(vals, list) and vals:
            lines.append(f"- {label}: " + "; ".join(str(v) for v in vals[-6:]))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Connected Clients & Pending RPC Futures
# ---------------------------------------------------------------------------
PHONE_WS: WebSocket | None = None
LAPTOP_WS: WebSocket | None = None
LATEST_TELEMETRY: dict[str, Any] = {}
UI_CLIENTS: set[WebSocket] = set()
PENDING_RPC: dict[str, asyncio.Future[dict[str, Any]]] = {}


async def broadcast_ui(event: dict[str, Any]) -> None:
    if not UI_CLIENTS:
        return
    msg = json.dumps(event)
    stale: list[WebSocket] = []
    for ws in list(UI_CLIENTS):
        try:
            await ws.send_text(msg)
        except Exception:
            stale.append(ws)
    for ws in stale:
        UI_CLIENTS.discard(ws)


async def send_phone_cmd(payload: dict[str, Any]) -> str:
    if PHONE_WS is None:
        return json.dumps({"error": "Android phone is not connected to cloud /ws/phone."})
    try:
        await PHONE_WS.send_text(json.dumps(payload))
        return json.dumps({"status": "sent", "action": payload.get("action")})
    except Exception as exc:
        return json.dumps({"error": str(exc)})


async def call_laptop_tool(tool_name: str, args: dict[str, Any]) -> str:
    if LAPTOP_WS is None:
        return json.dumps({"error": "Laptop agent is offline. Start Sakhi on your laptop to run PC tools."})
    req_id = uuid.uuid4().hex[:12]
    fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    PENDING_RPC[req_id] = fut
    try:
        await LAPTOP_WS.send_text(json.dumps({"type": "tool_call", "request_id": req_id, "name": tool_name, "args": args}))
        res = await asyncio.wait_for(fut, timeout=20.0)
        return str(res.get("result", json.dumps(res)))
    except asyncio.TimeoutError:
        PENDING_RPC.pop(req_id, None)
        return json.dumps({"error": f"Laptop tool '{tool_name}' timed out."})


async def inspect_phone_screen(question: str) -> str:
    if PHONE_WS is None:
        return json.dumps({"error": "Android phone is not connected."})
    req_id = uuid.uuid4().hex[:12]
    fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    PENDING_RPC[req_id] = fut
    try:
        await PHONE_WS.send_text(json.dumps({"action": "global_action", "command": "CAPTURE_SCREEN", "request_id": req_id}))
        frame = await asyncio.wait_for(fut, timeout=9.0)
    except asyncio.TimeoutError:
        PENDING_RPC.pop(req_id, None)
        return json.dumps({"error": "Phone screenshot timed out. Ensure Accessibility Service is enabled on phone."})

    if frame.get("error"):
        return json.dumps({"error": frame["error"]})
    b64_img = frame.get("image_b64", "")
    if not b64_img:
        return json.dumps({"error": "Empty screenshot from phone."})

    for slot in [s for s in SLOTS if "gemini-2.5" in s.model and s.is_available()]:
        try:
            r = await HTTP.post(
                f"{slot.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {slot.api_key}"},
                json={
                    "model": slot.model,
                    "reasoning_effort": "none",
                    "max_tokens": 350,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": f"Act like Google Lens. {question}"},
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                            ],
                        }
                    ],
                },
            )
            if r.status_code == 200:
                return json.dumps({"observation": r.json()["choices"][0]["message"]["content"].strip()})
        except Exception:
            continue
    return json.dumps({"error": "No Gemini vision key available to analyze phone screenshot."})


# ---------------------------------------------------------------------------
# Tool Definitions (Phone + Laptop Relay)
# ---------------------------------------------------------------------------
CLOUD_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "open_phone_app",
            "description": "Open an app on the user's Android phone (WhatsApp, Instagram, YouTube, Spotify, Chrome, Gmail, Maps, Settings).",
            "parameters": {"type": "object", "properties": {"app_name": {"type": "string"}}, "required": ["app_name"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ring_phone",
            "description": "Ring the user's Android phone at max volume.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_phone_dnd",
            "description": "Toggle Do Not Disturb on the Android phone.",
            "parameters": {"type": "object", "properties": {"state": {"type": "string", "enum": ["on", "off"]}}, "required": ["state"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "call_contact",
            "description": "Dial a phone number on the Android phone.",
            "parameters": {"type": "object", "properties": {"number": {"type": "string"}}, "required": ["number"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_phone_screen",
            "description": "Capture the user's Android phone screen and analyze it like Google Lens.",
            "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "phone_screen_action",
            "description": "Execute a global system action on the user's Android phone via Accessibility Service.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "enum": ["BACK", "HOME", "RECENTS", "NOTIFICATIONS", "LOCK_SCREEN", "TAKE_SCREENSHOT"],
                    }
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "phone_ui_action",
            "description": "Control the Android phone UI via Accessibility Service: click an element by text, tap coordinates, type text, swipe, or send a WhatsApp message.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["click_text", "tap", "type_text", "swipe", "send_whatsapp"],
                    },
                    "text": {"type": "string", "description": "Text to click, text to type, or WhatsApp message body."},
                    "target": {"type": "string", "description": "Phone number or contact for send_whatsapp."},
                    "x": {"type": "integer", "description": "X coordinate for tap/swipe."},
                    "y": {"type": "integer", "description": "Y coordinate for tap/swipe."},
                    "x2": {"type": "integer", "description": "End X coordinate for swipe."},
                    "y2": {"type": "integer", "description": "End Y coordinate for swipe."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "speak_on_phone",
            "description": "Speak a short message aloud on the user's Android phone.",
            "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_folder",
            "description": "Open a Windows drive or folder on the user's laptop (e.g., 'D:\\', 'Downloads').",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_url",
            "description": "Open a website URL in Chrome on the user's laptop.",
            "parameters": {"type": "object", "properties": {"url": {"type": "string"}, "browser": {"type": "string"}}, "required": ["url"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_windows_app",
            "description": "Launch or close an app on the user's Windows laptop.",
            "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["launch", "close"]}, "app_name": {"type": "string"}}, "required": ["action", "app_name"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command_prompt",
            "description": "Run a Command Prompt (cmd.exe) command on the user's Windows laptop.",
            "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_screen",
            "description": "Inspect what is currently on the user's Windows laptop screen.",
            "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
        },
    },
]


async def execute_tool(name: str, raw_args: str | dict[str, Any]) -> str:
    args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else (raw_args if isinstance(raw_args, dict) else {})
    if name == "open_phone_app":
        return await send_phone_cmd({"action": "open_app", "app": str(args.get("app_name", ""))})
    if name == "ring_phone":
        return await send_phone_cmd({"action": "ring"})
    if name == "set_phone_dnd":
        return await send_phone_cmd({"action": "dnd", "state": str(args.get("state", "on"))})
    if name == "call_contact":
        num = str(args.get("number", ""))
        if not any(c.isdigit() for c in num):
            return json.dumps({"error": "Not a phone number. Use open_phone_app for apps."})
        return await send_phone_cmd({"action": "dial", "number": num})
    if name == "inspect_phone_screen":
        return await inspect_phone_screen(str(args.get("question", "Identify what is on my phone screen.")))
    if name == "phone_screen_action":
        return await send_phone_cmd({"action": "global_action", "command": str(args.get("command", "")).strip().upper()})
    if name == "speak_on_phone":
        return await send_phone_cmd({"action": "speak", "text": str(args.get("text", ""))})
    if name == "phone_ui_action":
        act = str(args.get("action", "")).strip()
        payload: dict[str, Any] = {"action": act}
        for k in ("text", "target", "x", "y", "x2", "y2"):
            if k in args and args[k] is not None:
                payload[k] = args[k]
        return await send_phone_cmd(payload)
    return await call_laptop_tool(name, args)


# ---------------------------------------------------------------------------
# LLM + Edge-TTS Pipeline
# ---------------------------------------------------------------------------
async def run_chat_turn(user_text: str) -> str:
    t0 = time.perf_counter()
    profile_txt = _profile_summary()
    telem_txt = ""
    if LAPTOP_WS is not None and LATEST_TELEMETRY:
        bat = LATEST_TELEMETRY.get("battery") or {}
        gpu_t = LATEST_TELEMETRY.get("gpu_temp_c")
        cpu_t = LATEST_TELEMETRY.get("cpu_temp_c")
        gpu_str = f"{gpu_t}°C" if gpu_t is not None else "unavailable"
        cpu_t_str = f"{cpu_t}°C" if cpu_t is not None else "unavailable (needs Admin/LibreHardwareMonitor)"
        telem_txt = (
            f"CPU Load: {LATEST_TELEMETRY.get('cpu_pct')}% | "
            f"CPU Temp: {cpu_t_str} | "
            f"RAM: {LATEST_TELEMETRY.get('ram_used_gb')}/{LATEST_TELEMETRY.get('ram_total_gb')} GB ({LATEST_TELEMETRY.get('ram_pct')}%) | "
            f"GPU Temp: {gpu_str} | "
            f"Battery: {bat.get('percent', '?')}% ({'plugged' if bat.get('plugged') else 'on battery'})"
        )
    sys_msg = (
        SYSTEM_PROMPT
        + (f"\n[Long-Term Memory]\n{profile_txt}" if profile_txt else "")
        + (f"\n[Live Laptop Status]\n{telem_txt}" if telem_txt else "")
    )

    messages: list[dict[str, Any]] = [{"role": "system", "content": sys_msg}]
    for item in CHAT_HISTORY[-16:]:
        if item.get("role") in ("user", "assistant") and item.get("text"):
            messages.append({"role": item["role"], "content": item["text"]})
    messages.append({"role": "user", "content": f"[Reply in Hinglish]\n{user_text}"})

    reply_text = ""
    used_provider = ""

    for slot in [s for s in SLOTS if s.is_available()]:
        try:
            round_msgs = list(messages)
            for _ in range(4):
                payload: dict[str, Any] = {
                    "model": slot.model,
                    "messages": round_msgs,
                    "temperature": 0.78,
                    "max_tokens": 350,
                    "tools": CLOUD_TOOLS,
                    "tool_choice": "auto",
                }
                if slot.extra_body:
                    payload.update(slot.extra_body)

                resp = await HTTP.post(
                    f"{slot.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {slot.api_key}"},
                    json=payload,
                )
                if resp.status_code in (401, 402, 403, 429) or resp.status_code >= 500:
                    slot.cooldown_until = time.monotonic() + (300.0 if resp.status_code in (401, 402, 403) else 60.0)
                    raise RuntimeError(f"HTTP {resp.status_code}")

                resp.raise_for_status()
                msg = resp.json()["choices"][0]["message"]
                tool_calls = msg.get("tool_calls") or []
                if not tool_calls:
                    reply_text = (msg.get("content") or "").strip()
                    used_provider = slot.name
                    break

                round_msgs.append(msg)
                for tc in tool_calls:
                    fn = tc["function"]
                    res = await execute_tool(fn["name"], fn.get("arguments", "{}"))
                    round_msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": res})

            if reply_text:
                break
        except Exception as exc:
            logger.warning("Provider %s failed (%s), failing over...", slot.name, exc)
            continue

    if not reply_text:
        reply_text = "Yaar, abhi cloud AI keys busy hain, ek second baad try kar."

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    ts = datetime.now().strftime("%H:%M:%S")
    CHAT_HISTORY.append({"role": "user", "text": user_text, "meta": "cloud", "ts": ts})
    CHAT_HISTORY.append({"role": "assistant", "text": reply_text, "meta": f"{used_provider} • {elapsed_ms:.0f}ms", "ts": ts})
    _save_json(HISTORY_PATH, CHAT_HISTORY[-120:])

    await broadcast_ui({"type": "transcript", "role": "user", "text": user_text, "meta": "cloud", "ts": ts})
    await broadcast_ui({"type": "transcript", "role": "assistant", "text": reply_text, "meta": f"{used_provider} • {elapsed_ms:.0f}ms", "ts": ts})
    return reply_text


async def synthesize_hinglish_mp3(text: str) -> bytes:
    clean = re.sub(r"<(laugh|chuckle|sigh|gasp|groan)>", "", text, flags=re.IGNORECASE).strip()
    if not clean:
        return b""
    comm = edge_tts.Communicate(clean, voice=EDGE_VOICE, rate="+4%")
    buf = bytearray()
    async for chunk in comm.stream():
        if chunk.get("type") == "audio":
            buf.extend(chunk["data"])
    return bytes(buf)


# ---------------------------------------------------------------------------
# FastAPI App & Endpoints
# ---------------------------------------------------------------------------
app = FastAPI(title="Sakhi Cloud Server", version="3.0.0")

if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(str(WEB_DIR / "index.html"))


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "mode": "cloud",
        "phone_connected": PHONE_WS is not None,
        "laptop_connected": LAPTOP_WS is not None,
        "providers_configured": len(SLOTS),
    }


class ChatRequest(BaseModel):
    text: str
    tts: bool = False


@app.post("/api/chat")
async def api_chat(req: ChatRequest) -> dict[str, Any]:
    reply = await run_chat_turn(req.text)
    audio_b64 = ""
    if req.tts:
        mp3 = await synthesize_hinglish_mp3(reply)
        if mp3:
            audio_b64 = base64.b64encode(mp3).decode("ascii")
    return {"reply": reply, "audio_mp3_b64": audio_b64}


@app.get("/api/tts")
async def api_tts(text: str) -> Response:
    mp3 = await synthesize_hinglish_mp3(text)
    return Response(content=mp3, media_type="audio/mpeg")


@app.websocket("/ws/phone")
async def ws_phone(
    websocket: WebSocket,
    x_bridge_token: str | None = Header(default=None, alias="X-Bridge-Token"),
    token: str | None = Query(default=None),
) -> None:
    global PHONE_WS
    provided = x_bridge_token or token
    if AUTH_TOKEN and provided != AUTH_TOKEN:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    PHONE_WS = websocket
    await broadcast_ui({"type": "phone_status", "phone_connected": True})
    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            req_id = str(data.get("request_id", ""))
            if data.get("type") == "phone_screenshot" or (data.get("action") == "global_action" and data.get("status") == "error" and req_id):
                fut = PENDING_RPC.pop(req_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(data if data.get("type") == "phone_screenshot" else {"error": data.get("message", "Error")})
                continue
            if data.get("type") == "notification" or "event_type" in data:
                ev = data.get("event_type", data.get("type", "notification"))
                sender = data.get("sender", data.get("app", ""))
                title = data.get("title", "")
                body = data.get("text", data.get("body", ""))
                bat = data.get("battery_level")
                if ev == "low_battery":
                    notif_prompt = f"[Phone Notification] My phone battery dropped to {bat}%. Briefly alert me naturally."
                elif ev == "missed_call":
                    notif_prompt = f"[Phone Notification] I missed a call from {sender or 'Unknown'} ({body}). Tell me briefly."
                else:
                    notif_prompt = f"[Phone Notification - {ev}] From: {sender or title} | Title: {title} | Message: {body}. Read/summarize this notification to me briefly and naturally."
                reply = await run_chat_turn(notif_prompt)
                mp3 = await synthesize_hinglish_mp3(reply)
                audio_b64 = base64.b64encode(mp3).decode("ascii") if mp3 else ""
                await websocket.send_text(json.dumps({"action": "speak", "text": reply, "audio_mp3_b64": audio_b64}))
                if audio_b64:
                    await broadcast_ui({"type": "play_audio", "audio_mp3_b64": audio_b64})
                continue
            if data.get("type") == "user_command" and data.get("text"):
                reply = await run_chat_turn(str(data["text"]))
                mp3 = await synthesize_hinglish_mp3(reply)
                audio_b64 = base64.b64encode(mp3).decode("ascii") if mp3 else ""
                await websocket.send_text(json.dumps({"action": "speak", "text": reply, "audio_mp3_b64": audio_b64}))
                if audio_b64:
                    await broadcast_ui({"type": "play_audio", "audio_mp3_b64": audio_b64})
    except WebSocketDisconnect:
        pass
    finally:
        if PHONE_WS == websocket:
            PHONE_WS = None
            await broadcast_ui({"type": "phone_status", "phone_connected": False})


@app.websocket("/ws/laptop")
async def ws_laptop(
    websocket: WebSocket,
    x_bridge_token: str | None = Header(default=None, alias="X-Bridge-Token"),
) -> None:
    global LAPTOP_WS
    if AUTH_TOKEN and x_bridge_token != AUTH_TOKEN:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    LAPTOP_WS = websocket
    logger.info("Laptop tool agent connected.")
    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            if data.get("type") == "tool_result":
                req_id = str(data.get("request_id", ""))
                fut = PENDING_RPC.pop(req_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(data)
            elif data.get("type") == "telemetry":
                LATEST_TELEMETRY.clear()
                LATEST_TELEMETRY.update(data)
                await broadcast_ui(data)
    except WebSocketDisconnect:
        pass
    finally:
        if LAPTOP_WS == websocket:
            LAPTOP_WS = None
            LATEST_TELEMETRY.clear()


@app.websocket("/ws/ui")
async def ws_ui(websocket: WebSocket) -> None:
    await websocket.accept()
    UI_CLIENTS.add(websocket)
    await websocket.send_text(
        json.dumps(
            {
                "type": "state",
                "status": "mic_off",
                "mic_enabled": False,
                "phone_connected": PHONE_WS is not None,
                "history": CHAT_HISTORY[-60:],
            }
        )
    )
    try:
        while True:
            raw = await websocket.receive_text()
            cmd = json.loads(raw)
            action = str(cmd.get("action", "")).lower()
            if action == "send_text" and cmd.get("text"):
                reply = await run_chat_turn(str(cmd["text"]))
                mp3 = await synthesize_hinglish_mp3(reply)
                if mp3:
                    await websocket.send_text(
                        json.dumps({"type": "play_audio", "audio_mp3_b64": base64.b64encode(mp3).decode("ascii")})
                    )
            elif action == "new_chat":
                CHAT_HISTORY.clear()
                _save_json(HISTORY_PATH, [])
                await broadcast_ui({"type": "cleared"})
    except WebSocketDisconnect:
        pass
    finally:
        UI_CLIENTS.discard(websocket)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8765"))
    uvicorn.run(app, host="0.0.0.0", port=port)
