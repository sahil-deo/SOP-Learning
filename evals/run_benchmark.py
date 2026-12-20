"""Comprehensive benchmark suite for SOP Learning (API/local + live Gemini 4 / TTS / Live API).

Runs in an isolated temporary directory so data/store.json is never touched.
Outputs structured JSON metrics for benchmark.md.
"""
import asyncio
import concurrent.futures
import io
import json
import os
import platform
import statistics
import sys
import tempfile
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_tmpdir = tempfile.TemporaryDirectory()
os.environ["LOCAL_DATA_PATH"] = os.path.join(_tmpdir.name, "bench_store.json")
os.environ["APP_ENV"] = "development"

from fastapi.testclient import TestClient

from app import ai, config, extract, learning, main, workflows
from app.auth import hash_password, make_token
from app.store import store


def _stats_ms(samples_s: list[float]) -> dict:
    ms = sorted(s * 1000.0 for s in samples_s)
    n = len(ms)
    p95_idx = min(n - 1, max(0, int(round(0.95 * (n - 1)))))
    return {
        "n": n,
        "min_ms": round(ms[0], 2),
        "p50_ms": round(statistics.median(ms), 2),
        "avg_ms": round(statistics.mean(ms), 2),
        "p95_ms": round(ms[p95_idx], 2),
        "max_ms": round(ms[-1], 2),
    }


def _time_fn(fn, n: int) -> dict:
    # Warmup 1 call
    fn()
    samples = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - t0)
    return _stats_ms(samples)


def bench_live_pipeline(admin: dict, emp: dict) -> dict:
    v1_bytes = open(os.path.join(ROOT, "samples", "expense-reimbursement-v1.md"), "rb").read()
    v2_bytes = open(os.path.join(ROOT, "samples", "expense-reimbursement-v2.md"), "rb").read()

    def _run_publish(label, data, prev_sop):
        timings = {"extract_text_ms": 0.0, "extract_concepts_s": 0.0, "generate_questions_s": 0.0, "lessons_s": []}
        t_total = time.perf_counter()

        t0 = time.perf_counter()
        content = extract.extract_text(label, data)
        timings["extract_text_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

        prev = learning.latest_version(prev_sop) if prev_sop else None
        number = prev_sop["latest_version"] + 1 if prev_sop else 1
        sop = prev_sop or {
            "id": "bench_sop", "title": "Expense Reimbursement", "category": "Finance",
            "latest_version": 0, "created_at": learning.now(),
        }

        t0 = time.perf_counter()
        raw_concepts = ai.extract_concepts(sop["title"], content, prev["concepts"] if prev else [])
        timings["extract_concepts_s"] = round(time.perf_counter() - t0, 2)
        concepts, removed = learning.normalize_concepts(raw_concepts, prev["concepts"] if prev else [], number)

        fresh = [c for c in concepts if c["status"] != "unchanged"]
        t0 = time.perf_counter()
        generated = ai.generate_questions(sop["title"], fresh, config.QUESTIONS_PER_CONCEPT) if fresh else {}
        timings["generate_questions_s"] = round(time.perf_counter() - t0, 2)
        questions = learning.build_questions(generated, concepts, prev["questions"] if prev else [])

        new_lessons = {}
        missing = [c for c in fresh if not store.get("lessons", workflows._lesson_id(sop["id"], c))]
        t_lessons_wall = time.perf_counter()
        if missing:
            def _gen_one(c):
                t_c = time.perf_counter()
                txt = ai.write_lesson(sop["title"], c)
                return c, txt, round(time.perf_counter() - t_c, 2)

            workers = min(config.LESSON_WORKERS, len(missing))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                for c, txt, dt in pool.map(_gen_one, missing):
                    timings["lessons_s"].append(dt)
                    new_lessons[workflows._lesson_id(sop["id"], c)] = {"sop_id": sop["id"], "text": txt}
        lessons_wall_s = round(time.perf_counter() - t_lessons_wall, 2)

        sop = learning.save_version(sop, number, content, concepts, questions, removed)
        for lid, lesson in new_lessons.items():
            store.put("lessons", lid, lesson)

        timings["total_s"] = round(time.perf_counter() - t_total, 2)
        timings["concepts_total"] = len(concepts)
        timings["concepts_changed"] = sum(1 for c in concepts if c["status"] == "changed")
        timings["concepts_unchanged"] = sum(1 for c in concepts if c["status"] == "unchanged")
        timings["concepts_added"] = sum(1 for c in concepts if c["status"] == "added")
        timings["concepts_removed"] = len(removed)
        timings["questions_total"] = len(questions)
        timings["lessons_generated"] = len(timings["lessons_s"])
        timings["lessons_wall_s"] = lessons_wall_s
        timings["lessons_total_s"] = round(sum(timings["lessons_s"]), 2)
        timings["lesson_avg_s"] = round(statistics.mean(timings["lessons_s"]), 2) if timings["lessons_s"] else 0.0
        timings["llm_calls"] = 2 + len(timings["lessons_s"])  # extract + questions + lessons
        return sop, timings

    sop_v1, v1_stats = _run_publish("expense-reimbursement-v1.md", v1_bytes, None)
    sop_v2, v2_stats = _run_publish("expense-reimbursement-v2.md", v2_bytes, sop_v1)

    # Live TTS cold synthesis
    ver2 = learning.latest_version(sop_v2)
    first_key = ver2["concepts"][0]["key"]
    t0 = time.perf_counter()
    wav_bytes = workflows.get_lesson_audio(sop_v2, first_key)
    tts_cold_s = round(time.perf_counter() - t0, 2)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        audio_dur_s = round(wf.getnframes() / float(wf.getframerate()), 2)
        sample_rate = wf.getframerate()

    tts_stats = {
        "model": config.GEMINI_TTS_MODEL,
        "voice": config.GEMINI_TTS_VOICE,
        "cold_s": tts_cold_s,
        "wav_bytes": len(wav_bytes),
        "audio_duration_s": audio_dur_s,
        "sample_rate_hz": sample_rate,
        "rtf": round(tts_cold_s / max(0.01, audio_dur_s), 3),
    }

    # Live Voice Tutor (gemini-4-live) connect + TTFA (bounded by 20s timeout)
    try:
        live_stats = asyncio.run(asyncio.wait_for(_bench_live_voice(sop_v2, ver2["concepts"][0]), timeout=20))
    except Exception as e:
        live_stats = {"model": config.GEMINI_LIVE_MODEL, "error": f"{type(e).__name__}: {e}"}
    return {"v1": v1_stats, "v2": v2_stats, "tts": tts_stats, "live": live_stats, "sop": sop_v2, "first_key": first_key}


async def _bench_live_voice(sop: dict, concept: dict) -> dict:
    from google.genai import types
    from app import live

    lesson = store.get("lessons", workflows._lesson_id(sop["id"], concept))
    client = ai.get_v1beta_client()
    live_cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=config.GEMINI_TTS_VOICE)
            )
        ),
        thinking_config=types.ThinkingConfig(thinking_level="MINIMAL"),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        system_instruction=live.build_tutor_instruction(sop, concept, lesson["text"] if lesson else ""),
    )
    t_conn = time.perf_counter()
    async with client.aio.live.connect(model=config.GEMINI_LIVE_MODEL, config=live_cfg) as session:
        connect_ms = round((time.perf_counter() - t_conn) * 1000.0, 1)
        t_ask = time.perf_counter()
        await session.send_realtime_input(text="Give me a one-sentence summary of this rule.")
        ttfa_ms = None
        audio_bytes = 0
        async for resp in session.receive():
            sc = getattr(resp, "server_content", None)
            if not sc:
                continue
            turn = getattr(sc, "model_turn", None)
            if turn and getattr(turn, "parts", None):
                for part in turn.parts:
                    inline = getattr(part, "inline_data", None)
                    if inline and inline.data:
                        if ttfa_ms is None:
                            ttfa_ms = round((time.perf_counter() - t_ask) * 1000.0, 1)
                        audio_bytes += len(inline.data)
            if getattr(sc, "turn_complete", False):
                break
        turn_ms = round((time.perf_counter() - t_ask) * 1000.0, 1)
    return {
        "model": config.GEMINI_LIVE_MODEL,
        "connect_ms": connect_ms,
        "ttfa_ms": ttfa_ms,
        "full_turn_ms": turn_ms,
        "audio_bytes": audio_bytes,
    }


def bench_api(admin: dict, emp: dict, sop: dict, first_key: str) -> dict:
    emp_h = {"Authorization": f"Bearer {make_token(emp)}"}
    admin_h = {"Authorization": f"Bearer {make_token(admin)}"}
    ver = learning.latest_version(sop)
    q_by_id = {q["id"]: q for q in ver["questions"]}

    with TestClient(main.app) as client:
        res = {}
        res["healthz"] = _time_fn(lambda: client.get("/healthz"), 50)
        res["login_pbkdf2"] = _time_fn(
            lambda: client.post("/api/auth/login", json={
                "org_id": config.ORG_ID, "email": emp["email"], "password": "benchpassword",
            }),
            10,
        )
        res["admin_list_sops"] = _time_fn(lambda: client.get("/api/admin/sops", headers=admin_h), 50)
        res["employee_list_sops"] = _time_fn(lambda: client.get("/api/employee/sops", headers=emp_h), 50)
        res["cached_course_post"] = _time_fn(
            lambda: client.post(f"/api/employee/sops/{sop['id']}/course", headers=emp_h), 50
        )
        res["cached_audio_get"] = _time_fn(
            lambda: client.get(f"/api/employee/sops/{sop['id']}/lessons/{first_key}/audio", headers=emp_h), 30
        )

        def start_and_submit():
            a = client.get(f"/api/employee/sops/{sop['id']}/assessment", headers=emp_h).json()
            # Keep 1 question wrong so needed_concepts stays non-empty for repeated iterations
            answers = {}
            for i, q in enumerate(a["questions"]):
                orig = q_by_id[q["id"]]
                answers[q["id"]] = (orig["answer_index"] + 1) % len(orig["options"]) if i == 0 else orig["answer_index"]
            client.post(
                f"/api/employee/sops/{sop['id']}/assessment", headers=emp_h,
                json={"session_id": a["session_id"], "answers": answers},
            )

        res["assessment_start_and_grade"] = _time_fn(start_and_submit, 20)
        return res


if __name__ == "__main__":
    admin = {
        "id": "bench_admin", "email": "admin@bench.local", "name": "Bench Admin",
        "role": "admin", "password_hash": hash_password("benchadmin"), "created_at": learning.now(),
    }
    emp = {
        "id": "bench_emp", "email": "emp@bench.local", "name": "Bench Employee",
        "role": "employee", "password_hash": hash_password("benchpassword"), "created_at": learning.now(),
    }
    store.put("users", admin["id"], admin)
    store.put("users", emp["id"], emp)

    live_res = bench_live_pipeline(admin, emp)
    api_res = bench_api(admin, emp, live_res["sop"], live_res["first_key"])

    out = {
        "env": {
            "python": platform.python_version(),
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "ai_provider": config.AI_PROVIDER,
            "ai_model": config.AI_MODEL,
            "tts_model": config.GEMINI_TTS_MODEL,
            "live_model": config.GEMINI_LIVE_MODEL,
        },
        "api": api_res,
        "live": {k: live_res[k] for k in ("v1", "v2", "tts", "live")},
    }
    print(json.dumps(out, indent=2))
