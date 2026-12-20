# SOP Learning — Performance & AI Pipeline Benchmark

_Measured on 2026-12-19 using [evals/run_benchmark.py](evals/run_benchmark.py) against an isolated temporary store (`data/store.json` untouched)._

## Environment

| Parameter | Value |
|---|---|
| OS / Arch | `Darwin 25.6.0 (arm64)` |
| Python | `3.14.7` |
| AI Provider | `gemini` |
| Core LLM | `gemini-4-hydrogen` (`MEDIUM` thinking for extraction/diff, `LOW` for MCQs & lessons) |
| Lesson Workers | `LESSON_WORKERS=4` (parallel `ThreadPoolExecutor`) + `PREWARM_TTS=true` |
| TTS Model | `gemini-3.8-flash-tts` (voice: `Kore`) |
| Live Voice Tutor Model | `gemini-4-live` (`thinking_level="MINIMAL"`) |
| Sample SOPs | `samples/expense-reimbursement-v1.md` → `v2.md` (8 sections; 6 changed, 2 unchanged) |

---

## 1. Local API & Deterministic Endpoint Latency

Measured via FastAPI `TestClient` after a 1-call warmup, backed by `LocalStore` JSON persistence.

| Endpoint / Operation | Iterations | Min (ms) | p50 (ms) | Avg (ms) | p95 (ms) | Max (ms) | LLM Calls |
|---|---:|---:|---:|---:|---:|---:|---:|
| `GET /healthz` | 50 | 0.58 | 0.63 | 0.67 | 0.86 | 1.02 | 0 |
| `GET /api/admin/sops` | 50 | 0.76 | 0.80 | 0.85 | 0.93 | 2.38 | 0 |
| `GET /api/employee/sops` | 50 | 0.78 | 0.83 | 0.85 | 0.99 | 1.10 | 0 |
| `POST /api/employee/sops/{id}/course` *(cached)* | 50 | 0.90 | **0.95** | 0.96 | 1.07 | 1.12 | 0 |
| `GET /api/employee/sops/{id}/lessons/{key}/audio` *(cached WAV)* | 30 | 0.93 | **1.06** | 1.06 | 1.21 | 1.31 | 0 |
| Assessment start + submit & grade (`GET` + `POST`) | 20 | 4.80 | **5.43** | 5.51 | 6.07 | 7.45 | 0 |
| `POST /api/auth/login` *(PBKDF2-SHA256, 200k rounds)* | 10 | 15.43 | 15.62 | 15.70 | 16.03 | 16.03 | 0 |

**Takeaway:** Every employee-facing interaction (`My learning`, opening a pre-generated course, playing cached lesson audio, taking & grading an assessment) completes in **< 6 ms p50** with **zero LLM calls**.

---

## 2. Live SOP Publishing Pipeline (`gemini-4-hydrogen`) — Before vs. After Optimization

End-to-end breakdown publishing `expense-reimbursement-v1.md` (8 concepts, 32 MCQs) followed by `expense-reimbursement-v2.md` (6 changed, 2 unchanged).

### Optimized Pipeline (Parallel Lessons + Tuned Thinking Levels)

| Stage | v1 Publish (8 added) | v2 Update (6 changed, 2 unchanged) | Delta (v1 → v2) |
|---|---:|---:|---:|
| Text extraction (`extract.py`) | `0.01 ms` | `0.04 ms` | — |
| Concept extraction & diff (`MEDIUM` thinking) | `7.73 s` | `7.91 s` | `+0.18 s` |
| Question generation (`LOW` thinking, 4 MCQs/concept) | `17.76 s` *(32 MCQs)* | `13.66 s` *(24 new + 8 reused)* | `-4.10 s` |
| Lesson pre-generation (`LOW` thinking, 4 workers wall time) | **`16.67 s`** *(8 lessons, avg 6.75 s)* | **`14.66 s`** *(6 lessons, avg 6.86 s)* | `-2.01 s` |
| **Total publish time** | **`42.17 s`** | **`36.26 s`** | **`-5.91 s (-14.0%)`** |
| **Total LLM calls** | **10** | **8** | **`-2 calls (-20.0%)`** |

### Before vs. After Bottleneck Fixes

| Metric | Baseline (Sequential + `HIGH` thinking) | Optimized (4 Workers + `MEDIUM`/`LOW` thinking) | Speedup |
|---|---:|---:|---:|
| **v1 Total Publish Time** | `155.90 s` | **`42.17 s`** | **`3.7× faster (-73.0%)`** |
| **v1 Lesson Phase (wall time)** | `125.36 s` | **`16.67 s`** | **`7.5× faster (-86.7%)`** |
| **v1 Avg Single-Lesson Latency** | `15.67 s` | **`6.75 s`** | **`2.3× faster (-56.9%)`** |
| **v2 Total Diff Publish Time** | `120.46 s` | **`36.26 s`** | **`3.3× faster (-69.9%)`** |
| **v2 Lesson Phase (wall time)** | `89.96 s` | **`14.66 s`** | **`6.1× faster (-83.7%)`** |
| **v2 Question Generation** | `20.78 s` | **`13.66 s`** | **`1.5× faster (-34.3%)`** |
| **Concept Diff Accuracy** | 6 changed, 2 unchanged | **6 changed, 2 unchanged** | Unchanged (100%) |

### Per-Lesson Generation Latency (`write_lesson`, `LOW` thinking)
- **v1 (8 lessons):** `4.95 s` min / `6.75 s` avg / `8.91 s` max (`16.67 s` total wall time across 4 workers)
- **v2 (6 changed lessons):** `5.58 s` min / `6.86 s` avg / `8.32 s` max (`14.66 s` total wall time across 4 workers)
- **Unchanged concepts (2 in v2):** **0 s / 0 LLM calls** (reused both questions and cached lessons via `{sop_id}:{last_changed_version}:{concept_key}`).

---

## 3. Live Audio & Voice Tutor Benchmarks

### Lesson Narration TTS (`gemini-3.8-flash-tts`, voice `Kore`)

| Metric | Measured Value |
|---|---|
| Cold synthesis latency (first play) | **`16.02 s`** |
| Output WAV size | `2,566,640 bytes` (~2.45 MB) |
| Audio duration | `53.31 s` (`24,000 Hz`, 16-bit mono WAV) |
| Real-Time Factor (RTF = gen time / audio duration) | **`0.301×`** (3.3× faster than real time) |
| Warm cached playback (`GET .../audio`, p50) | **`1.06 ms`** (~15,000× faster than cold synthesis) |

### Live Voice Tutor (`gemini-4-live`, `thinking_level="MINIMAL"`)

| Metric | Measured Value |
|---|---|
| WebSocket session connect (`client.aio.live.connect`) | **`632.6 ms`** |
| **Time to First Audio (TTFA)** | **`339.4 ms`** |
| Full spoken response turn | `6,714.0 ms` (`299,522 bytes` of 24 kHz PCM ≈ 6.24 s audio) |

---

## 4. Quality & Regression Verification Summary

From [evals/run_evals.py](evals/run_evals.py) and [tests/test_runtime_fixes.py](tests/test_runtime_fixes.py):
- **Unit & Runtime Regression Suite:** `16 / 16` passed (`0.85 s`)
- **Live Gemini AI Quality Evals:** `7 / 7` passed (concept grounding, 4-option MCQ validity, `Remember:` plain-text lessons averaging 164 words, v1 → v2 diff accuracy, retention pre-assessment on unchanged concepts only, answer-key secrecy, and live WAV TTS)

---

## How to Reproduce

```bash
.venv/bin/python evals/run_benchmark.py
.venv/bin/python evals/run_evals.py
.venv/bin/python -m unittest discover -s tests -v
```
