"""Exercise the real Gemini relay path with a fake Live session (no network)."""
import asyncio, base64, json, os, sys
os.environ["GEMINI_API_KEY"] = "fake"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from google.genai import types
import google.genai as genai

sent = []
class FakeSession:
    def __init__(self): self.turn = 0; self.q = asyncio.Queue()
    async def send_realtime_input(self, **kw):
        sent.append(("rt", {k: (v if not isinstance(v, types.Blob) else f"blob:{v.mime_type}:{len(v.data)}") for k, v in kw.items()}))
        if "text" in kw and kw["text"] and not kw["text"].startswith("["):
            await self.q.put("tools")
    async def send_tool_response(self, function_responses):
        sent.append(("tool_resp", [ (r.name, list(r.response.keys())) for r in function_responses]))
        await self.q.put("speak")
    async def receive(self):
        what = await self.q.get()
        if what == "tools":
            yield types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[
                types.FunctionCall(id="1", name="set_vehicle", args={"make":"Maruti Suzuki","model":"Swift","year":2019,"fuel":"petrol","transmission":"manual 5-speed"}),
                types.FunctionCall(id="2", name="lookup_repair", args={"symptom":"2nd gear hard to engage grinding","system":"transmission"}),
                types.FunctionCall(id="3", name="show_step", args={"step_number":1,"title":"Rule out the clutch","tool":"none"}),
                types.FunctionCall(id="4", name="request_senior_approval", args={"item":"Replace synchro ring","reason":"worn","part_name":"2nd gear synchro ring"}),
            ]))
        else:
            yield types.LiveServerMessage(server_content=types.LiveServerContent(
                output_transcription=types.Transcription(text="Pehle clutch check karo."),
                model_turn=types.Content(role="model", parts=[types.Part(inline_data=types.Blob(data=b"\x00\x01"*100, mime_type="audio/pcm;rate=24000"))])))
            yield types.LiveServerMessage(server_content=types.LiveServerContent(turn_complete=True))

class FakeConnect:
    async def __aenter__(self): return FakeSession()
    async def __aexit__(self, *a): return False
class FakeLive:
    def connect(self, model, config):
        sent.append(("connect", model, type(config).__name__)); return FakeConnect()
class FakeAio: live = FakeLive()
class FakeClient:
    def __init__(self, *a, **k): self.aio = FakeAio()
genai.Client = FakeClient

from fastapi.testclient import TestClient
from app.main import app, WORKSHOP
c = TestClient(app)
print(c.get("/healthz").json())
with c.websocket_connect("/ws") as ws:
    hello = ws.receive_json(); print("hello", hello["mode"], hello["job"]["id"])
    print(ws.receive_json())
    ws.send_text(json.dumps({"type": "audio", "data": base64.b64encode(b"\x00\x00"*1024).decode()}))
    ws.send_text(json.dumps({"type": "text", "text": "Swift 2019 petrol manual, doosra gear atak raha hai"}))
    types_seen = []
    approval_id = None
    for _ in range(40):
        m = ws.receive_json(); types_seen.append(m["type"])
        if m["type"] == "jobcard" and m["job"]["approvals"]:
            approval_id = m["job"]["approvals"][0]["id"]
        if m["type"] == "turn_complete": break
    print("events:", types_seen)
    job_id = hello["job"]["id"]
    r = c.post("/api/approve", json={"job_id": job_id, "approval_id": approval_id, "approved": True}).json()
    print("approve:", r["ok"], r["approval"]["status"])
    for _ in range(5):
        m = ws.receive_json()
        if m["type"] == "jobcard": print("jobcard approvals:", [a["status"] for a in m["job"]["approvals"]]); break
    import time; time.sleep(0.3)
print("sent:", json.dumps(sent, default=str)[:900])
print("jobs:", len(c.get("/api/jobs").json()), "library entries:", len(c.get("/api/library").json()["entries"]))
