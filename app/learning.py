"""Deterministic learning logic: concept diffs, mastery, assessments, grading. No LLM calls in here."""
import random
import re
import uuid
from datetime import datetime, timezone

from . import config
from .audio_cache import audio_cache
from .errors import AIBadOutput, UserError
from .store import store


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(text) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-") or "concept"


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# ---------- SOP versions ----------

def latest_version(sop: dict) -> dict:
    return store.get("sop_versions", f"{sop['id']}:{sop['latest_version']}")


def normalize_concepts(result: dict, prev_concepts: list[dict], number: int) -> tuple[list[dict], list[str]]:
    """Clean the model's concept list. last_changed_version is what makes old mastery carry over."""
    prev_by_key = {c["key"]: c for c in prev_concepts}
    concepts, seen = [], set()
    for raw in result.get("concepts", []):
        key = slugify(raw.get("key") or raw.get("title") or "")
        if key in seen:
            continue
        seen.add(key)
        old = prev_by_key.get(key)
        status = raw.get("status") if raw.get("status") in ("added", "changed", "unchanged") else "added"
        if old is None:
            status = "added"
        elif status == "added":
            status = "changed"
        concepts.append({
            "key": key,
            "title": raw.get("title") or key,
            "summary": raw.get("summary", ""),
            "source_text": raw.get("source_text", ""),
            "status": status,
            "change_note": raw.get("change_note", "") if status == "changed" else "",
            "previous_text": old["source_text"] if status == "changed" else None,
            "last_changed_version": old["last_changed_version"] if status == "unchanged" else number,
        })
    if not concepts:
        raise AIBadOutput("The AI couldn't find any concepts in this document.", hint="Make sure the file contains the SOP text, then try again.")
    return concepts, [k for k in prev_by_key if k not in seen]


def build_questions(generated: dict, concepts: list[dict], prev_questions: list[dict]) -> list[dict]:
    """Carry over questions for unchanged concepts and validate the newly generated ones."""
    unchanged = {c["key"] for c in concepts if c["status"] == "unchanged"}
    fresh = {c["key"] for c in concepts if c["status"] != "unchanged"}
    questions = [q for q in prev_questions if q["concept_key"] in unchanged]
    for q in generated.get("questions", []):
        options, index, key = q.get("options", []), q.get("answer_index"), slugify(q.get("concept_key", ""))
        if key in fresh and q.get("question") and len(options) >= 2 and _is_int(index) and 0 <= index < len(options):
            questions.append({"id": uuid.uuid4().hex[:8], "concept_key": key, "question": q["question"],
                              "options": options, "answer_index": index, "explanation": q.get("explanation", "")})
    short = [c["title"] for c in concepts
             if sum(q["concept_key"] == c["key"] for q in questions) < config.QUESTIONS_SHOWN]
    if short:
        raise AIBadOutput("The AI didn't write enough questions for every concept.", detail=f"short: {', '.join(short)}")
    return questions


def save_version(sop: dict, number: int, content: str, concepts: list, questions: list, removed: list) -> dict:
    store.put("sop_versions", f"{sop['id']}:{number}", {
        "sop_id": sop["id"], "version": number, "content": content, "concepts": concepts,
        "questions": questions, "removed": removed, "created_at": now(),
    })
    sop = {**sop, "latest_version": number}
    store.put("sops", sop["id"], sop)
    return sop


def delete_sop(sop: dict) -> None:
    for n in range(1, sop["latest_version"] + 1):
        store.delete("sop_versions", f"{sop['id']}:{n}")
    for col in ("mastery", "attempts", "lessons", "visuals", "assessments"):
        for doc in store.list(col, sop_id=sop["id"]):
            store.delete(col, doc["id"])
    audio_cache.delete_prefix(f"{sop['id']}_")
    store.delete("sops", sop["id"])


def delete_user(user: dict) -> None:
    for col in ("mastery", "attempts", "assessments"):
        for doc in store.list(col, user_id=user["id"]):
            store.delete(col, doc["id"])
    store.delete("users", user["id"])


# ---------- mastery ----------

def concept_states(user_id: str, sop: dict, version: dict) -> dict:
    """mastered: passed on the current wording. failed: failed on it. pending: not assessed since it last changed."""
    mastery = {m["concept_key"]: m for m in store.list("mastery", user_id=user_id, sop_id=sop["id"])}
    states = {}
    for c in version["concepts"]:
        m = mastery.get(c["key"])
        if m and m["version"] >= c["last_changed_version"]:
            states[c["key"]] = "mastered" if m["passed"] else "failed"
        else:
            states[c["key"]] = "pending"
    return states


def needed_concepts(user_id: str, sop: dict, wanted: tuple = ("pending", "failed")) -> list[dict]:
    version = latest_version(sop)
    states = concept_states(user_id, sop, version)
    return [c for c in version["concepts"] if states[c["key"]] in wanted]


def stale_mastered_concepts(user_id: str, sop: dict, version: dict) -> list[dict]:
    """Existing unchanged concepts mastered on an older SOP version, eligible for a retention pre-assessment."""
    mastery = {m["concept_key"]: m for m in store.list("mastery", user_id=user_id, sop_id=sop["id"])}
    states = concept_states(user_id, sop, version)
    return [
        c for c in version["concepts"]
        if states[c["key"]] == "mastered" and mastery[c["key"]]["version"] < version["version"]
    ]


def sop_progress(user_id: str, sop: dict) -> dict:
    version = latest_version(sop)
    states = list(concept_states(user_id, sop, version).values())
    has_history = bool(store.list("mastery", user_id=user_id, sop_id=sop["id"]))
    pending = states.count("pending")
    stale = len(stale_mastered_concepts(user_id, sop, version)) if has_history and pending > 0 else 0
    return {"sop_id": sop["id"], "title": sop["title"], "category": sop.get("category") or "General",
            "version": sop["latest_version"], "total": len(states),
            "mastered": states.count("mastered"), "failed": states.count("failed"), "pending": pending,
            "has_history": has_history, "stale_mastered": stale, "needs_preassessment": stale > 0}


# ---------- assessments ----------

def start_assessment(user_id: str, sop: dict, kind: str = "assess") -> dict:
    """Pick a rotating sample of questions and remember exactly what was served.

    kind="pre" tests existing unchanged concepts mastered on an earlier SOP version (retention check).
    kind="assess" tests pending + failed concepts on the current version.
    """
    version = latest_version(sop)
    targets = stale_mastered_concepts(user_id, sop, version) if kind == "pre" else needed_concepts(user_id, sop)
    seen = {m["concept_key"]: set(m.get("seen", [])) for m in store.list("mastery", user_id=user_id, sop_id=sop["id"])}
    served = []
    for c in targets:
        pool = [q for q in version["questions"] if q["concept_key"] == c["key"]]
        random.shuffle(pool)
        pool.sort(key=lambda q: q["id"] in seen.get(c["key"], set()))  # unseen questions first
        served += pool[:config.QUESTIONS_SHOWN]
    session = None
    if served:
        session = uuid.uuid4().hex[:12]
        store.put("assessments", session, {"user_id": user_id, "sop_id": sop["id"], "version": version["version"],
                                           "kind": kind, "question_ids": [q["id"] for q in served], "submitted": False})
    titles = {c["key"]: c["title"] for c in version["concepts"]}
    return {"session_id": session, "sop_id": sop["id"], "title": sop["title"], "version": version["version"],
            "kind": kind,
            "questions": [{"id": q["id"], "concept_title": titles[q["concept_key"]], "question": q["question"],
                           "options": q["options"]} for q in served]}


def submit_assessment(user_id: str, sop: dict, session_id: str, answers: dict) -> dict:
    session = store.get("assessments", session_id)
    if not session or session["user_id"] != user_id or session["sop_id"] != sop["id"]:
        raise UserError("We couldn't find that assessment.", hint="Go back and start it again.")
    if session["submitted"]:
        raise UserError("This assessment was already submitted.", hint="Go back and start a new one.")
    version = latest_version(sop)
    if session["version"] != version["version"]:
        raise UserError("This SOP was updated while you were answering.", hint="Please start the assessment again.")

    questions = {q["id"]: q for q in version["questions"]}
    titles = {c["key"]: c["title"] for c in version["concepts"]}
    by_concept: dict[str, list] = {}
    for qid in session["question_ids"]:
        q = questions[qid]
        by_concept.setdefault(q["concept_key"], []).append(q)
    old_seen = {m["concept_key"]: m.get("seen", []) for m in store.list("mastery", user_id=user_id, sop_id=sop["id"])}

    results = []
    for key, qs in by_concept.items():
        missed = []
        for q in qs:
            given = answers.get(q["id"])
            if not _is_int(given) or given != q["answer_index"]:
                missed.append({"question": q["question"],
                               "your_answer": q["options"][given] if _is_int(given) and 0 <= given < len(q["options"]) else None})
        score = (len(qs) - len(missed)) / len(qs)
        passed = score >= config.PASS_THRESHOLD
        store.put("mastery", f"{user_id}:{sop['id']}:{key}", {
            "user_id": user_id, "sop_id": sop["id"], "concept_key": key, "version": version["version"],
            "score": score, "passed": passed, "missed": missed, "updated_at": now(),
            "seen": sorted(set(old_seen.get(key, [])) | {q["id"] for q in qs}),
        })
        results.append({"concept_key": key, "concept_title": titles[key], "score": score, "passed": passed, "missed": missed})

    session["submitted"] = True
    store.put("assessments", session_id, session)
    store.put("attempts", uuid.uuid4().hex[:10], {
        "user_id": user_id, "sop_id": sop["id"], "version": version["version"], "created_at": now(),
        "results": [{"concept_key": r["concept_key"], "score": r["score"], "passed": r["passed"]} for r in results]})
    return {"sop_id": sop["id"], "kind": session.get("kind", "assess"), "results": results,
            "progress": sop_progress(user_id, sop)}


# ---------- profiles ----------

def employee_profile(user: dict) -> dict:
    sops, titles = [], {}
    for sop in sorted(store.list("sops"), key=lambda s: s["created_at"]):
        version = latest_version(sop)
        states = concept_states(user["id"], sop, version)
        titles[sop["id"]] = sop["title"]
        sops.append({**sop_progress(user["id"], sop), "concepts": [
            {"key": c["key"], "title": c["title"], "state": states[c["key"]]} for c in version["concepts"]]})
    attempts = sorted(store.list("attempts", user_id=user["id"]), key=lambda a: a["created_at"], reverse=True)
    return {"sops": sops, "attempts": [
        {"sop_title": titles.get(a["sop_id"], "(deleted SOP)"), "version": a["version"], "created_at": a["created_at"],
         "passed": sum(r["passed"] for r in a["results"]), "total": len(a["results"])} for a in attempts[:20]]}
