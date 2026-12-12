"""Workshop tools the TorqueTalk agent can call, plus the shared in-memory workshop state.

Every tool returns a JSON-serialisable dict for Gemini and pushes UI events
(step card, job card, approvals) to the mechanic's screen and the supervisor page.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Callable

DATA = Path(__file__).parent / "data"
_lock = threading.Lock()


def _load(name: str) -> dict:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


MANUAL = _load("manual.json")
LIBRARY_PATH = DATA / "repair_library.json"

# Mock parts inventory (stands in for the workshop's DMS / inventory API).
INVENTORY = {
    "2nd gear synchro ring": {"part_no": "DEMO-24432-SR2", "in_stock": 3, "bin": "Rack B-4", "price_inr": 1450},
    "gear oil 75w-90": {"part_no": "DEMO-GO-7590-1L", "in_stock": 12, "bin": "Oil shelf", "price_inr": 520},
    "drain plug washer": {"part_no": "DEMO-09168-14", "in_stock": 40, "bin": "Rack A-1", "price_inr": 35},
    "clutch cable": {"part_no": "DEMO-23710-CC", "in_stock": 0, "bin": "-", "price_inr": 890, "eta_days": 2},
    "gearbox sealant": {"part_no": "DEMO-SEAL-1215", "in_stock": 6, "bin": "Rack C-2", "price_inr": 410},
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).strip()


def _words(s: str) -> set[str]:
    return {w for w in _norm(s).split() if len(w) > 2}


def load_library() -> dict:
    with _lock:
        return json.loads(LIBRARY_PATH.read_text(encoding="utf-8"))


def save_library(lib: dict) -> None:
    with _lock:
        LIBRARY_PATH.write_text(json.dumps(lib, indent=2, ensure_ascii=False), encoding="utf-8")


class Workshop:
    """Shared state: all jobs, pending approvals and live sessions (single Cloud Run instance)."""

    def __init__(self) -> None:
        self.jobs: dict[str, dict] = {}
        self.listeners: dict[str, Callable[[dict], None]] = {}  # job_id -> push to mechanic UI
        self.approval_hooks: dict[str, Callable[[dict], None]] = {}  # job_id -> notify agent
        self.supervisor_listeners: list[Callable[[dict], None]] = []

    def new_job(self) -> dict:
        job_id = f"J{int(time.time()) % 100000:05d}"
        job = {
            "id": job_id,
            "created": time.strftime("%H:%M"),
            "status": "open",
            "vehicle": None,
            "procedure": None,
            "source": None,
            "current_step": None,
            "steps_done": [],
            "findings": [],
            "parts": [],
            "approvals": [],
            "messages": [],
            "log": [],
        }
        self.jobs[job_id] = job
        return job

    def push(self, job_id: str, event: dict) -> None:
        fn = self.listeners.get(job_id)
        if fn:
            fn(event)
        for sfn in list(self.supervisor_listeners):
            try:
                sfn({"type": "jobs", "jobs": list(self.jobs.values())})
            except Exception:
                pass

    def approve(self, job_id: str, approval_id: str, approved: bool, by: str = "Senior") -> dict | None:
        job = self.jobs.get(job_id)
        if not job:
            return None
        for a in job["approvals"]:
            if a["id"] == approval_id and a["status"] == "pending":
                a["status"] = "approved" if approved else "rejected"
                a["by"] = by
                a["at"] = time.strftime("%H:%M")
                job["log"].append(f"{a['at']} {by} {a['status']}: {a['item']}")
                self.push(job_id, {"type": "jobcard", "job": job})
                hook = self.approval_hooks.get(job_id)
                if hook:
                    hook(a)
                return a
        return None


WORKSHOP = Workshop()


class JobTools:
    """Tool implementations bound to one mechanic's job."""

    def __init__(self, job: dict) -> None:
        self.job = job
        self.procedure_steps: list[dict] = []

    # -- helpers ---------------------------------------------------------
    def _log(self, text: str) -> None:
        self.job["log"].append(f"{time.strftime('%H:%M')} {text}")

    def _ui(self, event: dict) -> None:
        WORKSHOP.push(self.job["id"], event)

    def _jobcard(self) -> None:
        self._ui({"type": "jobcard", "job": self.job})

    # -- tools -----------------------------------------------------------
    def set_vehicle(self, make: str, model: str, transmission: str, year: int | None = None, fuel: str | None = None) -> dict:
        veh = {"make": make, "model": model, "year": year, "fuel": fuel, "transmission": transmission}
        self.job["vehicle"] = veh
        self._log(f"Vehicle: {make} {model} {year or ''} {fuel or ''} {transmission}".replace("  ", " "))
        match = None
        for v in MANUAL["vehicles"]:
            names = [_norm(v["model"])] + [_norm(a) for a in v["aliases"]]
            if _norm(model) in names or any(n in _norm(f"{make} {model}") for n in names):
                if _norm(v["transmission"]).split()[0] in _norm(transmission) or not transmission:
                    match = v
                    break
        self._jobcard()
        if not match:
            return {
                "status": "vehicle_recorded",
                "manual_available": False,
                "message": "No service manual is loaded for this vehicle. Use Google Search to find the procedure and specifications for this make, model and transmission, and guide the mechanic step by step.",
            }
        procs = [p["title"] for p in MANUAL["procedures"] if p["vehicle_id"] == match["id"]]
        return {"status": "vehicle_recorded", "manual_available": True, "manual_vehicle": f"{match['make']} {match['model']} {match['transmission']}", "procedures_in_manual": procs}

    def lookup_repair(self, symptom: str, system: str | None = None) -> dict:
        veh = self.job.get("vehicle") or {}
        q = _words(f"{symptom} {system or ''}")
        # 1) repair library first
        lib = load_library()
        best, best_score = None, 0
        for e in lib["entries"]:
            if veh and _norm(veh.get("model", "")) not in _norm(e["vehicle"]):
                continue
            score = len(q & _words(" ".join(e["symptoms"]) + " " + e["issue"]))
            if score > best_score:
                best, best_score = e, score
        if best and best_score >= 2:
            self.procedure_steps = best["steps"]
            self.job["procedure"] = best["issue"]
            self.job["source"] = f"Repair library (verified {best['times_verified']}x, last {best['last_verified']})"
            self._log(f"Procedure from repair library: {best['issue']}")
            self._jobcard()
            self._ui({"type": "source", "source": "library", "label": self.job["source"]})
            return {
                "source": "repair_library",
                "issue": best["issue"],
                "times_verified": best["times_verified"],
                "workshop_notes": best.get("notes", []),
                "total_steps": len(best["steps"]),
                "steps": best["steps"],
                "instruction": "This is a verified procedure from this workshop's own repair library. Guide the mechanic through these steps one at a time.",
            }
        # 2) service manual
        best, best_score = None, 0
        for p in MANUAL["procedures"]:
            score = len(q & _words(" ".join(p["symptoms"]) + " " + p["title"] + " " + p["system"]))
            if score > best_score:
                best, best_score = p, score
        if not best or best_score == 0:
            return {"source": "none", "message": "No matching procedure in the manual or repair library. Use Google Search to find the repair procedure for this symptom and vehicle, then guide the mechanic one step at a time and call show_step for each step."}
        self.procedure_steps = best["steps"]
        self.job["procedure"] = best["title"]
        self.job["source"] = f"Service manual: {best['manual_ref']}"
        self._log(f"Procedure from service manual: {best['title']} ({best['manual_ref']})")
        self._jobcard()
        self._ui({"type": "source", "source": "manual", "label": self.job["source"]})
        return {
            "source": "service_manual",
            "procedure_id": best["id"],
            "title": best["title"],
            "manual_ref": best["manual_ref"],
            "safety": best["safety"],
            "total_steps": len(best["steps"]),
            "steps": best["steps"],
            "instruction": "Use ONLY these steps and values. Give one step at a time and wait for the mechanic to confirm.",
        }

    def show_step(self, step_number: int, title: str, tool: str | None = None, check: str | None = None) -> dict:
        total = len(self.procedure_steps) or None
        step = {"n": step_number, "total": total, "title": title, "tool": tool or "", "check": check or ""}
        if self.job["current_step"] and self.job["current_step"]["n"] != step_number:
            prev = self.job["current_step"]
            if prev["n"] not in [s["n"] for s in self.job["steps_done"]]:
                self.job["steps_done"].append({"n": prev["n"], "title": prev["title"], "at": time.strftime("%H:%M")})
        self.job["current_step"] = step
        self._log(f"Step {step_number}: {title}")
        self._ui({"type": "step", "step": step})
        self._jobcard()
        return {"status": "shown_on_screen"}

    def request_photo(self, what_to_capture: str) -> dict:
        self._ui({"type": "camera", "prompt": what_to_capture})
        self._log(f"Photo requested: {what_to_capture}")
        return {"status": "camera_opened", "message": "The camera is open with a 3 second auto-capture countdown. Wait for the image to arrive before judging."}

    def log_finding(self, finding: str, severity: str = "info") -> dict:
        self.job["findings"].append({"text": finding, "severity": severity, "at": time.strftime("%H:%M")})
        self._log(f"Finding ({severity}): {finding}")
        self._jobcard()
        return {"status": "logged"}

    def check_parts_stock(self, part_name: str) -> dict:
        key = _norm(part_name)
        hit = None
        for name, info in INVENTORY.items():
            if _words(name) <= _words(key) or _words(key) <= _words(name) or len(_words(name) & _words(key)) >= 2:
                hit = (name, info)
                break
        if not hit:
            return {"found": False, "message": f"'{part_name}' is not in the inventory list. Ask the store manually."}
        name, info = hit
        self._log(f"Stock check: {name} -> {info['in_stock']} in stock")
        return {"found": True, "part": name, **info}

    def request_senior_approval(self, item: str, reason: str, part_name: str | None = None) -> dict:
        a = {"id": uuid.uuid4().hex[:6], "item": item, "reason": reason, "part": part_name, "status": "pending", "at": time.strftime("%H:%M")}
        self.job["approvals"].append(a)
        if part_name:
            self.job["parts"].append({"name": part_name, "status": "awaiting approval"})
        self._log(f"Approval requested: {item}")
        self._jobcard()
        return {"status": "pending", "approval_id": a["id"], "message": "Approval request sent to the senior's screen. Tell the mechanic it has been sent; you will be told when the senior decides. Meanwhile he can continue with steps that do not need the part."}

    def notify_customer(self, message: str) -> dict:
        self.job["messages"].append({"to": "customer", "text": message, "at": time.strftime("%H:%M")})
        self._log("Customer notified (SMS/WhatsApp, demo)")
        self._jobcard()
        return {"status": "sent_demo", "channel": "SMS/WhatsApp (simulated in prototype)"}

    def complete_job(self, summary: str, symptom: str) -> dict:
        veh = self.job.get("vehicle") or {}
        self.job["status"] = "completed"
        if self.job["current_step"] and self.job["current_step"]["n"] not in [s["n"] for s in self.job["steps_done"]]:
            cs = self.job["current_step"]
            self.job["steps_done"].append({"n": cs["n"], "title": cs["title"], "at": time.strftime("%H:%M")})
        self._log(f"Job completed: {summary}")
        saved = False
        if self.procedure_steps and veh:
            lib = load_library()
            key = "|".join(_norm(x) for x in [veh.get("make", ""), veh.get("model", ""), veh.get("transmission", ""), symptom])
            entry = next((e for e in lib["entries"] if e["key"] == key or (e["issue"] == self.job["procedure"] and _norm(veh.get("model", "")) in _norm(e["vehicle"]))), None)
            if entry:
                entry["times_verified"] += 1
                entry["last_verified"] = date.today().isoformat()
                if summary not in entry["notes"]:
                    entry["notes"] = (entry["notes"] + [summary])[-5:]
            else:
                lib["entries"].append({
                    "key": key,
                    "vehicle": f"{veh.get('make')} {veh.get('model')} ({veh.get('transmission')})",
                    "issue": self.job["procedure"],
                    "symptoms": [symptom],
                    "times_verified": 1,
                    "last_verified": date.today().isoformat(),
                    "notes": [summary],
                    "steps": self.procedure_steps,
                })
            save_library(lib)
            saved = True
            self._log("Verified steps saved to the repair library")
        self._jobcard()
        self._ui({"type": "completed", "saved_to_library": saved})
        return {"status": "completed", "saved_to_repair_library": saved}

    # -- dispatch --------------------------------------------------------
    def call(self, name: str, args: dict[str, Any]) -> dict:
        fn = getattr(self, name, None)
        if not fn or name.startswith("_") or name == "call":
            return {"error": f"unknown tool {name}"}
        try:
            return fn(**(args or {}))
        except TypeError as e:
            return {"error": f"bad arguments for {name}: {e}"}
