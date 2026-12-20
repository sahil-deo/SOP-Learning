import asyncio
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

# Isolate test storage before importing app modules.
_tmpdir = tempfile.TemporaryDirectory()
os.environ["LOCAL_DATA_PATH"] = os.path.join(_tmpdir.name, "store.json")
os.environ["APP_ENV"] = "development"

from fastapi.testclient import TestClient

from app import ai, config, jobs, learning, main, routes, workflows
from app.auth import hash_password, make_token
from app.errors import AIBadOutput, Conflict
from app.store import store


def _reset_store():
    with store.lock:
        store.data = {}
        store._save()
    with jobs._lock:
        jobs._active.clear()
        jobs._live_ids.clear()


def _seed_users():
    admin = {
        "id": "admin",
        "email": config.ADMIN_EMAIL,
        "name": "Admin",
        "role": "admin",
        "password_hash": hash_password(config.ADMIN_PASSWORD),
        "created_at": learning.now(),
    }
    emp = {
        "id": "emp1",
        "email": "emp@acme.com",
        "name": "Alice",
        "role": "employee",
        "password_hash": hash_password("secret123"),
        "created_at": learning.now(),
    }
    store.put("users", admin["id"], admin)
    store.put("users", emp["id"], emp)
    return admin, emp


def _seed_sop(sop_id="sop1", title="Expense Policy"):
    concepts = [
        {
            "key": "receipts",
            "title": "Receipts",
            "summary": "Keep receipts over $25.",
            "source_text": "Submit receipts for all expenses over $25 within 14 days.",
            "status": "added",
            "change_note": "",
            "previous_text": None,
            "last_changed_version": 1,
        }
    ]
    questions = [
        {
            "id": "q1",
            "concept_key": "receipts",
            "question": "What is the receipt threshold?",
            "options": ["$10", "$25", "$50", "$100"],
            "answer_index": 1,
            "explanation": "Expenses over $25 require receipts.",
        },
        {
            "id": "q2",
            "concept_key": "receipts",
            "question": "How many days to submit?",
            "options": ["14 days", "7 days", "30 days", "60 days"],
            "answer_index": 0,
            "explanation": "Submit within 14 days.",
        },
    ]
    sop = {"id": sop_id, "title": title, "latest_version": 0, "created_at": learning.now()}
    return learning.save_version(sop, 1, "Submit receipts over $25 within 14 days.", concepts, questions, [])


class RuntimeFixesTests(unittest.TestCase):
    def setUp(self):
        _reset_store()

    # 1. Stuck jobs after server restart
    def test_orphaned_jobs_failed_on_startup_and_dismissible(self):
        admin, _ = _seed_users()
        now_ts = time.time()
        for jid, status in [("j_queued", "queued"), ("j_running", "running"), ("j_done", "done")]:
            store.put("jobs", jid, {
                "user_id": admin["id"], "label": jid, "kind": "publish", "status": status,
                "stages": [], "result": {"version": 1} if status == "done" else None,
                "error": None, "started_at": now_ts,
                "finished_at": now_ts if status == "done" else None,
            })

        headers = {"Authorization": f"Bearer {make_token(admin)}"}
        with TestClient(main.app) as client:
            for jid in ("j_queued", "j_running"):
                job = store.get("jobs", jid)
                self.assertEqual(job["status"], "error")
                self.assertIsNotNone(job["error"])
                self.assertIsNotNone(job["finished_at"])
                res = client.delete(f"/api/jobs/{jid}", headers=headers)
                self.assertEqual(res.status_code, 200)
                self.assertIsNone(store.get("jobs", jid))

            self.assertEqual(store.get("jobs", "j_done")["status"], "done")

    # 2a. Atomic lock_key acquisition
    def test_atomic_lock_key_rejects_concurrent_duplicate(self):
        admin, _ = _seed_users()
        gate = threading.Event()

        async def scenario():
            jid = jobs.start(admin, "Job 1", "publish", lambda p: gate.wait(timeout=5), lock_key="sop:abc")
            with self.assertRaises(Conflict):
                jobs.start(admin, "Job 2", "publish", lambda p: None, lock_key="sop:abc")
            gate.set()
            await asyncio.gather(*list(jobs._tasks))
            return jid

        jid = asyncio.run(scenario())
        self.assertEqual(store.get("jobs", jid)["status"], "done")
        self.assertIsNone(jobs.active_job("sop:abc"))

    # 2b. Concurrent version upload via HTTP returns 409 and reloads fresh SOP
    def test_add_version_conflict_and_fresh_sop_snapshot(self):
        admin, _ = _seed_users()
        sop = _seed_sop()
        headers = {"Authorization": f"Bearer {make_token(admin)}"}

        started = threading.Event()
        release = threading.Event()
        seen_sops = []

        def fake_publish(user, title, filename, data, text, current_sop, progress, **_kwargs):
            started.set()
            seen_sops.append(current_sop)
            release.wait(timeout=5)
            return {"id": current_sop["id"], "version": current_sop["latest_version"] + 1, "concepts": 1}

        with mock.patch.object(workflows, "publish_sop", side_effect=fake_publish):
            with TestClient(main.app) as client:
                r1 = client.post(
                    f"/api/admin/sops/{sop['id']}/versions",
                    headers=headers,
                    data={"text": "Updated SOP text with enough details for testing version 2."},
                )
                self.assertEqual(r1.status_code, 200)
                self.assertTrue(started.wait(timeout=2))

                r2 = client.post(
                    f"/api/admin/sops/{sop['id']}/versions",
                    headers=headers,
                    data={"text": "Second concurrent upload that should be rejected."},
                )
                self.assertEqual(r2.status_code, 409)
                release.set()

        self.assertEqual(len(seen_sops), 1)
        self.assertEqual(seen_sops[0]["id"], sop["id"])

    def test_add_version_reloads_latest_sop_in_worker(self):
        admin, _ = _seed_users()
        sop = _seed_sop(title="Original Title")
        headers = {"Authorization": f"Bearer {make_token(admin)}"}

        blocker_started = threading.Event()
        release_blocker = threading.Event()
        seen_titles = []

        def fake_publish(user, title, filename, data, text, current_sop, progress, **_kwargs):
            if current_sop is None:
                blocker_started.set()
                release_blocker.wait(timeout=5)
                return {"id": "other", "version": 1, "concepts": 1}
            seen_titles.append((title, current_sop["title"]))
            return {"id": current_sop["id"], "version": 2, "concepts": 1}

        with mock.patch.object(config, "MAX_CONCURRENT_JOBS", 1), \
             mock.patch.object(workflows, "publish_sop", side_effect=fake_publish):
            with TestClient(main.app) as client:
                # Saturate the single slot with an unrelated SOP create job.
                r_block = client.post(
                    "/api/admin/sops",
                    headers=headers,
                    data={"title": "Blocker", "text": "Blocker SOP text for filling the single worker slot."},
                )
                self.assertEqual(r_block.status_code, 200)
                self.assertTrue(blocker_started.wait(timeout=2))

                # Queue version upload while SOP still has "Original Title".
                r_ver = client.post(
                    f"/api/admin/sops/{sop['id']}/versions",
                    headers=headers,
                    data={"text": "Updated SOP text"},
                )
                self.assertEqual(r_ver.status_code, 200)
                jid = r_ver.json()["jobs"][0]["job_id"]
                self.assertEqual(store.get("jobs", jid)["status"], "queued")

                # Mutate SOP in store AFTER the HTTP request returned, while job is still queued.
                store.put("sops", sop["id"], {**sop, "title": "Renamed Title"})
                release_blocker.set()

                for _ in range(100):
                    if store.get("jobs", jid)["status"] == "done":
                        break
                    time.sleep(0.02)

        self.assertEqual(seen_titles, [("Renamed Title", "Renamed Title")])

    # 3. Safe job pruning & missing-job guard in _run()
    def test_pruning_preserves_active_jobs_and_run_handles_missing_record(self):
        admin, _ = _seed_users()
        old_ts = time.time() - jobs.JOB_TTL_SECONDS - 100
        for jid, status in [
            ("old_queued", "queued"),
            ("old_running", "running"),
            ("old_done", "done"),
            ("old_error", "error"),
        ]:
            store.put("jobs", jid, {
                "user_id": admin["id"], "label": jid, "kind": "publish", "status": status,
                "stages": [], "result": None, "error": None, "started_at": old_ts, "finished_at": None,
            })

        async def scenario():
            def fn_that_deletes_own_job(progress):
                # Delete every job in store to simulate disappearance mid-run.
                for j in store.list("jobs"):
                    if j["label"] == "ephemeral":
                        store.delete("jobs", j["id"])
                progress("after delete")
                return {"ok": True}

            jid = jobs.start(admin, "ephemeral", "publish", fn_that_deletes_own_job)
            await asyncio.gather(*list(jobs._tasks))
            return jid

        jid = asyncio.run(scenario())
        self.assertIsNotNone(store.get("jobs", "old_queued"))
        self.assertIsNotNone(store.get("jobs", "old_running"))
        self.assertIsNone(store.get("jobs", "old_done"))
        self.assertIsNone(store.get("jobs", "old_error"))
        self.assertIsNone(store.get("jobs", jid))

    # 4. Event-loop-safe semaphore across distinct loops
    def test_semaphore_works_across_multiple_event_loops(self):
        admin, _ = _seed_users()

        async def run_one(label):
            jid = jobs.start(admin, label, "publish", lambda p: {"label": label})
            await asyncio.gather(*list(jobs._tasks))
            return jid

        j1 = asyncio.run(run_one("loop-1"))
        j2 = asyncio.run(run_one("loop-2"))
        self.assertEqual(store.get("jobs", j1)["status"], "done")
        self.assertEqual(store.get("jobs", j2)["status"], "done")

    # 5. Thread-safe lazy _get_client()
    def test_ai_get_client_thread_safe(self):
        created = []

        class FakeClient:
            def __init__(self, **kwargs):
                time.sleep(0.05)
                created.append(self)

        fake_genai = types.ModuleType("google.genai")
        fake_genai.Client = FakeClient
        fake_google = types.ModuleType("google")
        fake_google.genai = fake_genai

        barrier = threading.Barrier(8)
        results = []
        results_lock = threading.Lock()

        def worker():
            barrier.wait()
            c = ai._get_client()
            with results_lock:
                results.append(c)

        old_client = ai._client
        ai._client = None
        try:
            with mock.patch.object(config, "AI_PROVIDER", "gemini"), \
                 mock.patch.object(config, "GEMINI_API_KEY", "test-key"), \
                 mock.patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_genai}):
                threads = [threading.Thread(target=worker) for _ in range(8)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
        finally:
            ai._client = old_client

        self.assertEqual(len(created), 1)
        self.assertEqual(len(results), 8)
        self.assertTrue(all(r is created[0] for r in results))

    # 6. Explicit httpx in requirements.txt
    def test_httpx_in_requirements(self):
        req_path = os.path.join(os.path.dirname(__file__), "..", "requirements.txt")
        with open(req_path) as f:
            lines = [line.strip().lower() for line in f if line.strip() and not line.strip().startswith("#")]
        self.assertTrue(any(line.startswith("httpx") for line in lines))

    # 7. Admin access to employee routes returns 403; employee succeeds
    def test_employee_routes_reject_admin_and_allow_employee(self):
        admin, emp = _seed_users()
        sop = _seed_sop()
        admin_h = {"Authorization": f"Bearer {make_token(admin)}"}
        emp_h = {"Authorization": f"Bearer {make_token(emp)}"}

        with TestClient(main.app) as client:
            self.assertEqual(client.get("/api/employee/sops", headers=admin_h).status_code, 403)
            self.assertEqual(client.get(f"/api/employee/sops/{sop['id']}/assessment", headers=admin_h).status_code, 403)
            self.assertEqual(
                client.post(f"/api/employee/sops/{sop['id']}/assessment", headers=admin_h,
                            json={"session_id": "x", "answers": {}}).status_code,
                403,
            )
            self.assertEqual(client.post(f"/api/employee/sops/{sop['id']}/course", headers=admin_h).status_code, 403)

            # Employee succeeds on employee routes
            with mock.patch.object(ai, "write_lesson", return_value="Lesson text"):
                r_list = client.get("/api/employee/sops", headers=emp_h)
                self.assertEqual(r_list.status_code, 200)
                r_assess = client.get(f"/api/employee/sops/{sop['id']}/assessment", headers=emp_h)
                self.assertEqual(r_assess.status_code, 200)
                r_course = client.post(f"/api/employee/sops/{sop['id']}/course", headers=emp_h)
                self.assertEqual(r_course.status_code, 200)
                jid = r_course.json().get("job_id")
                if jid:
                    for _ in range(100):
                        if store.get("jobs", jid)["status"] in ("done", "error"):
                            break
                        time.sleep(0.02)

    # 8. Reject bool in integer index validation
    def test_bool_rejected_in_question_and_answer_validation(self):
        _, emp = _seed_users()
        sop = _seed_sop()

        concepts = [{"key": "receipts", "title": "Receipts", "status": "added"}]
        bool_generated = {
            "questions": [
                {"concept_key": "receipts", "question": "Q1?", "options": ["a", "b"], "answer_index": True},
                {"concept_key": "receipts", "question": "Q2?", "options": ["a", "b"], "answer_index": False},
            ]
        }
        with self.assertRaises(AIBadOutput):
            learning.build_questions(bool_generated, concepts, [])

        valid_generated = {
            "questions": [
                {"concept_key": "receipts", "question": "Q1?", "options": ["a", "b"], "answer_index": 1},
                {"concept_key": "receipts", "question": "Q2?", "options": ["a", "b"], "answer_index": 0},
            ]
        }
        built = learning.build_questions(valid_generated, concepts, [])
        self.assertEqual(len(built), 2)

        # Direct submit_assessment with bool answers matching 1 and 0 must be marked wrong with your_answer=None
        started = learning.start_assessment(emp["id"], sop)
        res = learning.submit_assessment(emp["id"], sop, started["session_id"], {"q1": True, "q2": False})
        self.assertFalse(res["results"][0]["passed"])
        self.assertEqual(len(res["results"][0]["missed"]), 2)
        for m in res["results"][0]["missed"]:
            self.assertIsNone(m["your_answer"])
            self.assertNotIn("correct_answer", m)
            self.assertNotIn("explanation", m)

        # API boundary rejects JSON booleans in AnswersBody with 400
        emp_h = {"Authorization": f"Bearer {make_token(emp)}"}
        with TestClient(main.app) as client:
            started2 = client.get(f"/api/employee/sops/{sop['id']}/assessment", headers=emp_h).json()
            r_bad = client.post(
                f"/api/employee/sops/{sop['id']}/assessment",
                headers=emp_h,
                json={"session_id": started2["session_id"], "answers": {"q1": True, "q2": False}},
            )
            self.assertEqual(r_bad.status_code, 400)

            r_ok = client.post(
                f"/api/employee/sops/{sop['id']}/assessment",
                headers=emp_h,
                json={"session_id": started2["session_id"], "answers": {"q1": 1, "q2": 0}},
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertTrue(r_ok.json()["results"][0]["passed"])

    # 9. Course cache bypasses job/LLM and carries over unchanged concepts across SOP versions
    def test_course_cache_skips_job_and_reuses_unchanged_lessons_across_versions(self):
        _, emp = _seed_users()
        sop = _seed_sop()
        emp_h = {"Authorization": f"Bearer {make_token(emp)}"}

        # Fail the v1 assessment so the employee needs a remediation course.
        started = learning.start_assessment(emp["id"], sop)
        learning.submit_assessment(emp["id"], sop, started["session_id"], {"q1": 0, "q2": 1})

        calls = []

        def fake_write_lesson(sop_title, concept):
            calls.append((concept["key"], concept["last_changed_version"]))
            return f"Lesson for {concept['key']} v{concept['last_changed_version']}"

        with mock.patch.object(ai, "write_lesson", side_effect=fake_write_lesson):
            with TestClient(main.app) as client:
                # First request: cache miss -> starts a background job and calls LLM once.
                r1 = client.post(f"/api/employee/sops/{sop['id']}/course", headers=emp_h)
                self.assertEqual(r1.status_code, 200)
                body1 = r1.json()
                self.assertIn("job_id", body1)
                self.assertNotIn("course", body1)
                jid = body1["job_id"]
                for _ in range(100):
                    j = client.get(f"/api/jobs/{jid}", headers=emp_h).json()
                    if j["status"] == "done":
                        break
                    time.sleep(0.02)
                self.assertEqual(j["status"], "done")
                self.assertEqual(len(calls), 1)
                self.assertEqual(j["result"]["lessons"][0]["text"], "Lesson for receipts v1")

                # Second request: cache hit -> returns course immediately, no new job, no LLM call.
                jobs_before = len(store.list("jobs"))
                r2 = client.post(f"/api/employee/sops/{sop['id']}/course", headers=emp_h)
                self.assertEqual(r2.status_code, 200)
                body2 = r2.json()
                self.assertIn("course", body2)
                self.assertNotIn("job_id", body2)
                self.assertEqual(len(store.list("jobs")), jobs_before)
                self.assertEqual(len(calls), 1)
                self.assertEqual(body2["course"]["lessons"][0]["text"], "Lesson for receipts v1")

                # Publish v2 where "receipts" is UNCHANGED (last_changed_version stays 1).
                v1 = learning.latest_version(sop)
                v2_concepts = [{**v1["concepts"][0], "status": "unchanged", "last_changed_version": 1}]
                sop = learning.save_version(sop, 2, v1["content"], v2_concepts, v1["questions"], [])

                r3 = client.post(f"/api/employee/sops/{sop['id']}/course", headers=emp_h)
                self.assertEqual(r3.status_code, 200)
                self.assertIn("course", r3.json())
                self.assertEqual(len(calls), 1)  # still 0 new LLM calls!

                # Publish v3 where "receipts" CHANGED (last_changed_version becomes 3), then fail it.
                v3_concepts = [{**v1["concepts"][0], "status": "changed", "last_changed_version": 3,
                                "change_note": "Threshold changed to $50"}]
                sop = learning.save_version(sop, 3, v1["content"], v3_concepts, v1["questions"], [])
                started3 = learning.start_assessment(emp["id"], sop)
                learning.submit_assessment(emp["id"], sop, started3["session_id"], {"q1": 0, "q2": 1})

                r4 = client.post(f"/api/employee/sops/{sop['id']}/course", headers=emp_h)
                self.assertEqual(r4.status_code, 200)
                self.assertIn("job_id", r4.json())
                jid4 = r4.json()["job_id"]
                for _ in range(100):
                    j4 = client.get(f"/api/jobs/{jid4}", headers=emp_h).json()
                    if j4["status"] == "done":
                        break
                    time.sleep(0.02)
                self.assertEqual(j4["status"], "done")
                self.assertEqual(len(calls), 2)
                self.assertEqual(j4["result"]["lessons"][0]["text"], "Lesson for receipts v3")

    # 10. New employee gets full learn course first; updated SOP pre-assesses existing unchanged content for forgetting
    def test_new_employee_learn_first_and_updated_sop_retention_preassessment(self):
        _, emp = _seed_users()
        emp_h = {"Authorization": f"Bearer {make_token(emp)}"}

        # Seed a 2-concept SOP v1: receipts + approvals
        v1_concepts = [
            {
                "key": "receipts", "title": "Receipts", "summary": "Receipts over $25.",
                "source_text": "Submit receipts over $25.", "status": "added",
                "change_note": "", "previous_text": None, "last_changed_version": 1,
            },
            {
                "key": "approvals", "title": "Approvals", "summary": "Manager approves.",
                "source_text": "Manager approves all claims.", "status": "added",
                "change_note": "", "previous_text": None, "last_changed_version": 1,
            },
        ]
        v1_questions = [
            {"id": "rq1", "concept_key": "receipts", "question": "Receipt limit?",
             "options": ["$10", "$25"], "answer_index": 1, "explanation": "$25."},
            {"id": "rq2", "concept_key": "receipts", "question": "Receipts required?",
             "options": ["Yes", "No"], "answer_index": 0, "explanation": "Yes."},
            {"id": "aq1", "concept_key": "approvals", "question": "Who approves?",
             "options": ["Manager", "Peer"], "answer_index": 0, "explanation": "Manager."},
            {"id": "aq2", "concept_key": "approvals", "question": "Approval needed?",
             "options": ["Yes", "No"], "answer_index": 0, "explanation": "Yes."},
        ]
        sop = learning.save_version(
            {"id": "sop2", "title": "Travel SOP", "latest_version": 0, "created_at": learning.now()},
            1, "v1 content", v1_concepts, v1_questions, [],
        )

        with mock.patch.object(ai, "write_lesson", side_effect=lambda t, c: f"Lesson {c['key']} v{c['last_changed_version']}"):
            with TestClient(main.app) as client:
                # 1) Brand new employee: no pre-assessment, starts directly with learn course
                sops = client.get("/api/employee/sops", headers=emp_h).json()
                self.assertFalse(sops[0]["has_history"])
                self.assertFalse(sops[0]["needs_preassessment"])
                self.assertEqual(sops[0]["pending"], 2)

                r1 = client.post(f"/api/employee/sops/{sop['id']}/course", headers=emp_h)
                self.assertEqual(r1.status_code, 200)
                jid = r1.json()["job_id"]
                for _ in range(100):
                    j = client.get(f"/api/jobs/{jid}", headers=emp_h).json()
                    if j["status"] == "done":
                        break
                    time.sleep(0.02)
                self.assertEqual(j["status"], "done")
                self.assertEqual(j["result"]["mode"], "learn")
                self.assertEqual([l["concept_key"] for l in j["result"]["lessons"]], ["receipts", "approvals"])

                # 2) Employee passes v1 assessment -> mastered 2/2
                a1 = client.get(f"/api/employee/sops/{sop['id']}/assessment", headers=emp_h).json()
                sub1 = client.post(
                    f"/api/employee/sops/{sop['id']}/assessment", headers=emp_h,
                    json={"session_id": a1["session_id"], "answers": {"rq1": 1, "rq2": 0, "aq1": 0, "aq2": 0}},
                )
                self.assertEqual(sub1.status_code, 200)

                # 3) Publish v2: "receipts" UNCHANGED, "approvals" CHANGED
                v2_concepts = [
                    {**v1_concepts[0], "status": "unchanged", "last_changed_version": 1},
                    {**v1_concepts[1], "status": "changed", "last_changed_version": 2,
                     "change_note": "VP approval needed over $500"},
                ]
                learning.save_version(sop, 2, "v2 content", v2_concepts, v1_questions, [])

                sops2 = client.get("/api/employee/sops", headers=emp_h).json()
                self.assertTrue(sops2[0]["has_history"])
                self.assertTrue(sops2[0]["needs_preassessment"])
                self.assertEqual(sops2[0]["stale_mastered"], 1)
                self.assertEqual(sops2[0]["pending"], 1)

                # 4) Pre-assessment tests ONLY existing unchanged content ("receipts"), NOT changed "approvals"
                pre = client.get(f"/api/employee/sops/{sop['id']}/assessment?kind=pre", headers=emp_h).json()
                self.assertEqual(pre["kind"], "pre")
                self.assertEqual({q["concept_title"] for q in pre["questions"]}, {"Receipts"})

                # Employee forgot "receipts" (fails pre-assessment)
                pre_sub = client.post(
                    f"/api/employee/sops/{sop['id']}/assessment", headers=emp_h,
                    json={"session_id": pre["session_id"], "answers": {"rq1": 0, "rq2": 1}},
                ).json()
                self.assertEqual(pre_sub["kind"], "pre")
                self.assertFalse(pre_sub["progress"]["needs_preassessment"])
                self.assertEqual(pre_sub["progress"]["failed"], 1)
                self.assertEqual(pre_sub["progress"]["pending"], 1)

                # 5) Update course includes BOTH forgotten "receipts" and changed "approvals"
                r2 = client.post(f"/api/employee/sops/{sop['id']}/course", headers=emp_h)
                self.assertEqual(r2.status_code, 200)
                jid2 = r2.json()["job_id"]
                for _ in range(100):
                    j2 = client.get(f"/api/jobs/{jid2}", headers=emp_h).json()
                    if j2["status"] == "done":
                        break
                    time.sleep(0.02)
                self.assertEqual(j2["status"], "done")
                self.assertEqual(j2["result"]["mode"], "update")
                self.assertEqual([l["concept_key"] for l in j2["result"]["lessons"]], ["receipts", "approvals"])

    # 11. SOP categories: default fallback, PATCH update, exposed in admin and employee responses
    def test_sop_categories_and_patch_update(self):
        admin, emp = _seed_users()
        sop = _seed_sop()  # seeded without a category field
        admin_h = {"Authorization": f"Bearer {make_token(admin)}"}
        emp_h = {"Authorization": f"Bearer {make_token(emp)}"}

        with TestClient(main.app) as client:
            # Default fallback is "General"
            self.assertEqual(client.get("/api/admin/sops", headers=admin_h).json()[0]["category"], "General")
            self.assertEqual(client.get("/api/employee/sops", headers=emp_h).json()[0]["category"], "General")

            # PATCH updates category
            r = client.patch(f"/api/admin/sops/{sop['id']}", headers=admin_h, json={"category": "Finance"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["category"], "Finance")
            self.assertEqual(client.get("/api/admin/sops", headers=admin_h).json()[0]["category"], "Finance")
            self.assertEqual(client.get("/api/employee/sops", headers=emp_h).json()[0]["category"], "Finance")

    # 12. publish_sop pre-generates lessons so employee course opens immediately with 0 LLM calls
    def test_publish_sop_pregenerates_lessons_for_instant_employee_course(self):
        admin, emp = _seed_users()
        emp_h = {"Authorization": f"Bearer {make_token(emp)}"}
        lesson_calls = []

        fake_concepts = {
            "concepts": [
                {"key": "receipts", "title": "Receipts", "summary": "Keep receipts.",
                 "source_text": "Keep receipts over $25.", "status": "added", "change_note": ""}
            ]
        }
        fake_questions = {
            "questions": [
                {"concept_key": "receipts", "question": "Q1?", "options": ["a", "b"], "answer_index": 0, "explanation": "a"},
                {"concept_key": "receipts", "question": "Q2?", "options": ["a", "b"], "answer_index": 1, "explanation": "b"},
            ]
        }

        def fake_write_lesson(sop_title, concept):
            lesson_calls.append(concept["key"])
            return f"Pre-generated lesson for {concept['key']}"

        with mock.patch.object(config, "PREWARM_TTS", False), \
             mock.patch.object(ai, "extract_concepts", return_value=fake_concepts), \
             mock.patch.object(ai, "generate_questions", return_value=fake_questions), \
             mock.patch.object(ai, "write_lesson", side_effect=fake_write_lesson):
            pub = workflows.publish_sop(admin, "Receipts Policy", None, None, "Keep receipts over $25 for all claims.")
            self.assertEqual(lesson_calls, ["receipts"])

            with TestClient(main.app) as client:
                # Employee clicks Start course -> instant cached response, no job, no extra LLM call
                r = client.post(f"/api/employee/sops/{pub['id']}/course", headers=emp_h)
                self.assertEqual(r.status_code, 200)
                body = r.json()
                self.assertIn("course", body)
                self.assertNotIn("job_id", body)
                self.assertEqual(body["course"]["lessons"][0]["text"], "Pre-generated lesson for receipts")
                self.assertEqual(len(lesson_calls), 1)

    # 13. Cached lesson TTS (gemini-3.8-flash-tts): generated once, cached on disk, cleaned up on SOP delete
    def test_lesson_tts_caches_wav_and_cleans_up_on_delete(self):
        admin, emp = _seed_users()
        sop = _seed_sop()
        store.put("lessons", f"{sop['id']}:1:receipts", {"sop_id": sop["id"], "text": "Keep receipts over $25."})
        admin_h = {"Authorization": f"Bearer {make_token(admin)}"}
        emp_h = {"Authorization": f"Bearer {make_token(emp)}"}

        raw_pcm = b"\x00\x00" * 160
        wrapped_wav = ai._ensure_wav(raw_pcm)
        self.assertTrue(wrapped_wav.startswith(b"RIFF"))
        self.assertEqual(ai._ensure_wav(wrapped_wav), wrapped_wav)

        tts_calls = []

        def fake_tts(text, voice=None):
            tts_calls.append(text)
            return wrapped_wav

        with mock.patch.object(ai, "synthesize_speech", side_effect=fake_tts):
            with TestClient(main.app) as client:
                # Admin rejected
                self.assertEqual(
                    client.get(f"/api/employee/sops/{sop['id']}/lessons/receipts/audio", headers=admin_h).status_code,
                    403,
                )
                # First employee call synthesizes once and caches WAV
                r1 = client.get(f"/api/employee/sops/{sop['id']}/lessons/receipts/audio", headers=emp_h)
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1.headers["content-type"], "audio/wav")
                self.assertTrue(r1.content.startswith(b"RIFF"))
                self.assertEqual(len(tts_calls), 1)

                # Second call hits disk cache (0 additional TTS calls)
                r2 = client.get(f"/api/employee/sops/{sop['id']}/lessons/receipts/audio", headers=emp_h)
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.content, r1.content)
                self.assertEqual(len(tts_calls), 1)

                # Deleting SOP removes cached audio file
                v1 = learning.latest_version(sop)
                audio_path = workflows.lesson_audio_path(sop["id"], v1["concepts"][0])
                self.assertTrue(os.path.exists(audio_path))
                learning.delete_sop(sop)
                self.assertFalse(os.path.exists(audio_path))

    # 14. Live voice tutor WebSocket (gemini-4-live): auth check + bidirectional audio/text bridge
    def test_live_tutor_websocket_auth_and_bridge(self):
        admin, emp = _seed_users()
        sop = _seed_sop()
        store.put("lessons", f"{sop['id']}:1:receipts", {"sop_id": sop["id"], "text": "Keep receipts over $25."})

        received_inputs = []

        class FakeLiveSession:
            def __init__(self):
                self.turns = 0

            async def send_realtime_input(self, **kwargs):
                received_inputs.append(kwargs)

            async def receive(self):
                self.turns += 1
                if self.turns > 2:
                    await asyncio.sleep(0.2)
                    return
                part = types.SimpleNamespace(inline_data=types.SimpleNamespace(data=f"pcm{self.turns}".encode()))
                sc = types.SimpleNamespace(
                    interrupted=False,
                    input_transcription=types.SimpleNamespace(text=f"Question {self.turns}"),
                    output_transcription=types.SimpleNamespace(text=f"Answer {self.turns}"),
                    model_turn=types.SimpleNamespace(parts=[part]),
                    turn_complete=True,
                )
                yield types.SimpleNamespace(server_content=sc)

        class FakeConnectCtx:
            async def __aenter__(self):
                return FakeLiveSession()

            async def __aexit__(self, *args):
                return False

        fake_client = types.SimpleNamespace(
            aio=types.SimpleNamespace(
                live=types.SimpleNamespace(connect=lambda **kwargs: FakeConnectCtx())
            )
        )

        with TestClient(main.app) as client:
            # Admin is rejected with error message
            with client.websocket_connect(f"/api/auth/live/{sop['id']}/receipts?token={make_token(admin)}") as ws:
                err = ws.receive_json()
                self.assertEqual(err["type"], "error")

            # Employee connects and bridges transcripts + audio
            with mock.patch.object(ai, "get_v1beta_client", return_value=fake_client):
                with client.websocket_connect(f"/api/auth/live/{sop['id']}/receipts?token={make_token(emp)}") as ws:
                    ready = ws.receive_json()
                    self.assertEqual(ready["type"], "ready")
                    self.assertEqual(ready["model"], config.GEMINI_LIVE_MODEL)

                    ws.send_json({"type": "text", "text": "What is the limit?"})
                    ws.send_bytes(b"\x00\x01" * 80)

                    events = []
                    audio_chunks = []
                    # Receive both turns (4 messages per turn = 8 messages) to verify multi-turn stays open
                    for _ in range(8):
                        msg = ws.receive()
                        if msg.get("bytes"):
                            audio_chunks.append(msg["bytes"])
                        elif msg.get("text"):
                            events.append(msg["text"])
                    self.assertTrue(any("Answer 1" in e for e in events))
                    self.assertTrue(any("Answer 2" in e for e in events))
                    self.assertEqual(audio_chunks, [b"pcm1", b"pcm2"])

    # 15. Concept visuals: admin create, revise with feedback, reset, employee course embed & cleanup
    def test_concept_visuals_admin_revision_and_employee_delivery(self):
        admin, emp = _seed_users()
        sop = _seed_sop()
        store.put("lessons", f"{sop['id']}:1:receipts", {"sop_id": sop["id"], "text": "Keep receipts over $25."})
        admin_h = {"Authorization": f"Bearer {make_token(admin)}"}
        emp_h = {"Authorization": f"Bearer {make_token(emp)}"}

        seen_calls = []

        def fake_gen_visual(sop_title, concept, lesson_text, current_html=None, feedback=None):
            seen_calls.append({"current_html": current_html, "feedback": feedback})
            if feedback:
                return f"<!DOCTYPE html><html><body><div>Revised: {feedback}</div></body></html>"
            return "<!DOCTYPE html><html><body><svg><text>Receipts $25</text></svg></body></html>"

        with mock.patch.object(ai, "generate_visual", side_effect=fake_gen_visual):
            with TestClient(main.app) as client:
                # Initially no visual
                r_sop0 = client.get(f"/api/admin/sops/{sop['id']}", headers=admin_h)
                self.assertEqual(r_sop0.status_code, 200)
                self.assertFalse(r_sop0.json()["concepts"][0]["has_visual"])

                # Admin generates initial visual
                r1 = client.post(
                    f"/api/admin/sops/{sop['id']}/concepts/receipts/visual",
                    headers=admin_h,
                    json={"feedback": "", "reset": False},
                )
                self.assertEqual(r1.status_code, 200)
                self.assertIn("<svg>", r1.json()["visual"]["html"])
                self.assertTrue(client.get(f"/api/admin/sops/{sop['id']}", headers=admin_h).json()["concepts"][0]["has_visual"])

                # Admin requests changes with plain-English feedback -> receives existing html + feedback
                r2 = client.post(
                    f"/api/admin/sops/{sop['id']}/concepts/receipts/visual",
                    headers=admin_h,
                    json={"feedback": "Use a 2-step flowchart", "reset": False},
                )
                self.assertEqual(r2.status_code, 200)
                self.assertIn("Revised: Use a 2-step flowchart", r2.json()["visual"]["html"])
                self.assertIsNotNone(seen_calls[1]["current_html"])
                self.assertEqual(seen_calls[1]["feedback"], "Use a 2-step flowchart")

                # Employee receives the revised visual directly in their cached course payload
                r_course = client.post(f"/api/employee/sops/{sop['id']}/course", headers=emp_h)
                self.assertEqual(r_course.status_code, 200)
                self.assertIn("Revised: Use a 2-step flowchart", r_course.json()["course"]["lessons"][0]["visual_html"])

                # Admin deletes visual -> employee on-demand endpoint can generate & cache fresh one
                self.assertEqual(
                    client.delete(f"/api/admin/sops/{sop['id']}/concepts/receipts/visual", headers=admin_h).status_code,
                    200,
                )
                r_emp_vis = client.post(f"/api/employee/sops/{sop['id']}/lessons/receipts/visual", headers=emp_h)
                self.assertEqual(r_emp_vis.status_code, 200)
                self.assertIn("<svg>", r_emp_vis.json()["visual"]["html"])

                # Deleting SOP cleans up visuals collection
                learning.delete_sop(sop)
                self.assertEqual(store.list("visuals", sop_id=sop["id"]), [])


if __name__ == "__main__":
    unittest.main()
