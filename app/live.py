"""Real-time voice tutor backed by Gemini 4 Live (gemini-4-live) over WebSockets."""
import asyncio
from contextlib import asynccontextmanager
import json
import logging

from fastapi import WebSocket, WebSocketDisconnect

from . import ai, auth, config, learning, workflows
from .errors import AppError, report
from .store import store

log = logging.getLogger("sop.live")


def build_tutor_instruction(sop: dict, concept: dict, lesson_text: str) -> str:
    change_ctx = ""
    if concept.get("previous_text"):
        change_ctx = (
            f"\nPREVIOUS SOP WORDING: {concept['previous_text']}"
            f"\nWHAT CHANGED: {concept.get('change_note', '')}"
        )
    return (
        f'You are a friendly, concise voice tutor helping an employee understand one concept from the SOP "{sop["title"]}".\n'
        f"CONCEPT: {concept['title']}\n"
        f"CURRENT SOP SOURCE TEXT:\n{concept['source_text']}{change_ctx}\n\n"
        f"LESSON TEXT:\n{lesson_text}\n\n"
        "Rules:\n"
        "- Answer ONLY using facts from the SOP source text and lesson above. Never invent numbers, rules, or exceptions.\n"
        "- If the employee asks something outside this SOP, say it isn't covered in this SOP and suggest checking with their manager.\n"
        "- Keep spoken answers short (1-3 sentences), clear, and conversational.\n"
        "- You can quiz the employee informally if they ask for practice, without revealing official assessment answers."
    )


@asynccontextmanager
async def _connect_live(live_cfg):
    """Open a Live API session, transparently falling back from Vertex AI to Gemini API on connection failure."""
    primary_model = config.AUDIO_LIVE_MODEL
    try:
        primary_client = ai.get_v1beta_client()
        ctx = primary_client.aio.live.connect(model=primary_model, config=live_cfg)
        session = await ctx.__aenter__()
    except Exception as e:
        if config.AUDIO_AI_PROVIDER == "vertex" and config.GEMINI_API_KEY:
            log.warning("Vertex Live failed (%s); falling back to Gemini API (%s)", e, config.GEMINI_LIVE_MODEL)
            fb_client = ai.get_gemini_v1beta_fallback_client()
            async with fb_client.aio.live.connect(model=config.GEMINI_LIVE_MODEL, config=live_cfg) as fb_session:
                yield fb_session, config.GEMINI_LIVE_MODEL
            return
        raise
    try:
        yield session, primary_model
    finally:
        await ctx.__aexit__(None, None, None)


async def run_live_tutor(ws: WebSocket, sop_id: str, concept_key: str, token: str | None) -> None:
    """Authenticate an employee WebSocket and bridge audio/text with gemini-4-live."""
    await ws.accept()
    try:
        user = auth.user_from_token(token)
        if user["role"] != "employee":
            await ws.send_json({"type": "error", "message": "Only employees can use the voice tutor."})
            await ws.close(code=4403)
            return
    except AppError as e:
        await ws.send_json({"type": "error", "message": e.message})
        await ws.close(code=4401)
        return

    sop = store.get("sops", sop_id)
    if not sop:
        await ws.send_json({"type": "error", "message": "That SOP no longer exists."})
        await ws.close(code=4404)
        return

    version = learning.latest_version(sop)
    concept = next((c for c in version["concepts"] if c["key"] == concept_key), None)
    if not concept:
        await ws.send_json({"type": "error", "message": "That concept no longer exists."})
        await ws.close(code=4404)
        return

    lesson = store.get("lessons", workflows._lesson_id(sop["id"], concept))
    lesson_text = lesson["text"] if lesson else concept.get("source_text", "")

    try:
        from google.genai import types

        live_cfg = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=config.GEMINI_TTS_VOICE)
                )
            ),
            thinking_config=types.ThinkingConfig(thinking_level="MINIMAL"),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()
            ),
            system_instruction=build_tutor_instruction(sop, concept, lesson_text),
        )

        async with _connect_live(live_cfg) as (session, active_model):
            await ws.send_json({"type": "ready", "model": active_model, "concept": concept["title"]})

            async def client_to_gemini():
                while True:
                    msg = await ws.receive()
                    if msg["type"] == "websocket.disconnect":
                        break
                    if msg.get("bytes"):
                        await session.send_realtime_input(
                            audio=types.Blob(data=msg["bytes"], mime_type="audio/pcm;rate=16000")
                        )
                    elif msg.get("text"):
                        try:
                            payload = json.loads(msg["text"])
                        except json.JSONDecodeError:
                            continue
                        kind = payload.get("type")
                        if kind == "text" and payload.get("text", "").strip():
                            await session.send_realtime_input(text=payload["text"].strip())
                        elif kind == "audio_end":
                            await session.send_realtime_input(audio_stream_end=True)

            async def gemini_to_client():
                # google-genai's session.receive() stops after each completed turn,
                # so keep looping for multi-turn voice conversations until the session ends.
                while True:
                    got_any = False
                    async for response in session.receive():
                        got_any = True
                        sc = getattr(response, "server_content", None)
                        if not sc:
                            continue
                        if getattr(sc, "interrupted", False):
                            await ws.send_json({"type": "interrupted"})
                        in_t = getattr(sc, "input_transcription", None)
                        if in_t and getattr(in_t, "text", None):
                            await ws.send_json({"type": "input_transcript", "text": in_t.text})
                        out_t = getattr(sc, "output_transcription", None)
                        if out_t and getattr(out_t, "text", None):
                            await ws.send_json({"type": "output_transcript", "text": out_t.text})
                        turn = getattr(sc, "model_turn", None)
                        if turn and getattr(turn, "parts", None):
                            for part in turn.parts:
                                inline = getattr(part, "inline_data", None)
                                if inline and inline.data:
                                    await ws.send_bytes(inline.data)
                        if getattr(sc, "turn_complete", False):
                            await ws.send_json({"type": "turn_complete"})
                    if not got_any:
                        break

            t1 = asyncio.create_task(client_to_gemini())
            t2 = asyncio.create_task(gemini_to_client())
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
    except WebSocketDisconnect:
        return
    except Exception as e:
        err = report(e)
        try:
            await ws.send_json({"type": "error", "message": err.message, "hint": err.hint, "error_id": err.error_id})
            await ws.close(code=1011)
        except Exception:
            pass
