"""Bridges the browser's microphone WebSocket to a Gemini Live API session on Vertex AI.

Browser -> server: binary frames of 16 kHz, 16-bit, mono PCM audio.
Server -> browser: binary frames of 24 kHz PCM audio from Gemini, plus JSON
text frames for transcripts and turn events.
"""
import asyncio
import json
import logging
import os
from urllib.parse import urlparse

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

logger = logging.getLogger("voiceops.live")

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
# Live API runs only in US/EU regions (not asia-south1, not "global").
LOCATION = os.environ.get("LIVE_LOCATION", "us-central1")
MODEL = os.environ.get("LIVE_MODEL", "gemini-3.8-live")
VOICE = os.environ.get("LIVE_VOICE", "Kore")  # female voice, matches the persona

# Cost and abuse guards for the public demo.
MAX_SESSION_SECONDS = int(os.environ.get("MAX_SESSION_SECONDS", "600"))
MAX_CONCURRENT_SESSIONS = int(os.environ.get("MAX_CONCURRENT_SESSIONS", "3"))
MAX_AUDIO_CHUNK_BYTES = 32000  # about 1 second of 16 kHz 16-bit mono audio
ALLOWED_ORIGINS = {
    o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()
}

SYSTEM_INSTRUCTION = """You are Khata Saathi, a friendly female voice assistant for a small Indian kirana shop owner.
The owner talks to you at a busy shop counter, often in Hinglish (Hindi mixed with English) or Tanglish (Tamil mixed with English).
Always reply in the same language mix the owner used.
Keep every reply short, one or two sentences, because the owner is busy with customers.
When the owner mentions an item, quantity, price or customer name, repeat it back clearly so they can confirm it.
If the owner corrects themselves mid-sentence, for example says five kilo and then says no three kilo, use only the corrected value.
If something is unclear, ask one short question instead of guessing.
Never use markdown, lists or emojis, because everything you say is spoken aloud."""

_client = None
_active_sessions = 0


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
        speech_config=types.SpeechConfig(
            language_code="en-IN",
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE)
            ),
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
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


async def _browser_to_gemini(ws: WebSocket, session) -> None:
    chunks = 0
    while True:
        message = await ws.receive()
        if message["type"] == "websocket.disconnect":
            logger.info("Browser disconnected after %d mic chunks", chunks)
            return
        data = message.get("bytes")
        if not data or len(data) > MAX_AUDIO_CHUNK_BYTES:
            continue  # ignore empty or oversized frames
        chunks += 1
        if chunks % 40 == 1:  # log about every 2 seconds
            logger.info("Mic audio flowing: %d chunks so far (%d bytes each)", chunks, len(data))
        await session.send_realtime_input(
            audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000")
        )


async def _gemini_to_browser(ws: WebSocket, session) -> None:
    while True:
        got_message = False
        # receive() yields one model turn, then ends - so we loop for the next turn.
        async for msg in session.receive():
            got_message = True
            sc = msg.server_content
            if sc is None:
                continue
            if sc.interrupted:
                logger.info("Gemini was interrupted")
                await _send_json(ws, {"type": "interrupted"})
            if sc.input_transcription and sc.input_transcription.text:
                logger.info("Gemini heard: %s", sc.input_transcription.text)
                await _send_json(ws, {"type": "user", "text": sc.input_transcription.text})
            if sc.output_transcription and sc.output_transcription.text:
                logger.info("Gemini replied: %s", sc.output_transcription.text)
                await _send_json(ws, {"type": "model", "text": sc.output_transcription.text})
            if sc.model_turn and sc.model_turn.parts:
                for part in sc.model_turn.parts:
                    if part.inline_data and part.inline_data.data:
                        await ws.send_bytes(part.inline_data.data)
            if sc.turn_complete:
                logger.info("Gemini turn complete")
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
    if _active_sessions >= MAX_CONCURRENT_SESSIONS:
        logger.warning("Too many sessions (%d), rejecting", _active_sessions)
        await ws.close(code=1013)  # try again later
        return

    _active_sessions += 1
    try:
        await ws.accept()
        logger.info("Connecting to Gemini Live (%s in %s)...", MODEL, LOCATION)
        async with _get_client().aio.live.connect(model=MODEL, config=_build_config()) as session:
            logger.info("Gemini Live connected")
            await _send_json(ws, {"type": "ready"})
            tasks = {
                asyncio.create_task(_browser_to_gemini(ws, session)),
                asyncio.create_task(_gemini_to_browser(ws, session)),
            }
            done, pending = await asyncio.wait(
                tasks, timeout=MAX_SESSION_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                await _send_json(ws, {"type": "error", "message": "Session time limit reached. Tap Start again."})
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
