import os

from dotenv import load_dotenv

load_dotenv()

APP_ENV = os.getenv("APP_ENV", "development").lower()
if APP_ENV not in ("development", "production"):
    raise RuntimeError(f"Unsupported APP_ENV '{APP_ENV}' (expected 'development' or 'production')")

AI_PROVIDER = os.getenv("AI_PROVIDER", "gemini").lower()
AUDIO_AI_PROVIDER = (os.getenv("AUDIO_AI_PROVIDER") or AI_PROVIDER).lower()
# One model setting per provider; AI_MODEL is whichever matches AI_PROVIDER (there is no single AI_MODEL env var).
GEMINI_MODEL = os.getenv("GEMINI_MODEL") or "gemini-4-hydrogen"
GEMINI_TTS_MODEL = os.getenv("GEMINI_TTS_MODEL") or "gemini-3.8-flash-tts"
GEMINI_TTS_VOICE = os.getenv("GEMINI_TTS_VOICE") or "Kore"
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL") or "gemini-4-live"
VERTEX_MODEL = os.getenv("VERTEX_MODEL") or "gemini-2.5-flash"
VERTEX_TTS_MODEL = os.getenv("VERTEX_TTS_MODEL") or GEMINI_TTS_MODEL
VERTEX_LIVE_MODEL = os.getenv("VERTEX_LIVE_MODEL") or GEMINI_LIVE_MODEL
GROQ_MODEL = os.getenv("GROQ_MODEL") or "qwen/qwen3.8-27b"
AI_MODEL = {"gemini": GEMINI_MODEL, "vertex": VERTEX_MODEL, "groq": GROQ_MODEL}.get(AI_PROVIDER, "")
AUDIO_TTS_MODEL = VERTEX_TTS_MODEL if AUDIO_AI_PROVIDER == "vertex" else GEMINI_TTS_MODEL
AUDIO_LIVE_MODEL = VERTEX_LIVE_MODEL if AUDIO_AI_PROVIDER == "vertex" else GEMINI_LIVE_MODEL
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GCP_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "")
GCP_LOCATION = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
FIRESTORE_DATABASE = os.getenv("FIRESTORE_DATABASE", "(default)")
GCS_AUDIO_BUCKET = os.getenv("GCS_AUDIO_BUCKET", "").strip()

LOCAL_DATA_PATH = os.getenv("LOCAL_DATA_PATH", "data/store.json")
LOCAL_AUDIO_DIR = os.path.join(os.path.dirname(LOCAL_DATA_PATH) or ".", "audio")

SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-change-me")
ORG_ID = os.getenv("ORG_ID", "acme").strip().lower()
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@acme.com").strip().lower()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")

TOKEN_TTL_SECONDS = 12 * 60 * 60
PASS_THRESHOLD = 0.7
QUESTIONS_PER_CONCEPT = 4  # generated per concept (the pool)
QUESTIONS_SHOWN = 2  # shown per concept in each assessment
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_FILES_PER_UPLOAD = 10
MAX_CONCURRENT_JOBS = max(1, int(os.getenv("MAX_CONCURRENT_JOBS", "3")))  # SOPs processed at the same time
LESSON_WORKERS = max(1, int(os.getenv("LESSON_WORKERS", "4")))  # concurrent lesson generations per SOP
PREWARM_TTS = os.getenv("PREWARM_TTS", "true").lower() in ("1", "true", "yes")
