# SOP Learning — Curated SOP Training Platform

An AI-powered Standard Operating Procedure (SOP) learning platform built with **FastAPI**, **Vanilla JS**, **Google Cloud (Cloud Run, Firestore, Cloud Storage, Vertex AI, Secret Manager)**, and the **Gemini 4** model family. When an SOP is published or revised, each employee gets a tailored course covering only what they still need to learn—combining SOP version diffs, retention checks for forgotten concepts, cached audio narration, and a real-time voice tutor.

### Quick Links
- **Live App (Cloud Run, `asia-south1`):** https://sop-learning-410717560163.asia-south1.run.app/
- **Architecture & Design:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Performance Benchmarks:** [benchmark.md](benchmark.md)
- **Sample SOPs:** [samples/](samples/)
- **Deployment Container:** [Dockerfile](Dockerfile) · [requirements-prod.txt](requirements-prod.txt) · [scripts/seed_firestore.py](scripts/seed_firestore.py)

### Demo Login Credentials

| Role | Org ID | Email | Password |
|---|---|---|---|
| **Admin** | `acme` | `admin@acme.com` | `admin123` |
| **Employee** | `acme` | `jane@acme.com` | `password` |

---

## Core Idea

> **Employee Course = (New or Changed SOP Concepts) + (Forgotten Existing Concepts) − (Retained Mastered Concepts)**

- **New employees (blank profile on an SOP):** Start directly with a pre-generated, shared learning course covering the full SOP (`0` extra LLM calls per employee), followed by an assessment.
- **Returning employees on an updated SOP:** Take a quick **retention pre-assessment** on *existing unchanged* concepts (to catch what they may have forgotten since last training). Unchanged concepts they still know keep credit; any forgotten ones are added alongside the new/changed concepts into a curated **update course**.
- **Targeted remediation:** Missed assessment items generate a focused review course covering only failed concepts. The answer key stays strictly server-side (correct answers and explanations are never leaked on failed attempts), and re-tests rotate unseen questions from a 4-MCQ pool per concept.

---

## Core Features

### Admin Workspace
- **Multi-format SOP ingestion:** Upload `.txt`, `.md`, `.pdf`, or `.docx` (up to 10 files concurrently) or paste text directly. Text extraction uses deterministic Python libraries (`pypdf`, `python-docx`).
- **SOP Categories & Library Management:** Assign custom or preset categories (`Finance`, `Security`, `HR`, `Operations`, `Safety`, `Compliance`, `General`), edit categories inline, inspect per-concept version diffs (`added`, `changed`, `unchanged`, `removed`), upload revised versions, and search/filter/sort by category.
- **Background Job Queue:** Bounded concurrent asyncio/thread worker pool (`MAX_CONCURRENT_JOBS`) with live per-stage progress, atomic per-SOP locking (`409` on concurrent duplicate version uploads), and automatic recovery of interrupted jobs on server restart.
- **Employee Management & Profiles:** Create/delete employee accounts, monitor per-SOP mastery across the org (searchable and filterable by status or SOP), and inspect individual concept-level profiles and assessment history.

### Employee Experience
- **Focused Learning Dashboard:** "Next Up" hero card with step tracker and SVG progress ring, responsive SOP grid, and instant search, status/category filters, and sorting.
- **2-Column LMS Course Reader:** Sticky lesson outline + single-lesson focused reader with `"What changed"` diff callouts, `"Missed question"` reminders, and highlighted `"Remember:"` takeaways.
- **Instant Cached Courses:** Lessons are pre-generated once during `publish_sop` and cached under `{sop_id}:{last_changed_version}:{concept_key}`—so unchanged concepts reuse cached lessons across SOP versions and employees open courses in **< 1 ms** with **0 LLM calls**.
- **Cached Lesson Audio (`gemini-3.8-flash-tts`):** One-click **Listen to lesson** narration synthesized once into 24 kHz WAV and cached on disk for instant replay by all employees.
- **Live Voice Tutor (`gemini-4-live`):** Bidirectional WebSocket voice tutor grounded strictly in the active concept's SOP source text and lesson, with 16 kHz mic streaming, gapless 24 kHz PCM playback, sub-second response latency, barge-in interruption, live transcripts, mute control, and text fallback.
- **2-Column Interactive Assessments:** Sticky question navigator (`1..N`), lettered `A/B/C/D` option tiles, live progress bar, and unanswered-question guard.

---

## Architecture

The system follows a **harness-driven fixed-step workflow architecture** (see [ARCHITECTURE.md](ARCHITECTURE.md) for the full design):

```mermaid
flowchart LR
    UI["Vanilla JS Frontend<br/>(Sidebar Shell, LMS Reader,<br/>Quiz Navigator, WebSocket Audio)"]
    API["FastAPI Routes & WS<br/>(routes.py, live.py, jobs.py)"]
    WF["Fixed-Step Workflows<br/>(publish_sop, build_course)"]
    HAR["Role-Scoped Harness<br/>(harness.py + tools.py)"]
    DET["Deterministic Learning Engine<br/>(learning.py: diffs, mastery,<br/>question rotation, grading)"]
    AI["Model Gateway (ai.py)<br/>gemini-4-hydrogen · gemini-3.8-flash-tts<br/>gemini-4-live · Vertex / Groq"]
    STORE["Storage & Audio Cache<br/>Local JSON + disk (dev)<br/>Firestore + Cloud Storage (prod)"]

    UI <--> API
    API --> WF
    API <--> DET
    API <--> AI
    WF --> HAR
    HAR --> DET
    HAR --> AI
    DET <--> STORE
    WF <--> STORE
```

### Key Architectural Principles
- **AI writes; deterministic code decides:** LLMs extract/diff concepts, generate grounded MCQs, write plain-text lessons, synthesize narration, and answer voice tutor questions. Deterministic code handles grading, mastery rules (`version >= last_changed_version`), question rotation, pre-assessment selection, and caching.
- **Role-scoped tool harness:** Workflows invoke tools through `harness.Run`, which enforces role permissions (`admin` vs. `employee`) and persists execution traces to the `runs` collection.
- **Provider abstraction & transparent fallback:** `AI_PROVIDER` switches cleanly between `vertex` (Vertex AI on GCP), `gemini` (Gemini API key), and `groq` (OpenAI-compatible Qwen), with automatic Vertex → Gemini API fallback across text/JSON, TTS, and Live Voice Tutor and safe `AppError` translation (`errors.py`) so raw provider errors or stack traces never reach the browser.
- **Cloud Run production architecture:** Stateless HTTP/WebSocket container (`python:3.12-slim`) listening on `$PORT`, backed by **Cloud Firestore (Native mode)** (`app/store.py`), **Cloud Storage** WAV audio caching (`app/audio_cache.py`), and **Secret Manager** in `APP_ENV=production`, while keeping a zero-dependency local JSON + disk mode for `APP_ENV=development`.

---

## Tech Stack & Models

| Layer | Technology |
|---|---|
| Backend | FastAPI, Uvicorn, Pydantic v2, `httpx` |
| Frontend | Vanilla HTML, CSS, JavaScript (no framework) |
| Document Extraction | `pypdf`, `python-docx` |
| Runtime | **Google Cloud Run** (`asia-south1`, `python:3.12-slim` via [Dockerfile](Dockerfile)) |
| Core LLM | **Vertex AI** (`gemini-2.5-flash`, `us-central1`) with transparent fallback to `gemini-4-hydrogen` (`google-genai`) |
| Lesson Audio (TTS) | `gemini-3.8-flash-tts` (24 kHz WAV, cached in **Cloud Storage** / local disk) |
| Live Voice Tutor | `gemini-4-live` (Live WebSocket API, `MINIMAL` thinking, `wss://` over Cloud Run) |
| Storage & Secrets | **Cloud Firestore (Native)** + **Cloud Storage** + **Secret Manager** (`production`) · Local JSON + disk (`development`) |

---

## Evaluations

All evaluations are automated and reproducible via [evals/run_evals.py](evals/run_evals.py), [tests/test_runtime_fixes.py](tests/test_runtime_fixes.py), and [tests/test_gcp_backends.py](tests/test_gcp_backends.py) against an isolated temporary store (**30 / 30 passing**):

### 1. Unit, Runtime & GCP Backend Regression Suite (`23 / 23 passed`, `< 1 s`)
Verifies orphaned-job recovery on restart, atomic `lock_key` concurrency (`409` on duplicate version uploads), fresh SOP reload inside background workers, safe job pruning, multi-loop `asyncio.Semaphore`, thread-safe AI client init, employee-only route enforcement (`403` for admins), `bool` rejection in integer index validation, cross-version lesson cache reuse, learn-first vs. retention pre-assessment flows, answer-key secrecy, SOP categories (`POST` + `PATCH`), pre-generated lessons, cached TTS cleanup, multi-turn `gemini-4-live` WebSocket bridging, plus `FirestoreStore`, `GCSAudioCache`, `seed_firestore.py`, and transparent Vertex AI → Gemini API fallback across text, TTS, and Live WebSockets.

### 2. Live Gemini AI Quality Evals (`7 / 7 passed`)
Tested end-to-end against `samples/expense-reimbursement-v1.md` → `samples/expense-reimbursement-v2.md` using live `gemini-4-hydrogen` and `gemini-3.8-flash-tts`:

| Eval | Status | Measured Result |
|---|---|---|
| **v1 Concept Extraction** | PASS | 11 concepts extracted (target 5–12), 11/11 grounded with `source_text` |
| **v1 Question Pool Quality** | PASS | 44/44 valid 4-option MCQs (exact 4/concept, valid int answer indices + explanations) |
| **v1 Pre-generated Lessons** | PASS | 11/11 cached, 11/11 plain text, 11/11 end with `Remember:`, avg **164 words** (target 120–220) |
| **Blank-Slate Instant Course** | PASS | `mode=learn`, 11/11 lessons served from cache (`0.00 s`, 0 LLM calls) |
| **v1 → v2 Concept Diff** | PASS | 12 concepts: 6 changed, 5 unchanged, 1 added, 0 removed; 6/6 changed with grounded `change_note` |
| **Retention Pre-assessment & Update Course** | PASS | Pre-assessed only the 5 unchanged concepts; forgetting 1 produced an 8/8 cached update course (`no_answer_leak=True`) |
| **Live TTS (`gemini-3.8-flash-tts`)** | PASS | Valid RIFF WAV (`3,403,760 bytes`, `70.8 s` @ `24,000 Hz`) |

---

## Benchmarks

Full benchmark methodology and per-stage breakdowns are documented in [benchmark.md](benchmark.md) (reproducible via [evals/run_benchmark.py](evals/run_benchmark.py)).

### Employee & API Latency (`0` LLM calls)

| Operation | p50 | p95 |
|---|---:|---:|
| `GET /healthz` | `0.63 ms` | `0.86 ms` |
| `GET /api/employee/sops` | `0.83 ms` | `0.99 ms` |
| `POST /api/employee/sops/{id}/course` *(cached)* | **`0.95 ms`** | `1.07 ms` |
| `GET /api/employee/sops/{id}/lessons/{key}/audio` *(cached WAV)* | **`1.06 ms`** | `1.21 ms` |
| Assessment start + submit & grade | **`5.43 ms`** | `6.07 ms` |
| `POST /api/auth/login` *(PBKDF2-SHA256, 200k)* | `15.62 ms` | `16.03 ms` |

### Live Gemini Pipeline (`expense-reimbursement-v1.md` → `v2.md`)

| Pipeline / Model | Measured Result | Notes |
|---|---|---|
| **v1 Publish (`gemini-4-hydrogen`)** | **`42.17 s`** *(down from `155.90 s` — **3.7× faster**)* | 8 concepts, 32 MCQs, 8 lessons in parallel (`16.67 s` wall time, avg `6.75 s`/lesson) |
| **v2 Diff Update (`gemini-4-hydrogen`)** | **`36.26 s`** *(down from `120.46 s` — **3.3× faster**)* | 6 changed, 2 unchanged → **−20% LLM calls** via unchanged concept reuse |
| **Lesson TTS (`gemini-3.8-flash-tts`)** | `16–18 s` cold / **`1.08 ms`** cached | **~0.30× RTF**; background pre-warmed after publish (`PREWARM_TTS=true`) |
| **Live Voice Tutor (`gemini-4-live`)** | **`339–409 ms` TTFA** | `500–633 ms` WebSocket connect; sub-second spoken reply start |

---

## Quickstart

### 1. Install dependencies
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 2. Configure environment
```bash
cp .env.example .env
```
Set `GEMINI_API_KEY` in `.env` (or configure `AI_PROVIDER=vertex` / `AI_PROVIDER=groq`).

Key environment variables:
- `APP_ENV=development`
- `AI_PROVIDER=gemini` (`gemini` | `vertex` | `groq`)
- `GEMINI_MODEL=gemini-4-hydrogen`
- `GEMINI_TTS_MODEL=gemini-3.8-flash-tts`, `GEMINI_TTS_VOICE=Kore`
- `GEMINI_LIVE_MODEL=gemini-4-live`
- `ORG_ID=acme`, `ADMIN_EMAIL=admin@acme.com`, `ADMIN_PASSWORD=admin123`
- `MAX_CONCURRENT_JOBS=3`

### 3. Run the app
```bash
.venv/bin/uvicorn app.main:app --reload --port 8000
```
Open **http://localhost:8000** and sign in with the seeded admin (`acme` / `admin@acme.com` / `admin123`). Sample SOPs are provided in `samples/`.

### 4. Run tests, evals, and benchmarks
```bash
# Unit & runtime regression tests (offline, < 1s)
.venv/bin/python -m unittest discover -s tests -v

# Full evaluation suite (unit tests + live Gemini quality evals)
.venv/bin/python evals/run_evals.py

# Performance & AI pipeline benchmark
.venv/bin/python evals/run_benchmark.py
```

---

## Project Structure

```text
app/
  ai.py          # Multi-provider model gateway (Vertex AI, Gemini API fallback, Groq, TTS)
  audio_cache.py # Lesson WAV cache (LocalAudioCache in dev, GCSAudioCache in prod)
  auth.py        # PBKDF2 password hashing, HMAC bearer tokens, role dependencies
  config.py      # Environment configuration & model defaults
  errors.py      # User-safe AppError hierarchy with server-side reference IDs
  extract.py     # Library-based text extraction (.txt, .md, .pdf, .docx)
  harness.py     # Role-scoped tool registry & traced Run execution
  jobs.py        # Bounded asyncio/thread background job queue + restart recovery
  learning.py    # Deterministic concept diffs, mastery, assessments, grading
  live.py        # Gemini Live WebSocket voice tutor bridge with Vertex -> Gemini fallback
  main.py        # FastAPI app, startup seeding/recovery, error handlers, static mount
  routes.py      # Auth, Admin, Employee, Jobs, Audio, and Live WS endpoints
  store.py       # Document store (LocalStore in dev, FirestoreStore in prod)
  tools.py       # Harness tool registrations
  workflows.py   # Fixed-step workflows (publish_sop, cached_course, build_course, audio)
frontend/
  index.html     # App shell (persistent sidebar + workspace)
  style.css      # Multi-pane layout & component styling
  app.js         # SPA views, search/filter/sort, LMS reader, quiz navigator, Web Audio API
scripts/
  seed_firestore.py      # One-off migration script to seed Firestore from data/store.json
tests/
  test_runtime_fixes.py  # 16 automated unit & runtime regression tests
  test_gcp_backends.py   # 7 Firestore, GCS, Vertex->Gemini fallback & seed script tests
evals/
  run_evals.py           # End-to-end live Gemini AI quality evaluation suite
  run_benchmark.py       # API + live LLM / TTS / Live API benchmark runner
samples/                 # 13 sample SOP documents (including v1 -> v2 diff pairs)
Dockerfile               # Cloud Run container (python:3.12-slim)
requirements-prod.txt    # Production GCP deps (google-cloud-firestore, google-cloud-storage)
ARCHITECTURE.md          # Detailed system architecture & design decisions
benchmark.md             # Full measured benchmark report
```
