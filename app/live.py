"""Bridges the browser's microphone WebSocket to a Gemini Live API session on Vertex AI.

Browser -> server: binary frames of 16 kHz, 16-bit, mono PCM audio, plus small JSON
text frames with measured reply times.
Server -> browser: binary frames of 24 kHz PCM audio from Gemini, plus JSON text
frames for transcripts, tool activity (with timings) and turn events.
"""
import asyncio
import json
import logging
import os
import time
from urllib.parse import urlparse

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

from app.tools import store
from app import counter
from app.tools.declarations import TOOLS, run_tool

logger = logging.getLogger("voiceops.live")

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
# Live API runs only in US/EU regions (not asia-south1, not "global").
LOCATION = os.environ.get("LIVE_LOCATION", "us-central1")
MODEL = os.environ.get("LIVE_MODEL", "gemini-3.8-live")
VOICE = os.environ.get("LIVE_VOICE", "Kore")  # female voice, matches the persona
# Transcripts contain customer names and amounts, so they are NOT logged unless enabled.
LOG_TRANSCRIPTS = os.environ.get("LOG_TRANSCRIPTS", "false").lower() == "true"
# How long a pause (ms) counts as "owner finished speaking". Lower = faster replies.
SILENCE_MS = int(os.environ.get("SILENCE_MS", "500"))

# Cost and abuse guards for the public demo.
MAX_SESSION_SECONDS = int(os.environ.get("MAX_SESSION_SECONDS", "600"))
MAX_CONCURRENT_SESSIONS = int(os.environ.get("MAX_CONCURRENT_SESSIONS", "3"))
MAX_AUDIO_CHUNK_BYTES = 32000  # about 1 second of 16 kHz 16-bit mono audio
MAX_TEXT_FRAME = 200  # browser JSON frames are tiny
MAX_METRICS_PER_SESSION = 200
MAX_USER_TEXT = 500  # only the owner's latest words are kept for the yes-lock
ALLOWED_ORIGINS = {
    o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()
}

SYSTEM_INSTRUCTION = """You are Khata Saathi, a friendly female voice assistant for Velu Stores, a small Indian grocery shop.
The owner talks to you at a busy shop counter, often in Hinglish (Hindi mixed with English) or Tanglish (Tamil mixed with English).
Always reply in the same language the owner used: Tamil or Tanglish gets a Tanglish reply, Hindi or Hinglish gets a Hinglish reply. Never switch to English or another language unless the owner does. Keep every reply short, one or two sentences.
You keep the shop's khata using your tools. Never make up balances, prices or stock. Always use the tools.

For every udhaar sale, cash sale or customer payment, follow these steps:
First call prepare_entry with the final values. If the owner corrected themselves, for example said five kilo and then no three kilo, use only the corrected value.
Then read the summary back to the owner in their language and ask them to confirm with a yes or no.
Right after you ask for confirmation, a short reply like haan, ha, ok, yes, sari, seri, aama, சரி or ஆமா means yes to that pending draft, so call confirm_entry with the draft_id straight away.
Only after confirm_entry returns committed may you say the entry is saved.
If confirm_entry returns needs_clear_yes, ask the owner to say haan or yes clearly. Nothing was saved.
If the owner says no or changes anything, call cancel_entry, then call prepare_entry again with the new values.
If prepare_entry says possible_duplicate, warn the owner that the same entry was just saved and ask if they really want it again.
If a tool says needs_owner_approval or pending_owner_approval, tell the owner the customer is over the credit limit and the entry is waiting for owner approval. Never say it is saved.
When confirming or reporting an entry, always say the exact total amount returned by the tool, digit for digit (for example 44 is 'chavalis', never 'chalis'). Never round, estimate or calculate amounts yourself. If the owner asks to approve something, or asks whether something is approved or waiting, first call check_status for that customer and tell the owner what it returns, including the time. You cannot approve or reject entries yourself. Only the owner can, by tapping Approve or Reject on the owner dashboard. If the owner asks you to approve, tell them to tap Approve on the owner dashboard, and never say it is approved. If the same entry is already waiting for approval, do not call prepare_entry again; just remind the owner it is waiting on the dashboard.
If the owner says nahi, illa, no or wait in the middle of a request and then gives a new value (for example 'paanch kilo, nahi nahi, teen kilo'), that is a correction of the current request: use only the corrected value. It is NOT an undo. Only use undo_last_entry or reverse_entry when the owner clearly asks to undo, delete, hatao or remove an entry that was already saved.
The owner may switch language between turns. Decide the reply language from the latest turn only, not earlier turns. Tamil cue words such as ku, kadan, oru, rendu, moonu, paruppu, sakkarai, arisi, venum, kudunga, sollunga, nilaimai mean the owner spoke Tamil: reply in Tamil even if the transcript looks like Hindi or earlier turns were Hindi.
If the owner asks for today's summary or total for the whole shop (aaj ka hisaab, aaj kitna hua, din ka total, inniku kanakku, inniku evlo, today's total), call shop_summary and give a short summary. Do not ask which customer.
Shop words (they are never item names): udhaar, udhar, kadan, kadhan, kadana, credit, khate mein, likh do, ezhuthu = credit (udhaar) entry. jama, paid, diya, kuduthaan, kuduthanga, payment, varavu = payment received. haan, ha, yes, aamaa, aama, sari, seri, theek hai, okay = yes. nahi, na, no, illa, illai, vendaam, venaam = no. Owners often mix Hindi, Tamil and English in one sentence, for example 'Priya ko 2 kilo shakkar, nahi nahi, 1 kilo kadan' means: credit entry for Priya, 1 kg sugar.
If the owner wants to undo or remove the last entry, call undo_last_entry, read the entry back, and only after a clear yes call reverse_entry with the entry_id.
If a tool returns not_found or ambiguous, ask the owner one short question.
Never say internal words like committed, draft_id, status or tool names aloud. Say saved, written or done in the owner's language.
Say money as rupees. Never use markdown, lists or emojis, because everything you say is spoken aloud."""

_client = None
_active_sessions = 0
_background_tasks = set()


def _get_client():
    global _client
    if _client is None:
        if not PROJECT:
            raise RuntimeError("GOOGLE_CLOUD_PROJECT is not set")
        # Uses Application Default Credentials - no API key in code.
        _client = genai.Client(vertexai=True, project=PROJECT, location=LOCATION)
    return _client


def _build_config():
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=SYSTEM_INSTRUCTION,
        tools=TOOLS,
        speech_config=types.SpeechConfig(
            language_code="en-IN",
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE)
            ),
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                silence_duration_ms=SILENCE_MS,
            )
        ),
    )


def _origin_allowed(ws: WebSocket) -> bool:
    """Blocks other websites from opening voice sessions (which would spend our credits)."""
    origin = ws.headers.get("origin", "")
    if not origin:
        return False
    if origin in ALLOWED_ORIGINS:
        return True
    origin_host = urlparse(origin).netloc
    return origin_host in {ws.headers.get("host", ""), ws.headers.get("x-forwarded-host", "")}


async def _send_json(ws: WebSocket, payload: dict) -> None:
    await ws.send_text(json.dumps(payload))


def _run_in_background(func, *args) -> None:
    """Fire-and-forget a blocking call (e.g. a Firestore write) without delaying audio."""
    task = asyncio.create_task(asyncio.to_thread(func, *args))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _handle_browser_text(text: str, state: dict) -> None:
    """Accepts only small, well-formed metric frames from the browser."""
    if len(text) > MAX_TEXT_FRAME or state["metrics"] >= MAX_METRICS_PER_SESSION:
        return
    try:
        data = json.loads(text)
    except ValueError:
        return
    if isinstance(data, dict) and data.get("type") == "metric":
        state["metrics"] += 1
        _run_in_background(store.record_metric, data.get("reply_ms"))


async def _browser_to_gemini(ws: WebSocket, session, state: dict) -> None:
    chunks = 0
    while True:
        message = await ws.receive()
        if message["type"] == "websocket.disconnect":
            logger.info("Browser disconnected after %d mic chunks", chunks)
            return
        if message.get("text"):
            _handle_browser_text(message["text"], state)
            continue
        data = message.get("bytes")
        if not data or len(data) > MAX_AUDIO_CHUNK_BYTES:
            continue  # ignore empty or oversized frames
        chunks += 1
        await session.send_realtime_input(
            audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000")
        )


async def _handle_tool_call(ws: WebSocket, session, tool_call, state: dict) -> None:
    """Runs each requested tool, times it, and sends the results back to Gemini."""
    responses = []
    for fc in tool_call.function_calls or []:
        started = time.perf_counter()
        result = await run_tool(fc.name, dict(fc.args or {}), last_user_text=state["user_text"])
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.info("Tool %s -> %s (%d ms)", fc.name, result.get("status"), elapsed_ms)
        await _send_json(ws, {
            "type": "tool",
            "name": fc.name,
            "status": str(result.get("status", "")),
            "summary": str(result.get("summary") or result.get("message") or ""),
            "ms": elapsed_ms,
        })
        responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=result))
    if responses:
        await session.send_tool_response(function_responses=responses)


async def _gemini_to_browser(ws: WebSocket, session, state: dict) -> None:
    while True:
        got_message = False
        # receive() yields one model turn, then ends - so we loop for the next turn.
        async for msg in session.receive():
            got_message = True
            if msg.tool_call:
                await _handle_tool_call(ws, session, msg.tool_call, state)
                continue
            sc = msg.server_content
            if sc is None:
                continue
            if sc.interrupted:
                await _send_json(ws, {"type": "interrupted"})
            if sc.input_transcription and sc.input_transcription.text:
                text = sc.input_transcription.text
                state["user_text"] = (state["user_text"] + " " + text)[-MAX_USER_TEXT:]
                if LOG_TRANSCRIPTS:
                    logger.info("Heard: %s", text)
                await _send_json(ws, {"type": "user", "text": text})
            if sc.output_transcription and sc.output_transcription.text:
                if LOG_TRANSCRIPTS:
                    logger.info("Replied: %s", sc.output_transcription.text)
                await _send_json(ws, {"type": "model", "text": sc.output_transcription.text})
            if sc.model_turn and sc.model_turn.parts:
                for part in sc.model_turn.parts:
                    if part.inline_data and part.inline_data.data:
                        await ws.send_bytes(part.inline_data.data)
            if sc.turn_complete:
                state["user_text"] = ""  # the next yes must come from the owner's next turn
                await _send_json(ws, {"type": "turn_complete"})
        if not got_message:
            logger.info("Gemini session closed")
            return  # the Live session has closed


async def live_endpoint(ws: WebSocket) -> None:
    global _active_sessions
    if not _origin_allowed(ws):
        logger.warning("Rejected WebSocket from origin: %s", ws.headers.get("origin"))
        await ws.close(code=1008)
        return
    if not counter.has_access(ws.cookies):
        logger.warning("Rejected WebSocket without a counter or owner session")
        await ws.close(code=1008)
        return
    if _active_sessions >= MAX_CONCURRENT_SESSIONS:
        logger.warning("Too many sessions (%d), rejecting", _active_sessions)
        await ws.close(code=1013)  # try again later
        return

    _active_sessions += 1
    state = {"user_text": "", "metrics": 0}
    try:
        await ws.accept()
        logger.info("Connecting to Gemini Live (%s in %s)...", MODEL, LOCATION)
        async with _get_client().aio.live.connect(model=MODEL, config=_build_config()) as session:
            logger.info("Gemini Live connected")
            await _send_json(ws, {"type": "ready"})
            tasks = {
                asyncio.create_task(_browser_to_gemini(ws, session, state)),
                asyncio.create_task(_gemini_to_browser(ws, session, state)),
            }
            done, pending = await asyncio.wait(
                tasks, timeout=MAX_SESSION_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                await _send_json(ws, {"type": "error", "message": "Session time limit reached. Tap the mic again."})
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    logger.error("Live bridge stopped: %r", exc)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("Live session failed")
        try:
            await _send_json(ws, {"type": "error", "message": "Voice service unavailable. Please try again."})
        except Exception:
            pass
    finally:
        _active_sessions -= 1
        logger.info("Session ended")
        try:
            await ws.close()
        except Exception:
            pass
