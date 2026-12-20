import copy
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

from app import ai, audio_cache, config, store as store_mod
from scripts import seed_firestore


class _FakeSnap:
    def __init__(self, doc_id: str, data: dict | None):
        self.id = doc_id
        self._data = copy.deepcopy(data) if data is not None else None
        self.exists = data is not None

    def to_dict(self):
        return copy.deepcopy(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, bucket: dict, doc_id: str):
        self._bucket = bucket
        self._doc_id = doc_id

    def get(self):
        return _FakeSnap(self._doc_id, self._bucket.get(self._doc_id))

    def set(self, payload: dict):
        self._bucket[self._doc_id] = copy.deepcopy(payload)

    def delete(self):
        self._bucket.pop(self._doc_id, None)


class _FakeQuery:
    def __init__(self, bucket: dict, filters: list[tuple[str, str, object]] | None = None):
        self._bucket = bucket
        self._filters = list(filters or [])

    def where(self, field=None, op=None, value=None, *, filter=None):
        if filter is not None:
            return _FakeQuery(self._bucket, self._filters + [(filter.field_path, filter.op_string, filter.value)])
        return _FakeQuery(self._bucket, self._filters + [(field, op, value)])

    def stream(self):
        for doc_id, data in list(self._bucket.items()):
            if all(data.get(k) == v for k, _op, v in self._filters):
                yield _FakeSnap(doc_id, data)


class _FakeCollection(_FakeQuery):
    def document(self, doc_id: str):
        return _FakeDocRef(self._bucket, doc_id)


class _FakeFirestoreClient:
    def __init__(self):
        self.collections: dict[str, dict[str, dict]] = {}

    def collection(self, name: str):
        return _FakeCollection(self.collections.setdefault(name, {}))


class _FakeBlob:
    def __init__(self, objects: dict[str, tuple[bytes, str]], name: str):
        self._objects = objects
        self.name = name

    def exists(self) -> bool:
        return self.name in self._objects

    def download_as_bytes(self) -> bytes:
        return self._objects[self.name][0]

    def upload_from_string(self, data: bytes, content_type: str = "application/octet-stream"):
        self._objects[self.name] = (bytes(data), content_type)

    def delete(self):
        self._objects.pop(self.name, None)


class _FakeBucket:
    def __init__(self, objects: dict[str, tuple[bytes, str]]):
        self._objects = objects

    def blob(self, name: str):
        return _FakeBlob(self._objects, name)


class _FakeStorageClient:
    def __init__(self):
        self.buckets: dict[str, dict[str, tuple[bytes, str]]] = {}

    def bucket(self, name: str):
        return _FakeBucket(self.buckets.setdefault(name, {}))

    def list_blobs(self, bucket_name: str, prefix: str = ""):
        objects = self.buckets.setdefault(bucket_name, {})
        return [_FakeBlob(objects, k) for k in list(objects.keys()) if k.startswith(prefix)]


class GCPBackendTests(unittest.TestCase):
    def test_firestore_store_crud_and_multi_filter_list(self):
        fake_client = _FakeFirestoreClient()
        fs = store_mod.FirestoreStore(client=fake_client)

        self.assertIsNone(fs.get("sops", "missing"))

        fs.put("sops", "s1", {"title": "Expense Policy", "category": "Finance"})
        doc = fs.get("sops", "s1")
        self.assertEqual(doc, {"id": "s1", "title": "Expense Policy", "category": "Finance"})

        # Mutating returned dict must not mutate stored copy
        doc["title"] = "Mutated"
        self.assertEqual(fs.get("sops", "s1")["title"], "Expense Policy")

        fs.put("mastery", "u1:s1:c1", {"user_id": "u1", "sop_id": "s1", "passed": True})
        fs.put("mastery", "u1:s2:c1", {"user_id": "u1", "sop_id": "s2", "passed": False})
        fs.put("mastery", "u2:s1:c1", {"user_id": "u2", "sop_id": "s1", "passed": True})

        self.assertEqual(len(fs.list("mastery")), 3)
        self.assertEqual(len(fs.list("mastery", user_id="u1")), 2)
        filtered = fs.list("mastery", user_id="u1", sop_id="s1")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["id"], "u1:s1:c1")

        fs.delete("sops", "s1")
        self.assertIsNone(fs.get("sops", "s1"))

    def test_gcs_audio_cache_get_put_and_delete_prefix(self):
        fake_gcs = _FakeStorageClient()
        cache = audio_cache.GCSAudioCache("demo-bucket", prefix="audio/", client=fake_gcs)

        self.assertIsNone(cache.get("sop1_1_receipts.wav"))
        cache.put("sop1_1_receipts.wav", b"RIFF1234")
        cache.put("sop1_2_travel.wav", b"RIFF5678")
        cache.put("sop2_1_other.wav", b"RIFF9999")

        self.assertEqual(cache.get("sop1_1_receipts.wav"), b"RIFF1234")
        self.assertEqual(fake_gcs.buckets["demo-bucket"]["audio/sop1_1_receipts.wav"][1], "audio/wav")

        cache.delete_prefix("sop1_")
        self.assertIsNone(cache.get("sop1_1_receipts.wav"))
        self.assertIsNone(cache.get("sop1_2_travel.wav"))
        self.assertEqual(cache.get("sop2_1_other.wav"), b"RIFF9999")

    def test_factory_selection_for_dev_and_prod(self):
        with mock.patch.object(config, "APP_ENV", "production"), \
             mock.patch.object(config, "GCP_PROJECT", "demo-proj"), \
             mock.patch.object(config, "FIRESTORE_DATABASE", "(default)"), \
             mock.patch.object(store_mod, "FirestoreStore", return_value="fs-instance") as fs_cls:
            self.assertEqual(store_mod.create_store(), "fs-instance")
            fs_cls.assert_called_once_with(project="demo-proj", database="(default)")

        with mock.patch.object(config, "APP_ENV", "production"), \
             mock.patch.object(config, "GCS_AUDIO_BUCKET", "my-audio-bucket"), \
             mock.patch.object(audio_cache, "GCSAudioCache", return_value="gcs-instance") as gcs_cls:
            self.assertEqual(audio_cache.create_audio_cache(), "gcs-instance")
            gcs_cls.assert_called_once_with("my-audio-bucket")

        with mock.patch.object(config, "APP_ENV", "production"), \
             mock.patch.object(config, "GCS_AUDIO_BUCKET", ""):
            self.assertIsInstance(audio_cache.create_audio_cache(), audio_cache.LocalAudioCache)

    def test_v1beta_client_uses_v1beta1_for_vertex_and_v1beta_for_gemini(self):
        captured = []

        class FakeClient:
            def __init__(self, **kwargs):
                captured.append(kwargs)

        fake_genai = types.ModuleType("google.genai")
        fake_genai.Client = FakeClient
        fake_google = types.ModuleType("google")
        fake_google.genai = fake_genai

        old = ai._v1beta_client
        try:
            ai._v1beta_client = None
            with mock.patch.object(config, "AUDIO_AI_PROVIDER", "vertex"), \
                 mock.patch.object(config, "GCP_PROJECT", "p1"), \
                 mock.patch.object(config, "GCP_LOCATION", "us-central1"), \
                 mock.patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_genai}):
                ai.get_v1beta_client()

            ai._v1beta_client = None
            with mock.patch.object(config, "AUDIO_AI_PROVIDER", "gemini"), \
                 mock.patch.object(config, "GEMINI_API_KEY", "k1"), \
                 mock.patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_genai}):
                ai.get_v1beta_client()
        finally:
            ai._v1beta_client = old

        self.assertEqual(captured[0], {
            "vertexai": True,
            "project": "p1",
            "location": "us-central1",
            "http_options": {"api_version": "v1beta1"},
        })
        self.assertEqual(captured[1], {
            "api_key": "k1",
            "http_options": {"api_version": "v1beta"},
        })

    def test_seed_firestore_script_dry_run_and_write(self):
        sample = {
            "sops": {"s1": {"id": "s1", "title": "SOP 1"}},
            "sop_versions": {"s1:1": {"id": "s1:1", "version": 1}},
            "lessons": {"s1:1:c1": {"id": "s1:1:c1", "text": "Lesson"}},
            "jobs": {"j1": {"id": "j1", "status": "done"}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "store.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(sample, f)

            dry_counts = seed_firestore.seed_firestore(path, dry_run=True)
            self.assertEqual(dry_counts, {"sops": 1, "sop_versions": 1, "lessons": 1})

            fake_fs = store_mod.FirestoreStore(client=_FakeFirestoreClient())
            write_counts = seed_firestore.seed_firestore(path, dry_run=False, store=fake_fs)
            self.assertEqual(write_counts, {"sops": 1, "sop_versions": 1, "lessons": 1})
            self.assertEqual(fake_fs.get("sops", "s1")["title"], "SOP 1")
            self.assertIsNone(fake_fs.get("jobs", "j1"))

    def test_vertex_text_and_tts_transparently_fall_back_to_gemini_api(self):
        from app.errors import AIUnavailable

        calls = []

        def fake_text(client, model, prompt, json_mode, thinking_level, provider_label):
            calls.append((provider_label, model))
            if provider_label == "vertex":
                raise AIUnavailable(detail="vertex 404")
            return "fallback-ok"

        with mock.patch.object(config, "AI_PROVIDER", "vertex"), \
             mock.patch.object(config, "AI_MODEL", "gemini-2.5-flash"), \
             mock.patch.object(config, "GEMINI_MODEL", "gemini-4-hydrogen"), \
             mock.patch.object(config, "GEMINI_API_KEY", "test-key"), \
             mock.patch.object(ai, "_get_client", return_value="vertex-client"), \
             mock.patch.object(ai, "get_gemini_fallback_client", return_value="gemini-client"), \
             mock.patch.object(ai, "_call_genai_text", side_effect=fake_text):
            out = ai._once("hello", json_mode=False)

        self.assertEqual(out, "fallback-ok")
        self.assertEqual(calls, [("vertex", "gemini-2.5-flash"), ("gemini", "gemini-4-hydrogen")])

        tts_calls = []

        def fake_tts(client, model, prompt, cfg):
            tts_calls.append((client, model))
            if client == "vertex-v1beta1":
                raise AIUnavailable(detail="vertex tts unavailable")
            return b"RIFFfallback"

        with mock.patch.object(config, "AUDIO_AI_PROVIDER", "vertex"), \
             mock.patch.object(config, "AUDIO_TTS_MODEL", "vertex-tts"), \
             mock.patch.object(config, "GEMINI_TTS_MODEL", "gemini-3.8-flash-tts"), \
             mock.patch.object(config, "GEMINI_API_KEY", "test-key"), \
             mock.patch.object(ai, "get_v1beta_client", return_value="vertex-v1beta1"), \
             mock.patch.object(ai, "get_gemini_v1beta_fallback_client", return_value="gemini-v1beta"), \
             mock.patch.object(ai, "_call_tts", side_effect=fake_tts):
            wav = ai.synthesize_speech("Hello lesson")

        self.assertEqual(wav, b"RIFFfallback")
        self.assertEqual(tts_calls, [("vertex-v1beta1", "vertex-tts"), ("gemini-v1beta", "gemini-3.8-flash-tts")])

    def test_vertex_live_transparently_falls_back_to_gemini_api(self):
        import asyncio
        from app import live

        class FailingCtx:
            async def __aenter__(self):
                raise RuntimeError("vertex live 404")

            async def __aexit__(self, *args):
                return False

        class OkCtx:
            async def __aenter__(self):
                return "gemini-live-session"

            async def __aexit__(self, *args):
                return False

        failing_client = types.SimpleNamespace(
            aio=types.SimpleNamespace(live=types.SimpleNamespace(connect=lambda **kwargs: FailingCtx()))
        )
        ok_client = types.SimpleNamespace(
            aio=types.SimpleNamespace(live=types.SimpleNamespace(connect=lambda **kwargs: OkCtx()))
        )

        async def scenario():
            with mock.patch.object(config, "AUDIO_AI_PROVIDER", "vertex"), \
                 mock.patch.object(config, "AUDIO_LIVE_MODEL", "vertex-live"), \
                 mock.patch.object(config, "GEMINI_LIVE_MODEL", "gemini-4-live"), \
                 mock.patch.object(config, "GEMINI_API_KEY", "test-key"), \
                 mock.patch.object(ai, "get_v1beta_client", return_value=failing_client), \
                 mock.patch.object(ai, "get_gemini_v1beta_fallback_client", return_value=ok_client):
                async with live._connect_live(object()) as (sess, model):
                    return sess, model

        sess, model = asyncio.run(scenario())
        self.assertEqual(sess, "gemini-live-session")
        self.assertEqual(model, "gemini-4-live")


if __name__ == "__main__":
    unittest.main()
