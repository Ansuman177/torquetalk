# TorqueTalk ⚙🎧

**Hands on the job, guidance in your ear.**

**Live demo:** https://torquetalk-294681331166.asia-south1.run.app (health check: [`/health`](https://torquetalk-294681331166.asia-south1.run.app/health))

TorqueTalk is a real-time voice agent that guides workshop mechanics through repairs, hands-free and in their own language. The mechanic wears a headphone, says the car's make, model and transmission, describes the problem in Hindi, English, Kannada, Tamil, Telugu, Malayalam, Bengali, Gujarati, Punjabi, Marathi, or a regional-English mix, and TorqueTalk guides him one step at a time, from opening the part through refitting and testing.

Built for **Build with Google Gemini (YourStory × Google Cloud × Hack2skill), PS 02: Voice-Driven Agentic Workflow Automation.**

## What the prototype does

| Feature | How |
|---|---|
| Real-time voice in Hinglish and Indian languages, interruptible | Gemini Live API (native audio), streamed over WebSocket |
| Vehicle-specific procedure + web fallback | `set_vehicle` + `lookup_repair` ground steps in the service manual/library, with Gemini Google Search fallback for out-of-manual specs |
| One step at a time, on screen too | `show_step` puts the current step, tool and spec on a big step card |
| Hands-free photo inspection | Agent calls `request_photo`; the camera opens with a 3-second auto-capture countdown; Gemini inspects the image |
| Agentic actions | `log_finding`, `check_parts_stock`, `request_senior_approval`, `notify_customer`, `complete_job` |
| Human in the loop | Senior approves part replacements on `/supervisor`; the agent is told instantly and continues |
| Repair library | Every completed job is saved by make, model, transmission and issue (`/library`). Repeat issues are served from verified steps first |

## Architecture

```
Mechanic + headphone
      │ voice (16 kHz PCM), photos (JPEG)
      ▼
Mobile web app (static/)  ◄── step card, job card, camera
      │ WebSocket
      ▼
Cloud Run · FastAPI (app/main.py) ──► Gemini Live API (gemini-3.8-live on Vertex AI)
      │                                   │ function calls
      ▼                                   ▼
Workshop tools (app/tools.py): service manual · repair library · parts stock · approvals · customer updates
      ▲
Senior view (/supervisor) approves parts and claims
```

- `app/agent.py`: system instruction (one step at a time, answer only what is asked, Google Search fallback for missing specs) and tool declarations + Google Search grounding
- `app/tools.py`: tool implementations and shared workshop state
- `app/data/manual.json`: **demo** service-manual procedures (see note below)
- `app/data/repair_library.json`: verified procedures, grows as jobs are completed
- Context-window compression and session resumption are enabled, so long jobs survive the Live API's session limits

> **Note on demo data:** `manual.json` contains illustrative procedures written for this prototype. Torque values, socket sizes and capacities are marked "(demo value)" and are **not** official OEM data. In production, these come from OEM service manuals indexed with Vertex AI Search.

## Local development (AI Studio API key)

```bash
pip install -r requirements.txt
export GEMINI_API_KEY=your-key        # from https://aistudio.google.com
uvicorn app.main:app --port 8080
# open http://localhost:8080 on Chrome (mic needs localhost or https)
# check http://localhost:8080/health -> {"ok": true, "mode": "gemini", ...}
```

No key? `TORQUETALK_MOCK=1 uvicorn app.main:app --port 8080` runs a scripted **demo mode** (type messages) so you can see the UI and tools.

## Deploy to Cloud Run (Vertex AI)

```bash
gcloud config set project YOUR_PROJECT_ID
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com aiplatform.googleapis.com

# Grant Vertex AI access to the Cloud Run runtime service account
PROJECT_NUMBER=$(gcloud projects describe YOUR_PROJECT_ID --format="value(projectNumber)")
gcloud projects add-iam-policy-binding YOUR_PROJECT_ID \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/aiplatform.user"

gcloud run deploy torquetalk --source . --region asia-south1 \
  --allow-unauthenticated --max-instances 1 --timeout 3600 --session-affinity \
  --set-env-vars "GOOGLE_GENAI_USE_VERTEXAI=true,GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID,GOOGLE_CLOUD_LOCATION=us-central1,TORQUETALK_MODEL=gemini-3.8-live"
```

`--max-instances 1` keeps the job cards and approvals in one instance for the demo. Verify the deployment with `/health` (Cloud Run reserves `/healthz`), which returns `{"ok": true, "mode": "gemini", "model": "gemini-3.8-live"}`.

## Try it

1. Open the Cloud Run URL on an Android phone in Chrome, connect a headphone, tap **Start**.
2. Say: *"Maruti Swift 2019, petrol, manual 5-speed. Doosra gear lagne mein dikkat hai aur awaaz aati hai."*
3. Follow the steps, say *"ho gaya"* after each one. When asked, point the camera at the part.
4. Open `/supervisor` on another device and approve the part.
5. Finish the job, then open `/library` to see the verified procedure saved.

## Roadmap

Workshop pilot in Bangalore → more models and AMT / CVT / EV drivetrains → OEM manual partnerships → Vertex AI Search over full manuals and Firestore for persistence.

MIT License
