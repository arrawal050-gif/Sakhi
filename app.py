"""Entrypoint for free Hugging Face Gradio Spaces (runs Sakhi FastAPI + WebSockets inside Gradio's server)."""

import time
import gradio as gr
from starlette.routing import Route, Mount, WebSocketRoute
from server_cloud import app as sakhi_app

try:
    import spaces
except ImportError:
    class _DummySpaces:
        @staticmethod
        def GPU(fn=None, **_kwargs):
            return fn if fn is not None else (lambda f: f)
    spaces = _DummySpaces()


@spaces.GPU
def _zerogpu_ready(prompt: str = "ping") -> str:
    return f"Sakhi Cloud ready: {prompt}"


with gr.Blocks(title="Sakhi Cloud") as demo:
    gr.Markdown("# Sakhi Cloud Backend is Running")
    _btn = gr.Button("Status")
    _out = gr.Textbox()
    _btn.click(_zerogpu_ready, inputs=[_out], outputs=[_out])

# Launch Gradio in non-blocking mode with ssr_mode=False so Python serves /, /health, /api/*, /ws/* directly
demo.launch(server_name="0.0.0.0", ssr_mode=False, prevent_thread_lock=True, show_error=True)

# Attach all Sakhi routes (/, /health, /api/*, /ws/*, /static) to Gradio's FastAPI app
gradio_app = getattr(demo, "app", None)
if gradio_app is not None:
    gradio_app.router.routes = [
        r for r in gradio_app.router.routes
        if not (isinstance(r, Route) and r.path == "/")
    ]
    sakhi_routes = [
        r for r in sakhi_app.router.routes
        if isinstance(r, (Route, Mount, WebSocketRoute))
        and r.path not in ("/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc")
    ]
    gradio_app.router.routes = sakhi_routes + gradio_app.router.routes
    print(f"Mounted {len(sakhi_routes)} Sakhi routes onto Gradio app.", flush=True)
else:
    print("WARNING: demo.app not found!", flush=True)

while True:
    time.sleep(3600)
