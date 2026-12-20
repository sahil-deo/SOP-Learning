"""End-to-end evaluation suite for SOP Learning (unit/runtime checks + live Gemini AI quality evals).

Runs against an isolated temporary store so data/store.json is never modified.
"""
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_tmpdir = tempfile.TemporaryDirectory()
os.environ["LOCAL_DATA_PATH"] = os.path.join(_tmpdir.name, "eval_store.json")
os.environ["APP_ENV"] = "development"

from app import ai, config, learning, workflows
from app.auth import hash_password
from app.store import store


def _record(results, name, passed, detail, elapsed_s=0.0):
    results.append({"name": name, "passed": bool(passed), "detail": detail, "elapsed_s": round(elapsed_s, 2)})


def run_unit_suite():
    t0 = time.time()
    suite = unittest.defaultTestLoader.discover(os.path.join(ROOT, "tests"))
    buf = io.StringIO()
    runner = unittest.TextTestRunner(stream=buf, verbosity=1)
    res = runner.run(suite)
    return {
        "total": res.testsRun,
        "passed": res.testsRun - len(res.failures) - len(res.errors),
        "failed": len(res.failures) + len(res.errors),
        "elapsed_s": round(time.time() - t0, 2),
    }


def run_live_evals():
    results = []
    admin = {
        "id": "eval_admin", "email": "admin@eval.local", "name": "Eval Admin",
        "role": "admin", "password_hash": hash_password("admin123"), "created_at": learning.now(),
    }
    emp = {
        "id": "eval_emp", "email": "emp@eval.local", "name": "Eval Employee",
        "role": "employee", "password_hash": hash_password("emp12345"), "created_at": learning.now(),
    }
    store.put("users", admin["id"], admin)
    store.put("users", emp["id"], emp)

    v1_path = os.path.join(ROOT, "samples", "expense-reimbursement-v1.md")
    v2_path = os.path.join(ROOT, "samples", "expense-reimbursement-v2.md")
    v1_bytes = open(v1_path, "rb").read()
    v2_bytes = open(v2_path, "rb").read()

    # Eval 1-3: Publish v1 (concept extraction, MCQ generation, lesson pre-generation)
    t0 = time.time()
    pub1 = workflows.publish_sop(admin, "Expense Reimbursement", "expense-reimbursement-v1.md", v1_bytes, "", None, category="Finance")
    t_v1 = time.time() - t0

    sop = store.get("sops", pub1["id"])
    ver1 = learning.latest_version(sop)
    c1 = ver1["concepts"]
    q1 = ver1["questions"]

    # Eval 1: Concept extraction count & grounding
    non_empty_src = sum(1 for c in c1 if len(c.get("source_text", "").strip()) >= 20)
    ok_concepts = 5 <= len(c1) <= 12 and non_empty_src == len(c1)
    _record(results, "v1 Concept Extraction", ok_concepts,
            f"{len(c1)} concepts extracted (expected 5-12), {non_empty_src}/{len(c1)} grounded with source_text", t_v1)

    # Eval 2: Question pool quality
    per_concept_counts = [sum(1 for q in q1 if q["concept_key"] == c["key"]) for c in c1]
    valid_mcqs = sum(
        1 for q in q1
        if len(q["options"]) == 4 and len(set(q["options"])) == 4
        and isinstance(q["answer_index"], int) and not isinstance(q["answer_index"], bool)
        and 0 <= q["answer_index"] < 4 and q.get("explanation")
    )
    ok_q = min(per_concept_counts) >= config.QUESTIONS_SHOWN and valid_mcqs == len(q1)
    _record(results, "v1 Question Pool Quality", ok_q,
            f"{len(q1)} total MCQs (min/concept={min(per_concept_counts)}, max={max(per_concept_counts)}), {valid_mcqs}/{len(q1)} valid 4-option MCQs")

    # Eval 3: Pre-generated lessons quality (cached, plain text, Remember: line)
    lessons_v1 = [store.get("lessons", workflows._lesson_id(sop["id"], c)) for c in c1]
    present = sum(1 for l in lessons_v1 if l and l.get("text"))
    has_remember = sum(1 for l in lessons_v1 if l and any(line.strip().lower().startswith("remember:") for line in l["text"].splitlines()))
    no_md = sum(1 for l in lessons_v1 if l and not re.search(r"(^|\n)\s*(#{1,6}\s|\*\*|```)", l["text"]))
    word_counts = [len(l["text"].split()) for l in lessons_v1 if l]
    avg_words = round(sum(word_counts) / max(1, len(word_counts)))
    ok_lessons = present == len(c1) and has_remember == len(c1) and no_md >= len(c1) - 1
    _record(results, "v1 Pre-generated Lessons", ok_lessons,
            f"{present}/{len(c1)} cached, {has_remember}/{len(c1)} end with 'Remember:', {no_md}/{len(c1)} plain text, avg {avg_words} words")

    # Eval 4: Blank-slate employee instant cached course (0 LLM calls)
    t0 = time.time()
    cached = workflows.cached_course(emp, sop)
    ok_instant = cached is not None and cached["mode"] == "learn" and len(cached["lessons"]) == len(c1)
    _record(results, "Blank-Slate Instant Course", ok_instant,
            f"mode={cached['mode'] if cached else None}, {len(cached['lessons']) if cached else 0} lessons served from cache",
            time.time() - t0)

    # Simulate employee mastering all v1 concepts
    a1 = learning.start_assessment(emp["id"], sop, kind="assess")
    q_by_id = {q["id"]: q for q in ver1["questions"]}
    perfect_answers = {q["id"]: q_by_id[q["id"]]["answer_index"] for q in a1["questions"]}
    sub1 = learning.submit_assessment(emp["id"], sop, a1["session_id"], perfect_answers)
    assert sub1["progress"]["mastered"] == len(c1)

    # Eval 5: Publish v2 (concept diff accuracy: changed vs unchanged, change_notes)
    t0 = time.time()
    pub2 = workflows.publish_sop(admin, sop["title"], "expense-reimbursement-v2.md", v2_bytes, "", sop)
    t_v2 = time.time() - t0
    sop = store.get("sops", sop["id"])
    ver2 = learning.latest_version(sop)
    c2 = ver2["concepts"]
    changed = [c for c in c2 if c["status"] == "changed"]
    unchanged = [c for c in c2 if c["status"] == "unchanged"]
    added = [c for c in c2 if c["status"] == "added"]
    notes_ok = sum(1 for c in changed if len(c.get("change_note", "").strip()) >= 10 and c.get("previous_text"))
    ok_diff = len(changed) >= 4 and len(unchanged) >= 1 and notes_ok == len(changed)
    _record(results, "v1 -> v2 Concept Diff", ok_diff,
            f"{len(c2)} concepts: {len(changed)} changed, {len(unchanged)} unchanged, {len(added)} added, {len(ver2['removed'])} removed; {notes_ok}/{len(changed)} with change_note",
            t_v2)

    # Eval 6: Retention pre-assessment + curated update course + answer secrecy
    prog = learning.sop_progress(emp["id"], sop)
    pre = learning.start_assessment(emp["id"], sop, kind="pre")
    pre_titles = {q["concept_title"] for q in pre["questions"]}
    unchanged_titles = {c["title"] for c in unchanged}
    # Deliberately fail first unchanged concept (simulate forgetting), pass the rest
    q2_by_id = {q["id"]: q for q in ver2["questions"]}
    forgot_key = unchanged[0]["key"] if unchanged else None
    pre_answers = {}
    for q in pre["questions"]:
        orig = q2_by_id[q["id"]]
        if orig["concept_key"] == forgot_key:
            pre_answers[q["id"]] = (orig["answer_index"] + 1) % len(orig["options"])
        else:
            pre_answers[q["id"]] = orig["answer_index"]
    pre_res = learning.submit_assessment(emp["id"], sop, pre["session_id"], pre_answers)
    no_leak = all("correct_answer" not in m and "explanation" not in m for r in pre_res["results"] for m in r["missed"])
    upd_course = workflows.cached_course(emp, sop)
    expected_update_count = len(changed) + len(added) + (1 if forgot_key else 0)
    ok_ret = (
        prog["needs_preassessment"]
        and pre_titles == unchanged_titles
        and no_leak
        and upd_course is not None
        and upd_course["mode"] == "update"
        and len(upd_course["lessons"]) == expected_update_count
    )
    _record(results, "Retention Pre-assessment & Update Course", ok_ret,
            f"pre-assessed {len(pre_titles)} unchanged concepts, forgot 1 -> update course has {len(upd_course['lessons']) if upd_course else 0}/{expected_update_count} lessons (cached), no_answer_leak={no_leak}")

    # Eval 7: Live TTS (gemini-3.8-flash-tts)
    t0 = time.time()
    try:
        wav_bytes = workflows.get_lesson_audio(sop, c2[0]["key"])
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            dur = wf.getnframes() / float(wf.getframerate())
            sr = wf.getframerate()
        ok_tts = wav_bytes.startswith(b"RIFF") and dur > 1.0
        _record(results, f"Live TTS ({config.GEMINI_TTS_MODEL})", ok_tts,
                f"WAV {len(wav_bytes):,} bytes, {dur:.1f}s @ {sr}Hz", time.time() - t0)
    except Exception as e:
        _record(results, f"Live TTS ({config.GEMINI_TTS_MODEL})", False, f"{type(e).__name__}: {e}", time.time() - t0)

    return results


if __name__ == "__main__":
    print(f"Running evals with AI_PROVIDER={config.AI_PROVIDER} AI_MODEL={config.AI_MODEL} TTS={config.GEMINI_TTS_MODEL}\n")
    unit = run_unit_suite()
    live = run_live_evals()
    out = {"unit": unit, "live": live}
    print(json.dumps(out, indent=2))
    failed_live = sum(1 for r in live if not r["passed"])
    sys.exit(0 if unit["failed"] == 0 and failed_live == 0 else 1)
