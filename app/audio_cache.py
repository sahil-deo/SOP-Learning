"""Lesson WAV audio cache: local filesystem in dev, Cloud Storage (GCS) in production."""
import logging
import os

from . import config

log = logging.getLogger("sop.audio_cache")


class LocalAudioCache:
    def __init__(self, directory: str):
        self.directory = directory

    def _path(self, name: str) -> str:
        return os.path.join(self.directory, name)

    def get(self, name: str) -> bytes | None:
        path = self._path(name)
        if not os.path.exists(path):
            return None
        with open(path, "rb") as f:
            return f.read()

    def put(self, name: str, data: bytes) -> None:
        os.makedirs(self.directory, exist_ok=True)
        path = self._path(name)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)

    def delete_prefix(self, prefix: str) -> None:
        if not os.path.isdir(self.directory):
            return
        for entry in os.listdir(self.directory):
            if entry.startswith(prefix):
                try:
                    os.remove(os.path.join(self.directory, entry))
                except OSError:
                    pass


class GCSAudioCache:
    """Cloud Storage bucket cache for synthesized WAV narration."""

    def __init__(self, bucket_name: str, prefix: str = "audio/", client=None):
        self.bucket_name = bucket_name
        self.prefix = prefix.lstrip("/")
        if self.prefix and not self.prefix.endswith("/"):
            self.prefix += "/"
        if client is not None:
            self.client = client
        else:
            from google.cloud import storage

            self.client = storage.Client(project=config.GCP_PROJECT or None)
        self.bucket = self.client.bucket(bucket_name)

    def _blob_name(self, name: str) -> str:
        return f"{self.prefix}{name.lstrip('/')}"

    def get(self, name: str) -> bytes | None:
        blob = self.bucket.blob(self._blob_name(name))
        if not blob.exists():
            return None
        return blob.download_as_bytes()

    def put(self, name: str, data: bytes) -> None:
        blob = self.bucket.blob(self._blob_name(name))
        blob.upload_from_string(data, content_type="audio/wav")

    def delete_prefix(self, prefix: str) -> None:
        full_prefix = f"{self.prefix}{prefix.lstrip('/')}"
        for blob in self.client.list_blobs(self.bucket_name, prefix=full_prefix):
            try:
                blob.delete()
            except Exception as e:
                log.warning("Failed to delete GCS audio blob %s: %s", getattr(blob, "name", "?"), e)


def create_audio_cache():
    if config.APP_ENV == "production" and config.GCS_AUDIO_BUCKET:
        return GCSAudioCache(config.GCS_AUDIO_BUCKET)
    return LocalAudioCache(config.LOCAL_AUDIO_DIR)


audio_cache = create_audio_cache()
