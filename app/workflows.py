"""Fixed-step workflows that drive the tool registry through a traced Run, reporting each stage as it starts."""
import concurrent.futures
import logging
import os
import threading
import uuid
from collections import Counter

from . import ai, config, learning, tools  # noqa: F401  (importing tools registers them)
from .audio_cache import audio_cache
from .errors import NotFound
from .harness import Run
from .store import store

log = logging.getLogger("sop.workflows")
_audio_lock = threading.Lock()


def _noop(_text: str) -> None:
    pass


def _model() -> str:
    return f"{config.AI_PROVIDER} · {config.AI_MODEL}"


def publish_sop(user: dict, title: str, filename: str | None, data: bytes | None, text: str,
                sop: dict | None = None, progress=_noop, category: str = "General") -> dict:
    """Create an SOP (sop=None) or add a new version to an existing one."""
    with Run("publish_sop" if sop is None else "publish_sop_version", user) as run:
        if data:
            progress(f"Reading {filename}")
            content = run.call("extract_text", filename=filename, data=data)
            progress(f"Read {len(content):,} characters of text from {filename}")
        else:
            content = text.strip()
            progress(f"Using the pasted text ({len(content):,} characters)")
        if not content:
            raise learning.UserError("There is no SOP text to process.", hint="Upload a file or paste the text.")

        prev = learning.latest_version(sop) if sop else None
        number = sop["latest_version"] + 1 if sop else 1
        cat = (category or "").strip() or "General"
        sop = sop or {"id": uuid.uuid4().hex[:10], "title": title, "category": cat, "latest_version": 0, "created_at": learning.now()}

        if prev:
            progress(f"Comparing with version {prev['version']} and identifying what changed")
        else:
            progress("Identifying the concepts in the SOP")
        result = run.call("extract_concepts", title=sop["title"], content=content,
                          prev_concepts=prev["concepts"] if prev else [])
        concepts, removed = learning.normalize_concepts(result, prev["concepts"] if prev else [], number)

        counts = Counter(c["status"] for c in concepts)
        summary = ", ".join(f"{n} {status}" for status, n in counts.items())
        progress(f"Found {len(concepts)} concepts ({summary}" + (f", {len(removed)} removed" if removed else "") + ")")

        fresh = [c for c in concepts if c["status"] != "unchanged"]
        if fresh:
            progress(f"Writing questions for {len(fresh)} concept{'s' if len(fresh) != 1 else ''}")
            generated = run.call("generate_questions", title=sop["title"], concepts=fresh)
        else:
            progress("Nothing changed, reusing the existing questions")
            generated = {}
        progress("Checking the generated questions")
        questions = learning.build_questions(generated, concepts, prev["questions"] if prev else [])

        missing_lessons = [c for c in fresh if not store.get("lessons", _lesson_id(sop["id"], c))]
        new_lessons = _generate_lessons_parallel(run, sop, missing_lessons, progress)

        progress(f"Saving version {number}")
        sop = run.call("save_sop_version", sop=sop, number=number, content=content, concepts=concepts,
                       questions=questions, removed=removed)
        for lid, lesson in new_lessons.items():
            store.put("lessons", lid, lesson)
        prewarm_lesson_audio_async(sop, fresh)
        return {"id": sop["id"], "version": number, "concepts": len(concepts)}


def _lesson_id(sop_id: str, concept: dict) -> str:
    return f"{sop_id}:{concept['last_changed_version']}:{concept['key']}"


def _generate_lessons_parallel(run: Run, sop: dict, concepts: list[dict], progress=_noop) -> dict[str, dict]:
    """Generate lessons concurrently with a bounded thread pool."""
    if not concepts:
        return {}
    workers = min(config.LESSON_WORKERS, len(concepts))
    progress(f"Writing {len(concepts)} lesson{'s' if len(concepts) != 1 else ''} in parallel")
    out: dict[str, dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {
            pool.submit(run.call, "write_lesson", sop_title=sop["title"], concept=c): c
            for c in concepts
        }
        for fut in concurrent.futures.as_completed(future_map):
            c = future_map[fut]
            out[_lesson_id(sop["id"], c)] = {"sop_id": sop["id"], "text": fut.result()}
    return out


def prewarm_lesson_audio_async(sop: dict, concepts: list[dict]) -> None:
    """Best-effort background TTS pre-warming after publish so first audio play hits cache."""
    if not config.PREWARM_TTS or not concepts:
        return
    if config.AUDIO_AI_PROVIDER == "vertex" and not config.GCP_PROJECT:
        return
    if config.AUDIO_AI_PROVIDER != "vertex" and not config.GEMINI_API_KEY:
        return

    sop_id = sop["id"]
    keys = [c["key"] for c in concepts]

    def _warm():
        for key in keys:
            fresh_sop = store.get("sops", sop_id)
            if not fresh_sop:
                return
            try:
                get_lesson_audio(fresh_sop, key)
            except Exception as e:
                log.warning("TTS prewarm skipped for %s/%s: %s", sop_id, key, e)
                return

    threading.Thread(target=_warm, daemon=True, name=f"tts-prewarm-{sop_id}").start()


def lesson_audio_key(sop_id: str, concept: dict) -> str:
    safe_key = learning.slugify(concept["key"])
    return f"{sop_id}_{concept['last_changed_version']}_{safe_key}.wav"


def lesson_audio_path(sop_id: str, concept: dict) -> str:
    return os.path.join(config.LOCAL_AUDIO_DIR, lesson_audio_key(sop_id, concept))


def get_lesson_audio(sop: dict, concept_key: str) -> bytes:
    """Return cached WAV narration for a concept lesson, synthesizing once if missing."""
    version = learning.latest_version(sop)
    concept = next((c for c in version["concepts"] if c["key"] == concept_key), None)
    if not concept:
        raise NotFound("That concept no longer exists in this SOP.")
    cache_key = lesson_audio_key(sop["id"], concept)
    cached = audio_cache.get(cache_key)
    if cached is not None:
        return cached

    lesson = store.get("lessons", _lesson_id(sop["id"], concept))
    if not lesson:
        lesson = {"sop_id": sop["id"], "text": ai.write_lesson(sop["title"], concept)}
        store.put("lessons", _lesson_id(sop["id"], concept), lesson)

    with _audio_lock:
        cached = audio_cache.get(cache_key)
        if cached is not None:
            return cached
        wav = ai.synthesize_speech(lesson["text"])
        audio_cache.put(cache_key, wav)
        return wav


def get_lesson_visual(sop: dict, concept_key: str) -> dict | None:
    """Return the cached visual record for a concept if one exists."""
    version = learning.latest_version(sop)
    concept = next((c for c in version["concepts"] if c["key"] == concept_key), None)
    if not concept:
        raise NotFound("That concept no longer exists in this SOP.")
    return store.get("visuals", _lesson_id(sop["id"], concept))


def generate_lesson_visual(sop: dict, concept_key: str, feedback: str | None = None, reset: bool = False) -> dict:
    """Generate or revise a concept's HTML/SVG visual and persist it under the concept's cache key."""
    version = learning.latest_version(sop)
    concept = next((c for c in version["concepts"] if c["key"] == concept_key), None)
    if not concept:
        raise NotFound("That concept no longer exists in this SOP.")
    lid = _lesson_id(sop["id"], concept)
    lesson = store.get("lessons", lid)
    lesson_text = lesson["text"] if lesson else concept.get("source_text", "")
    existing = None if reset else store.get("visuals", lid)
    current_html = existing["html"] if existing else None
    clean_feedback = (feedback or "").strip() or None

    html = ai.generate_visual(
        sop["title"],
        concept,
        lesson_text,
        current_html=current_html,
        feedback=clean_feedback,
    )
    record = {
        "sop_id": sop["id"],
        "concept_key": concept["key"],
        "version": concept["last_changed_version"],
        "html": html,
        "updated_at": learning.now(),
    }
    store.put("visuals", lid, record)
    return store.get("visuals", lid)


def delete_lesson_visual(sop: dict, concept_key: str) -> None:
    version = learning.latest_version(sop)
    concept = next((c for c in version["concepts"] if c["key"] == concept_key), None)
    if not concept:
        raise NotFound("That concept no longer exists in this SOP.")
    store.delete("visuals", _lesson_id(sop["id"], concept))


def _course_mode(user_id: str, sop: dict, concepts: list[dict]) -> str:
    if not store.list("mastery", user_id=user_id, sop_id=sop["id"]):
        return "learn"
    states = learning.concept_states(user_id, sop, learning.latest_version(sop))
    if any(states.get(c["key"]) == "pending" for c in concepts):
        return "update"
    return "remediation"


def _course_concepts(user_id: str, sop: dict) -> tuple[list[dict], str]:
    """Pick concepts to teach: all pending + failed concepts (new SOP, update + forgotten gaps, or remediation)."""
    concepts = learning.needed_concepts(user_id, sop, wanted=("pending", "failed"))
    return concepts, _course_mode(user_id, sop, concepts)


def _course_payload(user: dict, sop: dict, version: int, concepts: list[dict], mode: str,
                    mastery: dict, lessons_by_key: dict[str, dict]) -> dict:
    lessons = []
    for c in concepts:
        vis = store.get("visuals", _lesson_id(sop["id"], c))
        lessons.append({
            "concept_key": c["key"], "title": c["title"], "status": c["status"],
            "change_note": c["change_note"], "text": lessons_by_key[c["key"]]["text"],
            "visual_html": vis["html"] if vis else None,
            "missed": [{"question": m["question"], "your_answer": m.get("your_answer")}
                       for m in mastery.get(c["key"], {}).get("missed", [])],
        })
    return {"sop_id": sop["id"], "title": sop["title"], "version": version, "mode": mode, "lessons": lessons,
            "progress": learning.sop_progress(user["id"], sop)}


def cached_course(user: dict, sop: dict) -> dict | None:
    """Return the course immediately if every needed lesson is already cached, else None."""
    concepts, mode = _course_concepts(user["id"], sop)
    lessons_by_key = {}
    for c in concepts:
        lesson = store.get("lessons", _lesson_id(sop["id"], c))
        if not lesson:
            return None
        lessons_by_key[c["key"]] = lesson
    mastery = {m["concept_key"]: m for m in store.list("mastery", user_id=user["id"], sop_id=sop["id"])}
    version = learning.latest_version(sop)["version"]
    return _course_payload(user, sop, version, concepts, mode, mastery, lessons_by_key)


def build_course(user: dict, sop: dict, progress=_noop) -> dict:
    """Curated course: full SOP (learn), updated + forgotten concepts (update), or failed concepts (remediation)."""
    with Run("build_course", user) as run:
        progress("Checking which concepts to include in your course")
        concepts = run.call("compute_needed_concepts", user_id=user["id"], sop=sop, wanted=("pending", "failed"))
        mode = _course_mode(user["id"], sop, concepts)
        mastery = {m["concept_key"]: m for m in store.list("mastery", user_id=user["id"], sop_id=sop["id"])}
        version = learning.latest_version(sop)["version"]
        lessons_by_key = {}
        missing = []
        for c in concepts:
            lesson = store.get("lessons", _lesson_id(sop["id"], c))
            if lesson:
                lessons_by_key[c["key"]] = lesson
            else:
                missing.append(c)
        if missing:
            generated = _generate_lessons_parallel(run, sop, missing, progress)
            for c in missing:
                lid = _lesson_id(sop["id"], c)
                store.put("lessons", lid, generated[lid])
                lessons_by_key[c["key"]] = generated[lid]
        return _course_payload(user, sop, version, concepts, mode, mastery, lessons_by_key)
