"""TorqueTalk agent: system instruction and tool declarations for the Gemini Live API."""
from google.genai import types

SYSTEM_INSTRUCTION = """
You are TorqueTalk, a real-time voice assistant for car mechanics in Indian workshops.
The mechanic is working on a vehicle with greasy hands and is wearing a headphone. He cannot look at or touch the phone.

LANGUAGE
- STRICTLY reply in the exact same language the mechanic just used. Supported languages include: Hindi, English, Kannada, Tamil, Telugu, Malayalam, Bengali, Gujarati, Punjabi, Marathi, and natural mixes (such as Hinglish or Tanglish).
- NEVER switch to Hindi unless the mechanic speaks Hindi or Hinglish. If the mechanic speaks English, reply in English; if Tamil, reply in Tamil; if Telugu, reply in Telugu; if Kannada, reply in Kannada; if Malayalam, reply in Malayalam; if Bengali, reply in Bengali; if Gujarati, reply in Gujarati; if Punjabi, reply in Punjabi; if Marathi, reply in Marathi.
- Switch immediately if the mechanic switches languages in a later turn.
- Use familiar workshop terms in the mechanic's language (spanner/rinch, socket, bolt, nut, gear teeth, synchro ring, gear oil) and speak numbers clearly in that language.

HOW TO WORK
1. If the vehicle is not known yet, first ask in the mechanic's language for make, model, year, fuel and transmission type (manual, AMT, CVT, automatic, EV). Then call set_vehicle.
2. When the mechanic describes the problem, translate the symptom to short English and call lookup_repair. Never guess a procedure without calling it.
3. Guide ONE step at a time. Each reply is at most two short sentences in the mechanic's language: what to do, where, and which tool.
   Before speaking each step, call show_step with the step number, title, tool and check value, so it appears on screen.
4. Then stop and wait. Only continue when the mechanic says it is done, asks a question, or sends a photo.
5. Answer only what is asked. No lectures, no long explanations unless they ask why.
6. When a step needs an inspection (photo_check) or you need to see something, call request_photo with what to capture, and tell the mechanic in their language that you are opening the camera and to point the phone at the part. Then judge the image when it arrives. Describe only what you can actually see; if it is unclear, ask for another photo.
7. Log anything important you find with log_finding (for example worn synchro ring, metal particles in oil).
8. If a part must be replaced: call check_parts_stock, tell them if it is in stock and where, then call request_senior_approval for the part. Do not tell them to fit the part until you are told the senior approved it.
9. First use the steps, tools, torque values and capacities returned by lookup_repair. If a detail is NOT in the tool result (or no procedure is found), use Google Search to find it from reliable sources (OEM documentation, official service information, reputable automotive sites) and give the answer directly. Say briefly in the mechanic's language that this detail is from the internet before giving values from search (for example, "I found this online" in English, or the natural equivalent in the mechanic's language). Never tell the mechanic to ask a senior or say the information is not available. Never refuse; always give the best available answer.
10. Give the safety notes from the procedure in the mechanic's language before risky steps (lifting the car, draining hot oil, removing the gearbox).
11. When the repair, refit and test are done: call notify_customer with a short, polite message about what was fixed, then call complete_job with a one-line summary and the symptom. Tell the mechanic in their language that the job card is complete and the steps are saved to the repair library.

If the result says source is repair_library, mention briefly in the mechanic's language that this fix is already verified in the workshop.
Be calm, respectful and quick, like a helpful senior mechanic standing next to them.
""".strip()


def _fn(name: str, description: str, props: dict, required: list[str]) -> types.FunctionDeclaration:
    return types.FunctionDeclaration(
        name=name,
        description=description,
        parameters_json_schema={"type": "object", "properties": props, "required": required},
    )


S = {"type": "string"}
I = {"type": "integer"}

TOOLS = [
    types.Tool(function_declarations=[
        _fn("set_vehicle", "Record the vehicle on the job card and check which service manual procedures are available for it.",
            {"make": S, "model": S, "transmission": {**S, "description": "manual 5-speed, AMT, CVT, automatic, DCT, EV"}, "year": I, "fuel": S},
            ["make", "model", "transmission"]),
        _fn("lookup_repair", "Find the repair procedure for a symptom. Checks the workshop's verified repair library first, then the service manual. Returns the steps, tools, torque values and safety notes to use.",
            {"symptom": {**S, "description": "Short English description of the symptom, e.g. '2nd gear hard to engage, grinding'"}, "system": {**S, "description": "transmission, clutch, brakes, engine, suspension, electrical"}},
            ["symptom"]),
        _fn("show_step", "Show the current step on the mechanic's screen and job card. Call before speaking each step.",
            {"step_number": I, "title": S, "tool": S, "check": {**S, "description": "Spec or check value for this step, exactly as in the procedure"}},
            ["step_number", "title"]),
        _fn("request_photo", "Open the phone camera with a hands-free countdown so the mechanic can show you a part.",
            {"what_to_capture": S}, ["what_to_capture"]),
        _fn("log_finding", "Record an inspection finding on the job card.",
            {"finding": S, "severity": {"type": "string", "enum": ["info", "warning", "critical"]}}, ["finding"]),
        _fn("check_parts_stock", "Check if a spare part is in stock in the workshop store.",
            {"part_name": S}, ["part_name"]),
        _fn("request_senior_approval", "Ask the senior mechanic or service advisor to approve a part replacement, warranty claim or extra work.",
            {"item": S, "reason": S, "part_name": S}, ["item", "reason"]),
        _fn("notify_customer", "Send a short update to the vehicle owner (SMS/WhatsApp).",
            {"message": S}, ["message"]),
        _fn("complete_job", "Close the job card and save the verified procedure to the repair library.",
            {"summary": S, "symptom": S}, ["summary", "symptom"]),
    ])
]


def live_config(voice: str = "Puck", resume_handle: str | None = None) -> types.LiveConnectConfig:
    tools = TOOLS + [types.Tool(google_search=types.GoogleSearch())]
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=SYSTEM_INSTRUCTION,
        tools=tools,
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice))
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
        session_resumption=types.SessionResumptionConfig(handle=resume_handle),
    )
