"""Entrypoint for free Hugging Face Gradio Spaces (runs Sakhi FastAPI + WebSockets on port 7860)."""

import os
import gradio as gr
import uvicorn
from server_cloud import app

# Mount a minimal Gradio app at /gradio so Hugging Face Spaces Gradio healthchecks pass,
# while keeping Sakhi's dual-mode Web UI at / and WebSockets at /ws/phone, /ws/laptop, /ws/ui.
with gr.Blocks(title="Sakhi Cloud") as _dummy_blocks:
    gr.Markdown("# Sakhi Cloud Backend is Running")

app = gr.mount_gradio_app(app, _dummy_blocks, path="/gradio")

if __name__ == "__main__":
    port = int(os.getenv("PORT", "7860"))
    uvicorn.run(app, host="0.0.0.0", port=port)
