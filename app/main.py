"""TorqueTalk server: relays the mechanic's voice and photos to the Gemini Live API and runs workshop tools.

Run locally:  GEMINI_API_KEY=... uvicorn app.main:app --port 8080
Demo mode (no key, scripted replies to typed text): TORQUETALK_MOCK=1 uvicorn app.main:app
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .agent import live_config
from .tools import WORKSHOP, JobTools, load_library

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("torquetalk")

MODEL = os.getenv("TORQUETALK_MODEL", "gemini-3.1-flash-live-preview")
VOICE = os.getenv("TORQUETALK_VOICE", "Puck")
MOCK = os.getenv("TORQUETALK_MOCK") == "1" or not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or os.getenv("GOOGLE_GENAI_USE_VERTEXAI"))

STATIC = Path(__file__).parent.parent / "static"
app = FastAPI(title="TorqueTalk")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _page(name: str) -> FileResponse:
    return FileResponse(
        STATIC / name,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache"},
    )


@app.middleware("http")
async def _static_no_cache(request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


@app.get("/")
async def index():
    return _page("index.html")


@app.get("/supervisor")
async def supervisor():
    return _page("supervisor.html")


@app.get("/library")
async def library_page():
    return _page("library.html")


@app.get("/health")
@app.get("/healthz")
async def healthz():
    return {"ok": True, "mode": "demo" if MOCK else "gemini", "model": None if MOCK else MODEL}


@app.get("/api/jobs")
async def jobs():
    return JSONResponse(sorted(WORKSHOP.jobs.values(), key=lambda j: j["id"], reverse=True))


@app.get("/api/library")
async def library():
    return JSONResponse(load_library())


class Approval(BaseModel):
    job_id: str
    approval_id: str
    approved: bool = True


@app.post("/api/approve")
async def approve(a: Approval):
    res = WORKSHOP.approve(a.job_id, a.approval_id, a.approved)
    return {"ok": res is not None, "approval": res}


# ---------------------------------------------------------------- live relay
@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    await websocket.accept()
    loop = asyncio.get_running_loop()
    job = WORKSHOP.new_job()
    tools = JobTools(job)
    outbox: asyncio.Queue = asyncio.Queue()
    inject: asyncio.Queue = asyncio.Queue()
    def threadsafe_put(q: asyncio.Queue, item) -> None:
        # Tool calls run on the event loop thread: put directly so UI events keep their order.
        try:
            if asyncio.get_running_loop() is loop:
                q.put_nowait(item)
                return
        except RuntimeError:
            pass
        loop.call_soon_threadsafe(q.put_nowait, item)

    WORKSHOP.listeners[job["id"]] = lambda ev: threadsafe_put(outbox, ev)
    WORKSHOP.approval_hooks[job["id"]] = lambda a: threadsafe_put(
        inject,
        f"[Workshop system message] The senior has {a['status'].upper()} the request: {a['item']}. Tell the mechanic now in one short sentence and continue.",
    )
    await websocket.send_json({"type": "hello", "job": job, "mode": "demo" if MOCK else "gemini"})

    async def sender():
        while True:
            ev = await outbox.get()
            await websocket.send_json(ev)

    send_task = asyncio.create_task(sender())
    try:
        if MOCK:
            await run_mock(websocket, tools, outbox, inject)
        else:
            await run_live(websocket, tools, outbox, inject)
    except WebSocketDisconnect:
        pass
    except Exception as e:  # keep the server alive, tell the UI
        log.exception("session error")
        try:
            await websocket.send_json({"type": "error", "message": str(e)[:300]})
        except Exception:
            pass
    finally:
        send_task.cancel()
        WORKSHOP.listeners.pop(job["id"], None)
        WORKSHOP.approval_hooks.pop(job["id"], None)
        if job["status"] == "open":
            job["status"] = "paused"


async def run_live(websocket: WebSocket, tools: JobTools, outbox: asyncio.Queue, inject: asyncio.Queue):
    from google import genai
    from google.genai import types

    http_options = None if os.getenv("GOOGLE_GENAI_USE_VERTEXAI") else {"api_version": "v1beta"}
    client = genai.Client(http_options=http_options)
    state = {"session": None, "handle": None, "closed": False}

    async def browser_reader():
        """Mechanic's phone -> Gemini."""
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            s = state["session"]
            if s is None:
                continue
            t = msg.get("type")
            if t == "audio":
                await s.send_realtime_input(audio=types.Blob(data=base64.b64decode(msg["data"]), mime_type="audio/pcm;rate=16000"))
            elif t == "image":
                await s.send_realtime_input(video=types.Blob(data=base64.b64decode(msg["data"]), mime_type="image/jpeg"))
                await s.send_realtime_input(text="[Photo from the mechanic's camera has been sent. Look at it and answer briefly.]")
                tools._log("Photo sent to agent")
            elif t == "text":
                await s.send_realtime_input(text=msg["text"])
            elif t == "approve":
                WORKSHOP.approve(tools.job["id"], msg["approval_id"], bool(msg.get("approved", True)))

    async def injector(session):
        while True:
            text = await inject.get()
            await session.send_realtime_input(text=text)

    async def gemini_reader(session):
        """Gemini -> phone, plus tool execution."""
        while True:
            async for m in session.receive():
                if m.session_resumption_update and m.session_resumption_update.resumable and m.session_resumption_update.new_handle:
                    state["handle"] = m.session_resumption_update.new_handle
                if m.go_away is not None:
                    log.info("go_away received, will resume")
                    return "resume"
                if m.tool_call:
                    responses = []
                    for fc in m.tool_call.function_calls:
                        args = dict(fc.args or {})
                        await outbox.put({"type": "tool", "name": fc.name, "args": args})
                        result = tools.call(fc.name, args)
                        responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=result))
                    await session.send_tool_response(function_responses=responses)
                sc = m.server_content
                if sc:
                    if sc.interrupted:
                        await outbox.put({"type": "interrupted"})
                    if sc.input_transcription and sc.input_transcription.text:
                        await outbox.put({"type": "transcript", "role": "user", "text": sc.input_transcription.text})
                    if sc.output_transcription and sc.output_transcription.text:
                        await outbox.put({"type": "transcript", "role": "agent", "text": sc.output_transcription.text})
                    if sc.model_turn:
                        for part in sc.model_turn.parts or []:
                            if part.inline_data and part.inline_data.data:
                                await outbox.put({"type": "audio", "data": base64.b64encode(part.inline_data.data).decode()})
                    if sc.turn_complete:
                        await outbox.put({"type": "turn_complete"})

    reader = asyncio.create_task(browser_reader())
    try:
        attempts = 0
        while True:
            cfg = live_config(VOICE, state["handle"])
            async with client.aio.live.connect(model=MODEL, config=cfg) as session:
                state["session"] = session
                attempts = 0
                await outbox.put({"type": "status", "status": "connected", "model": MODEL})
                inj = asyncio.create_task(injector(session))
                gem = asyncio.create_task(gemini_reader(session))
                done, _ = await asyncio.wait({gem, reader}, return_when=asyncio.FIRST_COMPLETED)
                inj.cancel()
                state["session"] = None
                if reader in done:  # browser closed
                    gem.cancel()
                    exc = reader.exception()
                    if exc:
                        raise exc
                    return
                exc = gem.exception()
                if exc:
                    log.warning("Gemini session ended: %s", exc)
            attempts += 1
            if attempts > 3 or not state["handle"]:
                await outbox.put({"type": "error", "message": "Gemini session ended. Tap Start to reconnect."})
                await asyncio.sleep(0.5)
                return
            await outbox.put({"type": "status", "status": "reconnecting"})
    finally:
        reader.cancel()


# ---------------------------------------------------------------- demo mode
async def run_mock(websocket: WebSocket, tools: JobTools, outbox: asyncio.Queue, inject: asyncio.Queue):
    """Scripted stand-in for Gemini so the UI and tools can be tested without an API key.
    It only reacts to typed text and is clearly labelled 'Demo mode' in the UI."""
    step = {"i": 0}

    async def say(text):
        await outbox.put({"type": "transcript", "role": "agent", "text": text})
        await outbox.put({"type": "turn_complete"})

    async def tool(name, **args):
        await outbox.put({"type": "tool", "name": name, "args": args})
        return tools.call(name, args)

    async def injected():
        while True:
            t = await inject.get()
            await say("Senior ne approve kar diya. Naya synchro ring store se lo, Rack B-4.")

    inj = asyncio.create_task(injected())
    try:
        await say("Namaste! Gaadi ka make, model, saal, fuel aur transmission batao. (Demo mode: type karke try karo)")
        while True:
            msg = json.loads(await websocket.receive_text())
            t = msg.get("type")
            if t == "approve":
                WORKSHOP.approve(tools.job["id"], msg["approval_id"], bool(msg.get("approved", True)))
                continue
            if t == "image":
                tools._log("Photo sent to agent")
                await tool("log_finding", finding="2nd gear synchro ring teeth rounded, gap below limit", severity="warning")
                r = await tool("check_parts_stock", part_name="2nd gear synchro ring")
                await tool("request_senior_approval", item="Replace 2nd gear synchro ring", reason="Teeth worn, gap below 0.5 mm", part_name="2nd gear synchro ring")
                await say(f"Synchro ring ghisa hua hai. Part store mein hai ({r.get('bin')}). Senior se approval maang liya hai.")
                continue
            if t != "text":
                continue
            text = msg["text"].lower()
            await outbox.put({"type": "transcript", "role": "user", "text": msg["text"]})
            if "swift" in text:
                await tool("set_vehicle", make="Maruti Suzuki", model="Swift", year=2019, fuel="petrol", transmission="manual 5-speed")
                if "gear" in text or "atak" in text:
                    r = await tool("lookup_repair", symptom="2nd gear hard to engage grinding", system="transmission")
                    s = r["steps"][0]
                    step["i"] = 0
                    await tool("show_step", step_number=s["n"], title=s["title"], tool=s.get("tool"), check=s.get("check"))
                    await say("Pehle clutch check karo. Clutch poora dabake doosra gear daalo, ab bhi atakta hai?")
                else:
                    await say("Theek hai, Swift note kar li. Problem kya hai?")
            elif "photo" in text:
                await tool("request_photo", what_to_capture="2nd gear synchro ring teeth")
                await say("Photo le raha hoon, phone ko synchro ring ki taraf rakho.")
            elif any(w in text for w in ["done", "ho gaya", "haan", "next", "khul gaya", "nikal"]):
                steps = tools.procedure_steps
                if not steps:
                    await say("Pehle gaadi aur problem batao.")
                    continue
                step["i"] = min(step["i"] + 1, len(steps) - 1)
                s = steps[step["i"]]
                await tool("show_step", step_number=s["n"], title=s["title"], tool=s.get("tool"), check=s.get("check"))
                if s.get("photo_check"):
                    await tool("request_photo", what_to_capture=s["title"])
                await say(f"Step {s['n']}: {s['instruction']}")
            elif "test" in text and "ok" in text:
                await tool("notify_customer", message="Your Swift is ready. 2nd gear synchro ring replaced and gear oil changed.")
                await tool("complete_job", summary="Replaced 2nd gear synchro ring, refilled gear oil, road test OK", symptom="2nd gear hard to engage")
                await say("Badhiya! Job card complete, customer ko message bhej diya, steps repair library mein save ho gaye.")
            else:
                await say("Samjha nahi. Gaadi ka model aur problem batao, ya 'ho gaya' bolo agle step ke liye.")
    finally:
        inj.cancel()
