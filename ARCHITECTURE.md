# Architecture: Curated SOP Learning Harness

Status: **Implemented (development mode MVP).** Production support (Firestore, Cloud Run container/deploy) is not built yet. See `CONTEXT.md` for current status and open questions.

## 1. Idea

The platform is a **harness around an LLM** with fixed-step workflows and role-scoped tools. The model understands SOPs, diffs versions, and writes questions and lessons. Deterministic code grades answers, updates mastery, and decides which concepts an employee still needs.

The split that matters most:

| The LLM does | Deterministic code does |
|---|---|
| Read SOP text and extract concepts | Decide whether an answer is correct |
| Compare two SOP versions and describe changes | Update mastery |
| Write assessment questions and remediation lessons | Decide which concepts an employee still needs |
| | Enforce roles, single-org login, and tool permissions |

The model proposes and writes. Code decides and records. This keeps grading and employee profiles trustworthy even when the model makes mistakes.

## 2. System Overview

```
                 Browser (vanilla JS + HTML)
                 admin view | employee view
                            |
                            v   REST + HMAC bearer token
        +-----------------------------------------------+
        |  FastAPI (target: Cloud Run)                  |
        |  auth (org id, email, password) | role check  |
        |  structured errors (errors.py)                |
        |  background job queue (jobs.py)               |
        |                                               |
        |   +---------------------------------------+   |
        |   |  HARNESS (harness.py + workflows.py)  |   |
        |   |                                       |   |
        |   |  Fixed-step workflows via traced Run  |   |
        |   |    - role-scoped tool registry        |   |
        |   |    - per-run trace saved to store     |   |
        |   |          |                            |   |
        |   |   Tool registry (tools.py)            |   |
        |   |    |            |            |        |   |
        |   |  Deterministic  LLM task     Store    |   |
        |   |  tools          tools        tools    |   |
        |   +---------------------------------------+   |
        |        |                |                     |
        |   Text extraction   Model gateway (ai.py)     |
        |   (PDF/DOCX/MD/TXT) AI_PROVIDER switch        |
        +--------|----------------|---------------------+
                 |                |
                 v                v
           uploaded file    Gemini API (testing)
                            Vertex AI  (submission)
                            Groq / Qwen (optional)

        Storage (store.py): JSON file (APP_ENV=development)
                            Firestore (APP_ENV=production, planned)
```

## 3. Components

### 3.1 Harness and workflows (`harness.py`, `workflows.py`)
- Implemented as **fixed-step workflows** (not a free-form function-calling loop).
- Two workflows run inside a traced `Run(goal, user)` context manager:
  - `publish_sop`: extracts text, extracts/diffs concepts, generates questions for new/changed concepts, validates, and saves the SOP version.
  - `build_course`: computes failed concepts and generates (or loads cached) lessons for each.
- Every tool invocation goes through `Run.call()`, which checks the caller's role against the tool's allowed roles and records a trace entry in the `runs` collection.

### 3.2 Tool registry (`tools.py`)
Tools are registered via `@tool(name, roles)` and can only be invoked by callers whose role is in `roles`:

| Tool | Type | Roles | Purpose |
|---|---|---|---|
| `extract_text` | deterministic | admin | Pull text from an uploaded PDF, DOCX, MD, or TXT |
| `extract_concepts` | LLM task | admin | Split SOP text into concepts; when given previous concepts, also diff (`added` / `changed` / `unchanged`) with change notes in the same call |
| `generate_questions` | LLM task | admin | Write multiple-choice questions (`QUESTIONS_PER_CONCEPT = 4`) per added/changed concept with answer key and explanation |
| `save_sop_version` | store | admin | Persist the new SOP version, concepts, questions, and removed concept keys |
| `compute_needed_concepts` | deterministic | admin, employee | Return concepts the employee still needs (`pending` and/or `failed`, rule in 5.1) |
| `write_lesson` | LLM task | employee | Write a grounded plain-text lesson for one concept using its source text (and old text + change note if changed) |

Grading and mastery writes (`submit_assessment`) are called directly by the API route in `learning.py`, never through the harness or LLM.

### 3.3 Model gateway (`ai.py`)
- Thin interface exposing `generate_text` and `generate_json` plus task prompts (`extract_concepts`, `generate_questions`, `write_lesson`).
- `AI_PROVIDER` selects `gemini` (Gemini API key), `vertex` (Vertex AI via ADC), or `groq` (Qwen via `httpx`). Each provider has its own model env var (`GEMINI_MODEL`, `VERTEX_MODEL`, `GROQ_MODEL`).
- Translates provider/HTTP errors into safe `AppError` subclasses (`errors.py`) and retries transient rate limits / outages up to 2 times with backoff. `generate_json` retries once on invalid JSON.

### 3.4 Background jobs (`jobs.py`)
- SOP publishing (including multi-file batch uploads, one job per file) and course generation run as background `asyncio` tasks executing blocking work in worker threads (`asyncio.to_thread`).
- A semaphore (`MAX_CONCURRENT_JOBS`, default 3) caps concurrent jobs; extra jobs wait in `queued`.
- A per-key lock prevents concurrent version uploads for the same SOP (`409 Conflict`) and blocks deleting an SOP while a version job is active.
- Progress stages are reported via callback and polled by the frontend via `/api/jobs`.

### 3.5 Storage (`store.py`)
- Four-operation document interface: `get`, `put`, `delete`, `list(**filters)`.
- Currently implemented as `LocalStore` backed by a gitignored JSON file (`LOCAL_DATA_PATH`, default `data/store.json`) with atomic file replacement and an `RLock`.
- `APP_ENV=production` is currently rejected at startup until the Firestore backend is added.

### 3.6 Text extraction (`extract.py`)
- Uses Python libraries (`pypdf` for PDF, `python-docx` for DOCX, UTF-8 decode for MD/TXT) before any LLM call.
- Rejects files over 10 MB or with fewer than 50 characters of extracted text (e.g., scanned image-only PDFs).

### 3.7 Error handling (`errors.py`, `main.py`)
- Every API error and job error is returned as `{"error": {"code", "message", "hint", "retryable", "error_id"}}`.
- Technical details and stack traces stay in server logs keyed by `error_id` and are never sent to the browser.

## 4. Workflows

### A. Publish an SOP or new version (admin)
1. Admin uploads one or more files or pastes text (`POST /api/admin/sops` or `POST /api/admin/sops/{id}/versions`). Each item queues a background `publish` job.
2. `extract_text` produces the SOP text (for file uploads).
3. `extract_concepts` splits the text into concepts and, for updates, diffs them against the previous version's concepts. `normalize_concepts` validates keys/statuses and preserves `last_changed_version` for unchanged concepts.
4. `generate_questions` creates 4 MCQs per `added` or `changed` concept; questions for `unchanged` concepts carry over. `build_questions` validates every concept has at least `QUESTIONS_SHOWN` (2) valid questions.
5. `save_sop_version` writes the new version and updates `latest_version`. The run trace is recorded in `runs`.

### B. Employee learning loop
1. Employee views SOPs and progress (`GET /api/employee/sops`).
2. **Assessment** (`GET /api/employee/sops/{id}/assessment`): serves 2 questions per needed concept (`pending` + `failed`), preferring unseen questions so retests rotate, and stores a single-use server-side assessment session.
3. **Grading** (`POST /api/employee/sops/{id}/assessment`): grades deterministically against the stored answer key, updates `mastery` per concept, and logs an attempt. If the SOP version changed mid-assessment, submission is rejected and the employee restarts.
4. **Remediation course** (`POST /api/employee/sops/{id}/course`): queues a background `course` job that runs `build_course` for `failed` concepts only, generating and caching lessons per `(sop_id, version, concept_key)`.
5. Employee retests only the failed concepts and repeats until all concepts are mastered.

### C. Admin tracking
Read-only and account management endpoints over the same store: list/inspect/delete SOPs, list/create/delete employees, and view per-employee concept states and recent attempts.

## 5. Core Rules

### 5.1 What an employee still needs (deterministic)
Each concept carries `last_changed_version`: the version where its content last changed. Unchanged concepts keep their old value; changed and added concepts get the new version number.

For one employee and one concept (`learning.concept_states`):
- **mastered**: passed, and the pass was recorded on a version `>= last_changed_version`
- **failed**: failed on a version `>= last_changed_version`
- **pending**: no record, or the record predates `last_changed_version`

Needed concepts = `pending` + `failed`.

### 5.2 Grounding
Every question and lesson is tied to a `concept_key` and SOP version. Prompts include the concept's `source_text` and instruct the model to rely only on it. Lessons for changed concepts also include `previous_text` and `change_note`.

### 5.3 Pass rule
A concept is passed when `score >= 0.7` (`PASS_THRESHOLD = 0.7`), evaluated in code. With `QUESTIONS_SHOWN = 2`, passing requires getting both questions right.

## 6. Guardrails

- **Role scoping:** Admin endpoints require `admin`; employee endpoints require `employee`; harness tools check `user["role"]` on every `Run.call()`.
- **Single-org scope:** `ORG_ID` from env is validated at login. Because this demo is single-org, store collections are not partitioned by `org_id`.
- **Answer key stays server-side:** Assessments sent to the browser omit `answer_index` and `explanation` until after grading.
- **Prompt injection:** SOP text is passed to prompts as quoted data, and the harness has no tools that send data out, change roles, or delete accounts/SOPs.
- **No agent-driven deletes:** Account and SOP deletion are plain admin API endpoints.
- **Secrets:** API keys and passwords come from env and never appear in prompts, traces, or client error payloads.

## 7. Observability

Each `Run` writes a record to the `runs` collection containing: `goal`, `user_id`, `trace` (ordered list of `{tool, args (truncated), status, ms}`), overall `status`, `duration_ms`, and `created_at`. (Model name and token counts are not currently recorded in `runs`.)

## 8. Production / Cloud Run Notes (Not Yet Built)

- Target: one Cloud Run service serving both FastAPI and the static frontend, listening on `$PORT`, using Firestore for state and Vertex AI for the model.
- **Statelessness caveat for background jobs:** In development, `jobs.py` runs background tasks in-process with an in-memory lock table (`_active`). On Cloud Run, in-process background tasks after an HTTP response can be CPU-throttled or terminated and in-memory locks won't coordinate across multiple instances. Production will need either Cloud Run with CPU always allocated and max-instances=1 (for a hackathon demo) or Cloud Tasks / Cloud Run Jobs + Firestore-backed locking.

## 9. Actual Layout

```
app/
  main.py        FastAPI app, lifespan (admin seed), exception handlers, static mount
  config.py      env settings (APP_ENV, AI_PROVIDER, per-provider models, keys, org/admin)
  auth.py        PBKDF2 password hashing, HMAC tokens, role dependencies
  errors.py      AppError hierarchy and server-side error reporting
  store.py       LocalStore (JSON file); Firestore backend planned for production
  extract.py     PDF / DOCX / MD / TXT text extraction
  ai.py          Model gateway (gemini, vertex, groq), retries, and task prompts
  harness.py     Role-scoped tool registry and traced Run
  tools.py       Tool registrations wrapping extract, ai, and learning
  learning.py    Deterministic concept normalization, mastery, assessments, grading, profiles
  workflows.py   Fixed-step workflows (publish_sop, build_course)
  jobs.py        Bounded async background job queue and stage tracking
  routes.py      Auth, admin, employee, and jobs API routers
frontend/        index.html, app.js, style.css
samples/         3 test SOPs (4 markdown files)
```
