import base64
import io
import os
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from PIL import Image
from pydantic import BaseModel

from agent import PackagingAgent
from tools import PackagingContext

load_dotenv()

app = FastAPI(title="Packaging Line AI Agent API")

# Shared context and per-group agent sessions so follow-ups keep history
ctx = PackagingContext()
sessions: dict[str, PackagingAgent] = {}


class DiagnoseRequest(BaseModel):
    group_id: str
    sender: str = "Technician"
    text: str
    image_base64: str | None = None


class DiagnoseResponse(BaseModel):
    reply: str
    tool_calls: list[dict[str, Any]]


def _get_agent(group_id: str) -> PackagingAgent:
    if group_id not in sessions:
        api_key = os.getenv("GEMINI_API_KEY", "")
        if not api_key:
            raise HTTPException(status_code=500, detail="GEMINI_API_KEY is not set in .env")
        model = os.getenv("GEMINI_MODEL", "gemini-4-neon")
        sessions[group_id] = PackagingAgent(api_key=api_key, model=model, ctx=ctx)
    return sessions[group_id]


@app.post("/diagnose", response_model=DiagnoseResponse)
def diagnose(req: DiagnoseRequest) -> DiagnoseResponse:
    agent = _get_agent(req.group_id)

    pil_image: Image.Image | None = None
    if req.image_base64:
        raw = base64.b64decode(req.image_base64)
        pil_image = Image.open(io.BytesIO(raw))

    prompt = f"[WhatsApp Group Message from {req.sender}]: {req.text}"
    reply, calls = agent.send(prompt, image=pil_image)
    return DiagnoseResponse(reply=reply, tool_calls=calls)


@app.post("/reset/{group_id}")
def reset_session(group_id: str) -> dict[str, str]:
    sessions.pop(group_id, None)
    return {"status": "reset", "group_id": group_id}
