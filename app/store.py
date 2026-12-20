"""Document store abstraction: LocalStore (JSON file in dev) and FirestoreStore (Native Firestore in prod)."""
import copy
import json
import os
import threading

from . import config


class LocalStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.data = {}
        if os.path.exists(path):
            with open(path) as f:
                self.data = json.load(f)

    def _save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    def get(self, col, doc_id):
        with self.lock:
            return copy.deepcopy(self.data.get(col, {}).get(doc_id))

    def put(self, col, doc_id, doc):
        with self.lock:
            self.data.setdefault(col, {})[doc_id] = copy.deepcopy({**doc, "id": doc_id})
            self._save()

    def delete(self, col, doc_id):
        with self.lock:
            if self.data.get(col, {}).pop(doc_id, None) is not None:
                self._save()

    def list(self, col, **filters):
        with self.lock:
            docs = self.data.get(col, {}).values()
            return [copy.deepcopy(d) for d in docs if all(d.get(k) == v for k, v in filters.items())]


class FirestoreStore:
    """Cloud Firestore (Native mode) backend exposing the same 4-method interface as LocalStore."""

    def __init__(self, project: str | None = None, database: str = "(default)", client=None):
        if client is not None:
            self.client = client
            self._field_filter = None
        else:
            from google.cloud import firestore
            from google.cloud.firestore_v1.base_query import FieldFilter

            self.client = firestore.Client(project=project or None, database=database)
            self._field_filter = FieldFilter

    def get(self, col, doc_id):
        snap = self.client.collection(col).document(doc_id).get()
        if not snap.exists:
            return None
        data = snap.to_dict() or {}
        data["id"] = doc_id
        return copy.deepcopy(data)

    def put(self, col, doc_id, doc):
        payload = copy.deepcopy({**doc, "id": doc_id})
        self.client.collection(col).document(doc_id).set(payload)

    def delete(self, col, doc_id):
        self.client.collection(col).document(doc_id).delete()

    def list(self, col, **filters):
        query = self.client.collection(col)
        for k, v in filters.items():
            if self._field_filter is not None:
                query = query.where(filter=self._field_filter(k, "==", v))
            else:
                query = query.where(k, "==", v)
        out = []
        for snap in query.stream():
            data = snap.to_dict() or {}
            data["id"] = snap.id
            out.append(copy.deepcopy(data))
        return out


def create_store():
    if config.APP_ENV == "production":
        return FirestoreStore(project=config.GCP_PROJECT or None, database=config.FIRESTORE_DATABASE)
    return LocalStore(config.LOCAL_DATA_PATH)


store = create_store()
