# Personal Audiobook App — Architecture Document

Dec 13, 2026 · Kioku

This document has three parts:

- **Part I — Architecture**: components, processing pipeline, data model, API, app and deployment.
- **Part II — System Design**: requirements, estimates, main flow, deep dives, security, failure modes and trade-offs.
- **Part III — D2 Diagrams**: nine diagrams, from the overview down to each processing flow. Sources and rendered images live in `diagrams/`.

---

# Part I — Architecture

## 1. Overview

The system runs on one cloud server (VM) and is used through a mobile app. Processing flow: receive a book file, let the user review and edit metadata, read the chapters already defined in the book, render audio with Vietnamese TTS on a serverless GPU, then play it in the app. The app is for personal, non-commercial use, with a single account.

**Goals**

- Upload EPUB, PDF with a text layer, or TXT; review and edit metadata; get back an audiobook split into chapters, each playable on its own.
- Choose a built-in voice or clone a voice from a short audio sample.
- Track processing progress and the expected finish time; get notified when a book is done.
- Change playback speed instantly without re-rendering.
- Cover the basic listening features: library, resume where you left off, bookmarks, sleep timer, offline listening, background playback.
- Use open-source TTS models on a per-second-billed serverless GPU; no paid TTS API.

**Non-goals**

- No multiple users, no payments, no book distribution.
- No OCR of scanned books in the MVP.
- No real-time rendering on play: audio is rendered ahead of time in batches and stored.

**Design principles**

1. The unit of processing is the **chapter**: rendering, storage, playback and progress are all tracked per chapter.
2. Audio is named by its content and never overwritten: changing the voice or editing text produces a new version.
3. The TTS engine is replaceable: every model goes through one shared interface.
4. The app has a single entry point, Caddy on port 443. The serverless GPU never connects to the server; it only reads and writes MinIO through presigned URLs. Every other service lives only inside the Docker network.

**Glossary**

| Term | Meaning in this document |
| --- | --- |
| Segment | A short piece of text (one or a few sentences) fed to the model in one call |
| Render | One audio version of a whole book with one voice (table `renders`). "Rendering a chapter" means synth followed by assemble |
| Synth | Generating WAV for segments, done by worker-tts |
| Assemble | Concatenating WAVs, normalizing loudness, encoding m4a; done by worker-cpu |
| RTF | Real-time factor = render time ÷ audio duration. RTF < 1 means rendering is faster than real time |
| ETA | Expected times: when listening can start (chapter 1 done) and when the whole book is done |

## 2. High-level architecture

![System overview](diagrams/01-overview.svg)

The app only calls the API through Caddy; audio bytes go straight from MinIO via presigned URLs. worker-cpu takes jobs from the queue in Postgres and reads and writes files on MinIO. Audio generation runs on a serverless GPU endpoint (worker-tts): a dispatcher inside worker-cpu sends groups of segments to the endpoint, the endpoint writes WAVs directly to MinIO via presigned URLs, and the platform takes care of starting and stopping GPUs. In addition, the API pushes progress to the app over SSE, and worker-cpu sends push notifications through FCM when a book is done.

## 3. Book processing pipeline

Each book goes through 7 stages, matching the 7 stages on the Processing screen. Results are delivered per chapter: as soon as a chapter finishes stage 6 the app is notified and that chapter can be played, without waiting for the whole book. Stages 1–4 take seconds to a few minutes. Stage 5 (synth) takes almost all of the time.

1. **Upload** (presigned PUT, the app uploads straight to MinIO): the app computes sha256 on the device and calls `POST /books/init`. If the book already exists, the API returns it immediately and nothing is uploaded. For a new book, the API creates a record right away in status `uploading` (the book card appears on the Processing screen from this moment), together with a presigned PUT URL pointing at `books/{book_id}/source.{epub,pdf,txt}` (the format comes from the file name). The app uploads in the background, shows a percentage, then calls `POST /books/{id}/uploaded`. The API checks the object (exists, correct size, correct sha256), moves the book to `uploaded` and creates a `parse_book` job. Records stuck in `uploading` for more than 24 hours are cleaned up together with their partial objects.
2. **Extract metadata**: read title, authors, cover, language… from the file (see 3.1).
3. **Await confirmation**: the book is in status `review`. The user edits metadata, reviews the chapter list, picks a voice and confirms. Meanwhile stage 4 has already run in the background so the chapter list is ready.
4. **Read chapters and normalize** (job `parse_book`, on worker-cpu):
   - Chapters are taken as-is from the book's table of contents. The system does not re-split, merge, split or post-process them.
   - EPUB: read the table of contents from `nav` (EPUB 3) or `toc.ncx` (EPUB 2). Each leaf entry is a chapter; parent entries (e.g. "Part I") are only used for grouping in the UI. A chapter's content is everything between its entry and the next one, read in spine order with `ebooklib` + BeautifulSoup.
   - Books without a table of contents: each spine file is a chapter.
   - PDF with a text layer (M3.3, `app/ingest/pdf.py`, no OCR): text from each page's text layer; running headers/footers and page numbers removed, lines joined into paragraphs. Chapters come from the PDF outline (bookmarks) when it has at least two entries, else from heading heuristics (`chapterize`). A PDF without a usable text layer fails with `pdf_no_text_layer`, a password-protected one with `pdf_encrypted`.
   - TXT (M3.3, `app/ingest/txt.py`): encoding detected (BOM, UTF-16, UTF-8, else windows-1258); blank lines separate paragraphs, hard-wrapped lines are joined; chapters from heading heuristics (`chapterize`).
   - Because PDF/TXT extraction is heuristic, the app shows the beginning of every chapter (`GET /books/{id}/preview`) during review, before the user confirms.
   - Vietnamese normalization, keeping `text_display` (for display) and `text_tts` (for reading) side by side: Unicode NFC; numbers, dates, times, percentages and currency spelled out; Roman numerals in headings read out; abbreviation and pronunciation lexicon applied (table `lexicon`); footnote markers removed.
   - Sentence splitting (`underthesea` or regex), then merging or cutting into segments that fit the engine's `max_chars`. Each segment has an order, a kind (`intro`, `heading` or `body`) and `pause_after_ms`. This cutting happens only inside a chapter and never changes chapter boundaries.
5. **Render audio** (job `synth_chapter`, the dispatcher sends it to the serverless GPU endpoint): generate WAV for segments not yet in the cache, stored per segment as a checkpoint.
6. **Concatenate and encode** (job `assemble_chapter`, worker-cpu): join segments with silences, run `ffmpeg loudnorm`, encode m4a, write the timings file and upload. **A finished chapter is reported immediately**: set `chapter_audio.status` to `done`, emit a `chapter_ready` event over SSE, and create a `send_push` job for that chapter.
7. **Complete**: when the last chapter is done, send a "whole book is ready" notification and move the book into the library.

### 3.1 Metadata at ingest

After upload the book is in status `review`. The app shows a metadata form prefilled with extracted values, next to a preview of the chapter list. The user edits and confirms; only then can rendering start. Chapter parsing still runs in the background in parallel because it is fast, so there is no waiting.

| Field | Automatic source | Effect of editing |
| --- | --- | --- |
| Title | EPUB `dc:title`, PDF info dictionary, file name | Display, search, spoken intro at the start of the audio |
| Authors (multiple) | EPUB `dc:creator`, PDF `Author` | Display, library filters, spoken intro |
| Cover | Cover image in the EPUB, or a snapshot of PDF page 1 | Display only; another image can be uploaded |
| Language | EPUB `dc:language`, or detected from text | Selects the text normalizer and engine; editing re-runs normalization |
| Series and volume | EPUB `calibre:series` if present | Groups books by series in the library |
| Description, publisher, year, ISBN | EPUB `dc:description`, `dc:publisher`, `dc:date`, `dc:identifier` | Display only |
| Genres (tags) | EPUB `dc:subject` | Library filters |
| Spoken title and author | Defaults to the written names | Used for the intro at the start of chapter 1 (e.g. phonetic spelling of foreign names) |

- The original extracted values are kept in `metadata_extracted`, so they can be restored and compared with the edited version.
- Optional: a "Look up by ISBN" button to fetch more information from Open Library. It only suggests; the user still has to confirm.
- After confirmation, metadata can still be edited at any time with `PATCH /books/{id}`. Only language and spoken names change the audio (the intro or affected segments become `stale`). Other fields only change the display.
- Extra APIs: `PUT /books/{id}/cover` (upload cover), `POST /books/{id}/confirm` (move `review` to `ready`, unlocking rendering).

### 3.2 Editing content after rendering

When text, the pronunciation lexicon or the language is edited, only segments whose `segment_key` changed need re-rendering. Chapters containing them become `stale` and are queued at low priority. The chapter list always follows the book's table of contents and cannot be edited. Full rules in Part II, section 6.

## 4. TTS engine and voices

Every model goes through one shared `TTSEngine` interface, so several models can be run on the same chapter and compared by ear before picking the default.

```python
class TTSEngine(Protocol):
    name: str            # "vieneu-v3-turbo"
    version: str         # part of the audio cache key
    sample_rate: int
    max_chars: int       # maximum segment length
    supports_clone: bool

    def load(self, device: str) -> None: ...
    def prepare_voice(self, voice: Voice) -> VoiceState: ...   # cached embedding or processed reference audio
    def synthesize(self, texts: list[str], voice: VoiceState) -> list[np.ndarray]: ...
```

**Default engine: ElevenLabs (hosted API).** The GPU plan below is deferred: the default engine is
ElevenLabs `eleven_v4` with the shared-library Vietnamese voice "Nhật Phong"
(`voice_id` `6adFm46eyy74snVn6YrT`, seed 42), wrapped as `ElevenLabsEngine` (`app/tts/elevenlabs.py`,
engine `elevenlabs`, version `1`, 24 kHz PCM, no cloning). The fake engine and the GPU endpoint
clients stay, so a self-hosted engine can come back as a fallback.

- **Where it runs**: in the dispatcher process, not on a GPU endpoint. `make_endpoint_client`
  returns a `RoutingClient`: engines in `tts_inprocess_engines` (default `["elevenlabs"]`) go to
  the `InProcessClient` (same `SynthHandler`: anomaly check, WAV encode, presigned PUT), the
  others to the configured endpoint kind, created lazily. One request per segment, at most
  `elevenlabs_max_concurrency` (3, the Starter plan's limit) at a time; 429/5xx are retried
  with backoff honouring `Retry-After`.
- **Privacy**: the text of every book rendered with an ElevenLabs voice is sent to ElevenLabs
  (a third-party service). Use a self-hosted engine for books that must not leave the server.
- **Cost**: ~0.4 credit per character of `text_tts` with `eleven_v4` (~66 ms of audio per
  character, so a 9-hour book of ~500k characters is ~200k credits). `GET /books/{id}` returns
  `tts_chars` and `estimated_tts_credits` per engine (`tts_credits_per_char`) so the app shows
  the cost before confirming. Billed credits (`character-cost` header) are counted in the
  Prometheus counter `kioku_tts_credits_total{engine,model}`.
- **Never paying twice**: segments are content-addressed and cached in MinIO as before; in
  addition the engine keeps recent audio in an in-memory LRU (`elevenlabs_cache_mb`) keyed by
  everything the API sees, so the handler's item-by-item retry of a failed batch and a resend
  after an upload error or a quota stop do not re-bill texts that already succeeded. Only the
  anomaly re-render (`seed + 1`) is billed again, deliberately.
- **Quota and auth**: credits used up (401/402 `quota_exceeded`) or a missing/invalid key
  (`auth_failed`) are request-level, non-retryable errors: the `synth_chapter` job fails at once,
  its chapter becomes `failed` (never silence), a `render_failed` SSE event carries the code, and
  `GET /processing` shows `render_error`. After topping up, "retry failed chapters" resumes. A
  provider outage that outlasts the engine's retries (`engine_unavailable`) is retryable: the
  dispatcher waits with backoff, like for an unavailable GPU endpoint.

**Candidate models** (all run offline; deferred, see above)

| Model | Voice cloning | Hardware | License, notes |
| --- | --- | --- | --- |
| [VieNeu-TTS v3 Turbo](https://github.com/pnnbao97/VieNeu-TTS) | Yes, 3–8 s sample | Best on GPU; quantized GGUF available | Latest open-source release. v4 is not open source, API only |
| [V-TTS (valtec)](https://github.com/tronghieuit/valtec-tts) | Yes, zero-shot 3–10 s | CPU, ~75M parameters | Distinguishes Northern/Southern accents |
| [VietTTS](https://pypi.org/project/viet-tts/) | Yes, via audio prompt | GPU | Code Apache 2.0, model CC BY-NC (fine for non-commercial use) |
| [viXTTS](https://github.com/thinhlpg/vixtts-demo) | Yes, ~6 s sample | GPU | Based on XTTS, multilingual |

If a self-hosted engine comes back, worker-tts runs on a serverless GPU, so high-quality models can be preferred over lightweight CPU models. The first task is to benchmark the models on the exact GPU type to be rented: measure RTF, judge the quality of the Northern voice, and compute the cost per hour of audio.

**Voice management**

- Two kinds: `preset` (the model's built-in voices) and `cloned` (from audio you upload or record in the app).
- Reference audio processing: convert to mono, resample, trim silence, denoise, limit to 5–10 seconds. Store a transcript if the model needs one.
- After creating a voice, render a fixed sample sentence to preview it before using it for a whole book.
- Each voice × engine pair has its own settings (temperature, base speed, accent) stored in `voices.params`.
- Only clone your own voice or the voice of someone who has consented. Add a consent checkbox when uploading a voice.

**Default and custom voices**: the default voice is "Nhật Phong" on ElevenLabs, created by `python -m app.cli seed-voices` when an ElevenLabs key is configured (otherwise the fake-engine preset, for dev and tests). Custom voices learned from the user's own voice come at two levels:

1. Quick clone (zero-shot) from 5–10 seconds of audio. No training, usable immediately.
2. Fine-tune: if the quick clone is not close enough, train the model further on a few dozen minutes of clean recordings. Training runs once on a serverless GPU (a separate job) and the result is stored as a new voice in `voices`.

**Speaking rate**: the base rate is set at render time (an engine parameter, default 1.0). Listening speed (0.5–3.0x) is handled by the player with pitch-preserving time-stretch, so changing speed requires no re-render.

**Sentences with English words**: VieNeu supports Vietnamese–English code-switching. For other models, add English terms to the pronunciation lexicon during normalization.

## 5. Data model

The whole schema lives in Postgres, in five groups. The key table is `renders`: a book can have several audio versions (one per voice), and each chapter's audio belongs to a specific render. Progress is measured in characters, not chapters.

```sql
-- Accounts and devices
CREATE TABLE users (
  id             uuid PRIMARY KEY,
  username       text UNIQUE NOT NULL,
  password_hash  text NOT NULL,          -- argon2id
  totp_secret    text
);

CREATE TABLE devices (
  id             uuid PRIMARY KEY,
  user_id        uuid REFERENCES users ON DELETE CASCADE,
  name           text,                   -- "Pixel 8", "iPad"
  install_id     varchar(64),            -- client-generated id of the app installation (optional)
  refresh_hash   text NOT NULL,
  refresh_expires_at timestamptz NOT NULL,
  push_token     text,                   -- FCM token, refreshed on every app start
  last_seen_at   timestamptz,
  revoked_at     timestamptz
);
-- One live device per installation: a re-login from the same install reuses its row.
CREATE UNIQUE INDEX uq_devices_user_id_install_id ON devices (user_id, install_id)
  WHERE install_id IS NOT NULL AND revoked_at IS NULL;

-- Books and content
CREATE TABLE books (
  id             uuid PRIMARY KEY,
  status         text NOT NULL,          -- uploading | uploaded | review | ready | failed
  source_key     text NOT NULL,          -- books/{id}/source.epub
  source_sha     text UNIQUE NOT NULL,
  size_bytes     bigint,                 -- declared by the app at init, verified after upload
  format         text NOT NULL,          -- epub | pdf | txt
  title          text NOT NULL,
  authors        text[],
  language       text DEFAULT 'vi',
  cover_key      text,
  description    text,
  publisher      text,
  published_year int,
  isbn           text,
  series         text,
  series_index   real,
  tags           text[],
  spoken_title   text,                   -- how to pronounce title and authors in the intro
  metadata_extracted    jsonb,           -- original values extracted from the file
  metadata_confirmed_at timestamptz,
  created_at     timestamptz DEFAULT now()
);

CREATE TABLE chapters (
  id             uuid PRIMARY KEY,
  book_id        uuid REFERENCES books ON DELETE CASCADE,
  idx            int NOT NULL,           -- order in the book
  title          text NOT NULL,
  group_title    text,                   -- parent TOC entry, e.g. "Part I"
  source_href    text,                   -- chapter location in the source file (EPUB nav/spine)
  char_count     int,
  UNIQUE (book_id, idx)
);

CREATE TABLE segments (
  id             bigserial PRIMARY KEY,
  chapter_id     uuid REFERENCES chapters ON DELETE CASCADE,
  idx            int NOT NULL,
  para_idx       int NOT NULL,           -- paragraph containing the sentence, used by read-along
  kind           text NOT NULL,          -- intro | heading | body
  text_display   text NOT NULL,
  text_tts       text NOT NULL,
  text_hash      text NOT NULL,          -- hash(text_tts), used for segment_key
  pause_after_ms int NOT NULL,
  UNIQUE (chapter_id, idx)
);

CREATE TABLE lexicon (                   -- abbreviation and pronunciation lexicon
  id             bigserial PRIMARY KEY,
  book_id        uuid REFERENCES books ON DELETE CASCADE,  -- NULL = applies to all books
  term           text NOT NULL,
  spoken         text NOT NULL
);

-- Voices and renders
CREATE TABLE voices (
  id             uuid PRIMARY KEY,
  name           text NOT NULL,
  kind           text NOT NULL,          -- preset | cloned
  engine         text NOT NULL,
  ref_audio_key  text,                   -- voices/{id}/ref.wav, for cloned voices
  ref_transcript text,
  params         jsonb DEFAULT '{}',
  consent_confirmed boolean DEFAULT false
);

CREATE TABLE renders (                   -- one book × one voice
  id             uuid PRIMARY KEY,
  book_id        uuid REFERENCES books ON DELETE CASCADE,
  voice_id       uuid REFERENCES voices,
  engine         text NOT NULL,
  engine_version text NOT NULL,
  is_default     boolean DEFAULT false,
  paused         boolean DEFAULT false,  -- paused from the Processing screen
  created_at     timestamptz DEFAULT now()
);

CREATE TABLE chapter_audio (
  render_id      uuid REFERENCES renders ON DELETE CASCADE,
  chapter_id     uuid REFERENCES chapters ON DELETE CASCADE,
  status         text NOT NULL,          -- pending | synthesizing | assembling | done | stale | failed
  done_chars     int DEFAULT 0,          -- progress in characters
  total_chars    int,
  audio_key      text,
  timings_key    text,
  duration_ms    int,
  chapter_key    text,                   -- content hash, see Part II section 6
  PRIMARY KEY (render_id, chapter_id)
);

CREATE TABLE engine_stats (              -- measured speed, used for ETA
  engine         text,
  voice_key      text,
  chars_per_sec  real NOT NULL,          -- EWMA
  samples        int DEFAULT 0,
  updated_at     timestamptz,
  PRIMARY KEY (engine, voice_key)
);

-- Queue
CREATE TABLE jobs (
  id             bigserial PRIMARY KEY,
  kind           text NOT NULL,          -- parse_book | synth_chapter | assemble_chapter | voice_preview | send_push | delete_objects | resegment_book
  payload        jsonb NOT NULL,
  render_id      uuid REFERENCES renders ON DELETE CASCADE,  -- NULL for jobs not tied to a render
  priority       int DEFAULT 100,        -- lower runs first
  status         text NOT NULL DEFAULT 'queued',  -- queued | running | done | failed | cancelled
  attempts       int DEFAULT 0,
  last_error     text,
  run_after      timestamptz DEFAULT now(),
  locked_at      timestamptz,
  heartbeat_at   timestamptz,
  created_at     timestamptz DEFAULT now()
);

-- Listening
CREATE TABLE playback_progress (
  book_id        uuid PRIMARY KEY REFERENCES books ON DELETE CASCADE,
  render_id      uuid REFERENCES renders,
  chapter_id     uuid REFERENCES chapters,
  position_ms    int NOT NULL,
  speed          real DEFAULT 1.0,
  finished       boolean DEFAULT false,
  updated_at     timestamptz NOT NULL    -- last-write-wins when syncing
);

CREATE TABLE bookmarks (
  id             uuid PRIMARY KEY,
  chapter_id     uuid REFERENCES chapters ON DELETE CASCADE,
  position_ms    int NOT NULL,
  note           text,
  created_at     timestamptz DEFAULT now()
);
```

How `segment_key` and `chapter_key` are computed is described in Part II, section 6. MinIO object names are in section 8 below.

## 6. Backend API

The backend is FastAPI, REST + JSON, prefix `/api/v1`, served at `api.<domain>`. Every endpoint requires an access token (JWT) except `/auth/login` and `/auth/refresh`. Audio files never pass through the API: it only returns MinIO presigned URLs.

| Area | Method | Path | Description |
| --- | --- | --- | --- |
| Auth | POST | `/auth/login` | Log in; returns an access token and a refresh token for this device. Optional `install_id` (8–64 chars `[A-Za-z0-9_-]`, e.g. a UUID the app keeps in storage): when it matches one of the user's non-revoked devices, that device is reused (name and `last_seen_at` updated, refresh token rotated) instead of adding a row; a revoked device is never revived (Part II §7) |
| Auth | POST | `/auth/refresh` | Exchange a refresh token for a new pair (rotation) |
| Auth | POST | `/auth/logout` | Revoke the current device |
| Auth | GET, DELETE | `/devices`, `/devices/{id}` | List and revoke devices |
| Auth | PUT | `/devices/{id}/push-token` | Update the FCM token |
| Books | POST | `/books/init` | Send sha256, file name and size. If the sha256 already exists, return the existing book with no upload. Otherwise create the book in `uploading` and return `book_id` and a presigned PUT URL (expires in 1 hour) |
| Books | POST | `/books/{id}/uploaded` | Report upload complete. The API checks the object (size, sha256, format), moves the book to `uploaded` and creates `parse_book` |
| Books | GET | `/books` | Library, with listening progress |
| Books | GET | `/books/{id}` | Book details, chapter list, audio status of the default render |
| Books | GET | `/books/{id}/preview` | The first `chars` characters (50–5000, default 600) of every chapter's text, with `truncated`, to check the extraction (PDF/TXT especially) before confirming |
| Books | GET | `/books/{id}/isbn-suggestions` | Metadata suggestions from Open Library for `?isbn=` or the book's own ISBN (M3.6). Suggest-only: nothing is saved; the app fills the form and the user saves with `PATCH`. 422 `isbn_missing` / `invalid_isbn`; 503 `isbn_lookup_disabled` / `isbn_lookup_unavailable`. Answers are cached (24 h); the lookup has a 5 s timeout |
| Books | PATCH | `/books/{id}` | Edit metadata: title, authors, language, series, description, tags, spoken names |
| Books | PUT | `/books/{id}/cover` | Upload a cover |
| Books | POST | `/books/{id}/confirm` | Confirm with `voice_id`: move `review` to `ready`, create the default render |
| Books | DELETE | `/books/{id}` | Delete the book and all its audio |
| Books | GET | `/chapters/{id}/text` | Chapter text by segment, for read-along |
| Renders | POST | `/books/{id}/renders` | Create another render with a different voice |
| Renders | GET | `/renders/{id}` | Per-chapter status |
| Renders | GET | `/renders/{id}/chapters/{cid}/audio` | Presigned URLs for the audio and timings files |
| Renders | POST | `/renders/{id}/chapters/{cid}/prioritize` | Move one chapter to the front of the queue (when opening a chapter without audio) |
| Processing | GET | `/processing` | Unfinished books, each with `stage`, `progress`, `chapters_ready`, `queue_position`, `eta_first_listen`, `eta_done`, `eta_range`, `paused` |
| Processing | GET | `/processing/{book_id}` | Per-chapter details |
| Processing | POST | `/processing/{book_id}/{action}` | `action` is `pause`, `resume`, `cancel`, `retry` or `prioritize` |
| Processing | GET | `/events` | SSE: `book_ready_for_review`, `progress`, `chapter_ready`, `eta`, `book_done`, `book_failed`, `render_failed`, `book_resegmented` (Part II §6) |
| Voices | GET, POST | `/voices` | List voices; create a voice (upload a sample with consent confirmation) |
| Voices | POST | `/voices/{id}/preview` | Render a sample sentence |
| Listening | GET, PUT | `/books/{id}/progress` | Listening position; keeps the version with the newer `updated_at` |
| Listening | GET, POST, DELETE | `/bookmarks` | Manage bookmarks |
| Other | GET, PUT | `/lexicon` | Abbreviation and pronunciation lexicon, global or per book (`book_id`). `PUT` replaces one scope's entries and answers **202** with `books_queued`: each affected book gets a `resegment_book` job, which emits `book_resegmented` when done |

Schemas are written in Pydantic so FastAPI generates OpenAPI (every route has a stable `operation_id`, `<tag>_<action>`). The app's typed Dart client is generated by `app/tool/gen_client.py`, a small standard-library Python generator (no `openapi-generator`/Java) that supports exactly the OpenAPI subset FastAPI emits and fails loudly on anything else. `make app-client` re-exports the schema into `app/openapi/kioku.openapi.json` and regenerates `app/lib/core/api/generated/`; CI runs `gen_client.py --check` so the committed client always matches the backend.

**Dev-only CORS**: native apps need no CORS. For the Flutter web build in development (`make app-run-web`, `http://localhost:5173`), the API adds Starlette's `CORSMiddleware` only when `ENVIRONMENT=dev` and `CORS_ALLOW_ORIGINS` lists origins (comma-separated or JSON list; `make dev` sets the two localhost origins). Methods GET/POST/PUT/PATCH/DELETE, request headers `Authorization`, `Content-Type`, `Accept`, `X-Request-ID`; `Retry-After` and `X-Request-ID` are exposed; no credentials (the token is a Bearer header, not a cookie). The SSE stream works through it. In `test` and `prod` the setting is ignored and a `cors_ignored_outside_dev` warning is logged.

## 7. Job queue and workers

The job queue lives in Postgres (table `jobs` + `SELECT … FOR UPDATE SKIP LOCKED`); no Redis needed. There are seven job kinds, split across two kinds of worker.

| Job | Worker | Work | Created when |
| --- | --- | --- | --- |
| `parse_book` | worker-cpu | Read chapters from the book's TOC, normalize, create segments | Upload completes |
| `synth_chapter` | worker-cpu dispatcher → worker-tts endpoint | Generate WAV for segments not yet cached | Book confirmed, new render created, or text changed |
| `assemble_chapter` | worker-cpu | Concatenate, loudnorm, encode m4a, write timings, upload | That chapter's `synth_chapter` finishes |
| `voice_preview` | worker-cpu dispatcher → worker-tts endpoint | Render a sample sentence for a new voice | Voice created |
| `send_push` | worker-cpu | Send a push via FCM | Each chapter finishes assembling |
| `delete_objects` | worker-cpu | Delete a book's MinIO prefixes/keys in the background | Book deleted, cover replaced |
| `resegment_book` | worker-cpu | Recompute a book's segments with the current lexicon; chapters whose `chapter_key` changed become `stale`; emits `book_resegmented` | `PUT /lexicon` (each affected book) |

worker-cpu can run several processes in parallel. `synth_chapter` and `voice_preview` never run on a GPU on the VM: the dispatcher inside worker-cpu claims the job and sends segment batches to the serverless GPU endpoint (worker-tts). The platform provisions a GPU when a request arrives, keeps it warm for a while, then scales to zero. The endpoint's maximum worker count is capped (e.g. 1–2) to bound cost.

**Job lifecycle**

1. `queued` → a worker claims the job with the lowest `priority` (skipping jobs of `paused` renders), moves it to `running`, sets `locked_at`, and sends a heartbeat every 30 seconds.
2. Success: in one transaction, write the result, mark `done`, create the next job if any, and call `pg_notify` so the app receives it over SSE.
3. Failure: increment `attempts`, set `run_after` with exponential backoff. After 3 attempts move to `failed` with `last_error`. If only one segment fails, log it and insert silence in its place rather than failing the whole chapter.
4. Heartbeat lost for more than 2 minutes: a reaper returns the job to `queued`. Segments already cached mean the next run picks up where it stopped.
5. Pause or cancel: the running job stops after its current batch, and no other jobs of that render are claimed.

Priority order and how the dispatcher yields to more important work: see Part II, section 4.

## 8. Audio storage and streaming

Each chapter is stored as a mono AAC 64 kbps file (`.m4a`), about 29 MB per hour of listening. AAC was chosen because the players on both iOS and Android play it without extra codecs. File names contain a content hash, so every file is immutable.

**MinIO bucket `audiobook` layout**

```text
books/{book_id}/source.epub
books/{book_id}/cover.jpg
voices/{voice_id}/ref.wav
audio/{book_id}/{render_id}/{chapter_id}-{chapter_key[:8]}.m4a
audio/{book_id}/{render_id}/{chapter_id}-{chapter_key[:8]}.timings.json
cache/segments/{segment_key}.wav        # lifecycle: delete after 30 days
```

**Timings file** (used to highlight the sentence being read and to seek by sentence):

```json
{ "chapter_id": "…", "chapter_key": "…", "duration_ms": 1834200,
  "segments": [
    { "idx": 0, "para": 0, "kind": "heading", "start_ms": 0, "end_ms": 2310,
      "text": "Chương 7. Người lữ khách" },
    { "idx": 1, "para": 1, "kind": "body", "start_ms": 2560, "end_ms": 7120,
      "text": "Buổi sáng hôm ấy trời trong và lạnh.",
      "words": [ { "w": "Buổi", "s": 2560, "e": 2840 } ] } ] }
```

`words` is optional: present only after `align_chapter` has run (section 9.3).

**Streaming**: the app gets a presigned URL pointing at `media.<domain>` (expires in 1 hour, GET only) and plays directly from MinIO. With HTTP Range, seeking does not re-download the file. If the URL expires mid-playback, the player requests a new one and resumes at the same position. Each file is a single chapter, so HLS is unnecessary.

**Offline listening**: the app downloads the m4a and timings files together with the `chapter_key`. If the server re-renders the chapter (producing a different `chapter_key`), the app marks the downloaded copy as outdated and asks whether to download again.

## 9. Client app

The app is written in Flutter and runs on both Android and iOS from one codebase. Main libraries:

- `just_audio`: playback, speed via `setSpeed` (pitch preserved), `ConcatenatingAudioSource` to move to the next chapter automatically.
- `audio_service`: background playback, lock screen and Bluetooth headset controls.
- `drift` (SQLite): local library, listening progress and downloaded files.
- `background_downloader`: book uploads (background, auto-retry on network loss) and chapter downloads for offline listening.
- `firebase_messaging`: push notifications.
- `flutter_secure_storage`: token storage (Keychain on iOS, Keystore on Android).
- An SSE client over an HTTP stream that sends the `Authorization` header.
- `riverpod`: state management.

**Screens**

| Screen | Content |
| --- | --- |
| Login | Username, password, TOTP if enabled |
| Library | Cover grid; tabs Listening / Not started / Finished; search; filter by author, series, genre; badge with the number of books in processing |
| Add book | Pick file → background upload → review and edit metadata, view chapter list → choose voice → confirm |
| Processing | Books being processed: stage, percentage, ETA and actions (section 9.1) |
| Book details | Metadata; chapter list with duration and status; offline download; choose voice version |
| Player | Play/pause, skip ±15/30 s, change chapter, speed 0.5–3.0x, sleep timer (minutes or end of chapter), add bookmark |
| Read-along | Text scrolls with the narration like Spotify lyrics; current sentence highlighted; can be toggled (section 9.3) |
| Voices | Voice list; create a voice by recording or uploading; preview |
| Bookmarks | Bookmarks per book, with notes |
| Settings | Logged-in devices; notifications (option to hide book titles); default speed; skip step; pronunciation lexicon |

### 9.1 Processing screen

This screen opens right after upload and is always reachable from a badge in the navigation bar while any book is unfinished. Each book has one card, ordered by actual processing order in the queue.

Card wireframe:

```text
┌────────────────────────────────────────────────┐
│ [cover]  Book title · Author                    │
│          Stage 5/7 · Rendering audio            │
│          ████████████░░░░░░░░  58%              │
│          6/25 chapters ready to listen  ▶       │
│          Can start: now · Done: ~21:40 (≈2h10m) │
│          [Prioritize] [Pause] [Cancel]          │
└────────────────────────────────────────────────┘
Stages: 1 Upload · 2 Metadata · 3 Confirm · 4 Read chapters · 5 Render · 6 Assemble · 7 Done
```

**Each book card shows**

- The current stage (1 of 7) with a progress bar, measured as rendered characters over total characters rather than chapters, because chapter lengths vary widely.
- The number of chapters ready to play now. Tapping opens the player at that chapter.
- Two ETAs: when listening can start (chapter 1 done) and when the whole book is done. Shows both clock time and remaining time, rounded ("about 2 h 10 min").
- When the book is waiting for the user (stage 3), the card is highlighted and shows no ETA, since the timing depends on the user.
- Actions: Prioritize (move to the front of the queue), Pause / Resume, Cancel, Retry (on error, with a readable reason).
- Tap the card to open per-chapter details: status, percentage and that chapter's own ETA.

In stage 1, the progress bar is the upload percentage measured by the app. The file goes straight to MinIO, so the server only knows the upload is done when the app calls `/uploaded`. If the app is killed during upload, it resumes next time it opens, because `background_downloader` keeps its upload queue.

**API and updates**

- `GET /processing`: unfinished books, each with `stage`, `progress` (0–1), `chapters_ready`, `queue_position`, `eta_first_listen`, `eta_done`, `eta_range` and `paused`.
- `GET /processing/{book_id}`: per-chapter details.
- `POST /processing/{book_id}/pause`, `/resume`, `/cancel`, `/retry`; `POST /processing/{book_id}/prioritize`.
- Per-chapter updates: while the screen is open, the app holds an SSE connection to `GET /events` (full event list: Part II §6). `chapter_ready` arrives as soon as a chapter finishes assembling, with its duration, so the app can play it right away. `progress` arrives at most every 2 seconds per book. `eta` arrives when the queue order changes. `book_failed` and `render_failed` carry a stable `code` so the card can show what went wrong. Every time the screen opens or reconnects, the app first calls `GET /processing` for the full state, then applies events. The connection closes when leaving the screen or when the app goes to the background.
- In the background: for each finished chapter the server sends a data push (no visible notification) so the app can update its list of playable chapters. By default visible notifications appear only at two milestones: chapter 1 is ready, and the whole book is done. Settings can switch to per-chapter notifications.

  Pushes go through FCM, which relays to APNs for iOS. The app registers its push token with `PUT /devices/{id}/push-token`. Tapping a notification opens that chapter directly. iOS may delay silent pushes, so the app still re-syncs every time it opens. Push contents pass through Google's and Apple's servers, so there is an option to hide book titles.

ETA calculation: Part II, section 5. SSE and push mechanics: Part II, section 6.

### 9.2 Listening progress sync

The listening position is written to local SQLite every 10 seconds and on every pause, then pushed to the server when online (`PUT /books/{id}/progress`). When two devices conflict, the version with the newer `updated_at` wins. When reopening a book, the app rewinds 3–5 seconds from the saved position to make it easier to pick up again.

### 9.3 Read-along: text that follows the narration

This mode works like Spotify's lyrics view. The chapter text scrolls with the audio, the sentence being read is highlighted, and other sentences are dimmed. The user toggles it with a "Read-along" button in the player, and the choice is remembered. When off, the player shows only the cover and does not download any text.

Wireframe:

```text
┌──────────────────────────────┐
│   (dimmed) previous sentence │
│   (dimmed) previous sentence │
│ ▶ CURRENT SENTENCE, HIGHLIGHT│  ← kept at ~1/3 of the screen
│   upcoming sentence          │
│   upcoming sentence          │
│        [Back to current]     │
│ ──────────●───────── 12:31   │
│   ⏮  ⏪  ⏯  ⏩  ⏭   1.5x  Aa │
└──────────────────────────────┘
```

**Behavior**

- Sentence-level (segment) highlighting is the default. Sentences already read are dimmed; upcoming ones use a secondary color.
- Smooth auto-scroll keeps the current sentence at about 1/3 of the screen from the top.
- When the user scrolls manually, auto-scroll pauses and a "Back to current" button appears. After 5 seconds without interaction it returns automatically.
- Tap a sentence to seek to its start. Long-press to bookmark the sentence, copy it, or fix the pronunciation of a word (added to the pronunciation lexicon; the sentence is then re-rendered).
- Customizable: font size, light or dark background, highlight by sentence or by word (when word data exists).
- Speed changes do not matter: the player reports position in the original audio's time, so timestamps match at any speed.

**Data**: each chapter's `timings.json` already contains the display text and per-sentence timestamps (see section 8). Enabling read-along therefore downloads only one extra file of a few dozen KB. It shares the audio's `chapter_key` and is downloaded together with it for offline use. The `segments.para_idx` column preserves the book's paragraph layout when displayed.

**In-app sync**

- The app listens to `just_audio`'s `positionStream` (about every 200 ms), finds the current sentence by binary search on `start_ms`, and redraws only when the sentence changes.
- Target text–audio offset is under 200 ms. Audio and timings are generated together from the same segment, so they match by construction. The highlight switches at the next sentence's `start_ms`, not at the previous sentence's `end_ms`, so the silence between sentences never drops the highlight.

**Word-level highlighting (phase 3)**: TTS models do not return per-word timestamps. Two options:

1. Estimate by splitting each sentence's duration by the character count of each word. Free, but slightly off.
2. Run an `align_chapter` job (forced alignment, e.g. a speech–text alignment model that supports Vietnamese) on the serverless GPU, then write a `words` array into `timings.json`.

Option 1 is the default; switch to option 2 once the data exists.

## 10. Deployment and repo layout

Everything runs with Docker Compose on one cloud VM (Ubuntu LTS, static IP from the provider). Postgres and MinIO data live on an attached block volume (encrypted), separate from the OS disk, so it can be snapshotted and the VM replaced without losing data. The app reaches the server over the Internet via HTTPS, with no VPN.

The provider firewall (security group) opens only two ports: 443, and 80 for obtaining TLS certificates. The serverless GPU endpoint does not connect to the VM; it only calls HTTPS to `media.<domain>` with presigned URLs to read reference audio and write WAVs. Every other service lives only on the internal Docker network. Secrets (JWT signing key, FCM service account, serverless GPU API key, MinIO keys, Postgres password) live in Docker secrets or an uncommitted `.env` file. MinIO speaks the S3 API, so it can later be swapped for the provider's object storage without code changes.

| Service | Role | Notes |
| --- | --- | --- |
| `caddy` | Reverse proxy, automatic TLS (Let's Encrypt) | The only service exposing ports; `api.<domain>` → API, `media.<domain>` → MinIO S3 |
| `api` | FastAPI + SSE | Uvicorn, 2 workers; internal Docker network only |
| `worker-cpu` | Book parsing, TTS dispatcher, audio assembly and encoding | Needs ffmpeg in the image |
| `worker-tts` | TTS rendering | Not on the VM: an endpoint on a serverless GPU platform (RunPod Serverless or Modal), image with the model baked in, reads and writes MinIO via presigned URLs only |
| `postgres` | Postgres 17, database `audiobook` | No published ports |
| `minio` | Books, voice samples, audio | Console not exposed; lifecycle rule on `cache/` |
| `prometheus`, `grafana` | Monitoring | Not publicly exposed |

**Monitoring**: `api` and the workers expose `/metrics` for Prometheus: queued job count, average RTF per engine, failed segment count and bucket size. Create a dedicated Grafana dashboard for the app.

**Repo layout** (monorepo)

```text
audiobook/
  backend/
    app/
      api/            # FastAPI routers, SSE /events
      auth/           # login, JWT, devices
      core/           # config, db, storage (MinIO), presign
      models/         # SQLAlchemy + Pydantic schemas
      ingest/         # epub.py, pdf.py, txt.py, metadata.py, chapterize.py
      textnorm/       # numbers.py, abbreviations.py, lexicon.py, sentences.py
      tts/            # base.py (TTSEngine), vieneu.py, vtts.py, registry.py
      dispatch/       # send batches to the serverless GPU endpoint, record progress
      audio/          # concat.py, loudnorm.py, encode.py, timings.py
      jobs/           # queue.py, worker.py, reaper.py, handlers/
      eta/            # estimate.py, engine_stats.py
      push/           # fcm.py
    migrations/       # Alembic
    tests/
      fixtures/       # a few small sample EPUB/PDF files
    pyproject.toml    # uv
  tts-endpoint/       # serverless platform handler + Dockerfile with the model baked in
  app/                # Flutter
  bench/              # TTS benchmark scripts: RTF, A/B listening
  deploy/
    docker-compose.yml
    Caddyfile
    grafana/
  docs/
```

## 11. MVP roadmap

Benchmark TTS first, then write the backend. Each phase ends with a gate that must be met before moving on.

| Phase | Scope | Gate to next phase |
| --- | --- | --- |
| 0 · TTS benchmark | ~~Run 2–3 models on the same chapter; measure RTF and GPU cost~~ **Superseded**: ElevenLabs `eleven_v4` ("Nhật Phong") is the default engine (section 4); the GPU benchmark is deferred until a self-hosted engine comes back | Default engine chosen ✓ |
| 1 · Backend MVP | EPUB → chapters; text normalization; render 1 voice → m4a; API, job queue, SSE; login, HTTPS | One whole EPUB listened to end-to-end |
| 2 · Flutter app | Player, read-along; Processing screen, push; library, bookmarks; background playback, offline | Usable every day |
| 3 · Extensions | Voice cloning (ElevenLabs Instant Voice Cloning); PDF and TXT support (done, M3.3); ISBN metadata suggestions (done, M3.6); word-level highlighting (ElevenLabs character timestamps); pronunciation lexicon | — |

Phase 0 was meant to drive everything after it; choosing ElevenLabs settled the engine question without a GPU benchmark (`docs/implementation-plan.md` has the current status). Voice cloning is in phase 3 because the `TTSEngine` interface supports it from day one.

## 12. Risks and open questions

The biggest risk is render speed and cost: if rendering is slow or expensive, a 10-hour book takes long or costs too much to render. That is why benchmarking comes before any other code.

**Risks**

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Serverless GPU cost exceeds expectations, or the platform runs out of GPUs | Wasted money, or nothing gets rendered | Cap max workers and per-request timeout; set budget alerts on the platform; fall back to a lightweight model on the VM's CPU |
| Cloned voice drifts over hundreds of sentences (timbre changes, off-voice) | Tiring, unnatural listening | Same reference audio and seed for the whole book; fixed temperature; allow re-rendering single sentences |
| Wrong text normalization (numbers, abbreviations, foreign names) | Mispronunciation, hard to follow | Editable lexicon; re-render only affected segments |
| Model glitches (repeated words, dropped words, screeching) | Unpleasant listening | Short segments; compare audio duration with character count to detect anomalies and re-render automatically |
| PDFs with complex layouts (two columns, tables, footnotes) | Scrambled text | PDF (text layer only, no OCR) and TXT are supported since M3.3 with header/footer clean-up; the user checks every chapter's opening text (`GET /books/{id}/preview`) before confirming |
| Server exposed to the Internet | Password brute force, exploited vulnerabilities | Only port 443 open; JWT and login rate limiting; fail2ban; automatic security patches (Part II, section 7) |
| Model licenses | Cannot be used if commercialized later | Record each model's license; fine for personal use today |
| Cloud costs creep up (24/7 VM, disks, egress) | Higher monthly bill than expected | Small VM (the server does not render, so little CPU needed); offline listening to cut egress; provider budget alerts |

**Decisions made**

| Question | Decision | Design impact |
| --- | --- | --- |
| Rendering hardware | External GPU, serverless | worker-tts is a serverless GPU endpoint (RunPod Serverless or Modal): the platform starts and stops GPUs, billed per second; the dispatcher on the VM pushes work to the endpoint (Part II, section 4) |
| Server infrastructure | Cloud VM with a static IP | Security group opens only 443 and 80; data on a snapshotted block volume; no DDNS or Cloudflare Tunnel needed |
| Voice | Northern Vietnamese voice by default; custom voices learned from the user's voice | Pick a model with a good Northern preset; quick clone and fine-tune (section 4) |
| Platforms | Android and iOS | Single Flutter codebase; Apple Developer account needed for long-term installs and APNs push |
| Book format | EPUB, PDF with a text layer, TXT | EPUB first (M1.4); PDF and TXT added in M3.3; no OCR of scanned PDFs |
| Chaptering | Use the book's own chapters as-is | No heuristics, LLM, merging or splitting; no chapter-editing API |
| Result delivery | Per chapter, not waiting for the whole book | SSE `chapter_ready` event and push per chapter |

**Still open**

- [ ] Which serverless GPU platform (RunPod Serverless, Modal or Cloud Run GPU) and which GPU type? Needs an RTF and cost-per-audio-hour benchmark, including cold-start time.
- [ ] Which domain for `api.` and `media.`?
- [ ] Is a quick clone from a few seconds of audio close enough, or is fine-tuning on longer recordings needed?
- [ ] Which cloud provider and region (close to Vietnam for fast streaming), and what VM and disk size?

## 13. Sources

- [VieNeu-TTS on GitHub](https://github.com/pnnbao97/VieNeu-TTS) and its [wiki](https://github.com/pnnbao97/VieNeu-TTS/wiki)
- [V-TTS (valtec-tts)](https://github.com/tronghieuit/valtec-tts)
- [VietTTS on PyPI](https://pypi.org/project/viet-tts/)
- [viXTTS demo](https://github.com/thinhlpg/vixtts-demo)

---

# Part II — System Design

The system serves a single user, but each book is tens of hours of audio. The only bottleneck is TTS render speed, so every decision serves two goals: make audio listenable as early as possible, and never re-render anything that does not need it.

## 1. Requirements

**Functional**

1. Log in with a single account; view and revoke logged-in devices.
2. Upload EPUB books (PDF and TXT later). Review and edit extracted metadata (title, authors, cover, language, series…), review the chapter list taken from the book's TOC, then confirm.
3. Render each chapter's audio with the default Northern voice or a custom voice learned from the user's voice. A book can have several voice versions.
4. As soon as a chapter is done, the app is notified and it can be played, without waiting for the whole book.
5. Track processing progress and ETA in real time; prioritize, pause, cancel, retry; receive a push when a new chapter or the whole book is done.
6. Listen per chapter; change speed 0.5–3.0x, seek, sleep timer, bookmarks, resume; toggle read-along (text follows the narration, current sentence highlighted).
7. Download for offline listening; sync listening position across Android and iOS devices.

**Non-functional**

| Property | Target | Why |
| --- | --- | --- |
| Time to first listen | First chapter ready within minutes of starting a render | Matters more than total render time for the book |
| Play latency | Playback starts in under 1 second | Audio is a static file with HTTP Range |
| Speed change | Instant, no server call | Handled by the player |
| Durability | A crash mid-render loses nothing already rendered | Per-segment checkpoints |
| Cost | Pay for GPU per second only while rendering | The serverless platform scales to zero when idle |
| Privacy | Books and voices stored on my own cloud VM (encrypted disk); the GPU platform only receives text and reference audio during rendering, nothing long-term | Only port 443 open, login required |
| Maintainability | Operable by one person, few components | No Redis, Kafka or Kubernetes |
| Read-along text–audio sync | Offset under 200 ms | Timings are generated with the audio from the same segment; the app redraws only when the sentence changes |

**Constraints**

- 1 user, at most a few devices. No authorization model needed.
- Runs on one cloud VM with a static IP; only audio generation runs on a serverless GPU and exchanges files only via presigned URLs. The app reaches the server over the Internet via HTTPS without a VPN, so the server must protect itself (see Security).
- Whether there is a GPU determines RTF, and RTF determines almost every number in the estimates.

## 2. Capacity estimates

Take an average novel as the baseline: about 9 hours of audio, 260 MB per voice version. As long as RTF × listening speed < 1, after the first chapter the listener never waits for rendering again.

**Assumptions** (to be verified by benchmark): an 80,000-word book, 25 chapters; TTS reads about 150 words/minute; average segment of 200 characters; raw audio 24 kHz, 16-bit, mono.

| Quantity | Calculation | Per book | Per chapter |
| --- | --- | --- | --- |
| Audio duration | 80,000 words ÷ 150 words/min | ~9 h | ~21 min |
| Segments | ~450,000 chars ÷ 200 | ~2,250 | ~90 |
| m4a file (AAC 64 kbps) | 28.8 MB/h | ~260 MB | ~10 MB |
| Temporary WAV cache | 48 KB/s = 173 MB/h | ~1.6 GB | ~60 MB |
| Library of 100 books, 1 voice | 100 × 260 MB | ~26 GB | |

**Render time by RTF** (RTF = render time ÷ audio duration)

| Hardware scenario | Assumed RTF | First chapter (21 min) | Whole book (9 h) | Wait when listening at 1.5x? |
| --- | --- | --- | --- | --- |
| Mid-range GPU | 0.05 | ~1 min | ~27 min | No |
| CPU, light model | 0.3 | ~6 min | ~2.7 h | No (0.3 × 1.5 = 0.45) |
| CPU, heavy model | 1.0 | ~21 min | ~9 h | Yes (1.0 × 1.5 = 1.5) |

Design consequences:

- Storage is small and not a concern. On the cloud, egress counts too: about 29 MB per streamed listening hour; downloaded audio costs nothing more. The WAV cache is 6× the size of the m4a files, so it needs a lifecycle rule.
- System throughput is RTF. The only thing worth optimizing is the render loop.
- With RTF ≥ 1, prioritizing the chapter being listened to and warning about wait times become mandatory.

## 3. Main flow

From upload to listening, chapter 1 becomes playable as soon as it is rendered, before the rest of the book. Detailed sequence diagrams: Part III, diagrams 2 (ingest), 3 (render a chapter) and 4 (listen).

1. App → API: `POST /books/init`, then upload directly to MinIO with the presigned PUT URL.
2. App → API: `POST /books/{id}/uploaded`; API creates `parse_book`.
3. worker-cpu parses the book: metadata, chapters from the TOC, segments.
4. API → App (SSE): book ready for review; the user edits metadata.
5. App → API: `POST /books/{id}/confirm` with a voice; API creates the render and `synth_chapter` jobs.
6. Dispatcher (worker-cpu) claims `synth_chapter` for chapter 1 and sends batches to the serverless GPU.
7. The GPU endpoint writes segment WAVs to MinIO.
8. worker-cpu assembles chapter 1 and uploads the m4a and timings.
9. API → App (SSE `chapter_ready`): chapter 1 is playable.
10. App → API: request the audio URL.
11. App → MinIO: stream the m4a with HTTP Range.
12. Steps 6–9 repeat for each remaining chapter.

Step 5 combines two things: confirming metadata (`POST /books/{id}/confirm`) and creating the render. Steps 6–9 repeat per chapter in priority order. Step 9 goes over SSE while the screen is open; in the background it becomes a push when the whole book is done. The app never calls a worker directly, and audio bytes go straight from MinIO.

## 4. Rendering: throughput and scheduling

Audio generation runs on a serverless GPU endpoint (called worker-tts); the VM has no GPU. A dispatcher inside worker-cpu pushes work to the endpoint in small batches and checks priorities between batches. That way the chapter someone needs next can still jump the queue, waiting only for the batch in flight.

**Roles**

- `synth_chapter` (dispatcher on worker-cpu): split uncached segments into batches, call the endpoint, update progress and measured speed.
- worker-tts endpoint (serverless GPU): receive a batch, generate WAVs, PUT them straight to MinIO via presigned URLs, then return the number of characters processed and GPU seconds used. The endpoint never touches Postgres.
- `assemble_chapter` (worker-cpu): concatenate, loudnorm, encode, upload, as before.

**Dispatcher loop**

```python
while True:
    job = queue.claim(kind="synth_chapter")           # lowest priority value, skip paused renders
    todo = [s for s in job.segments if not cache.exists(s.key)]
    for batch in chunks(todo, BATCH_SIZE):            # e.g. 30–60 segments
        req = {
            "engine": job.engine,
            "voice": voice_spec(job.voice),          # includes a presigned GET for the reference audio
            "items": [{"text": s.text_tts, "put_url": presign_put(s.key)} for s in batch],
        }
        res = endpoint.run(req, timeout=600)          # platform provisions a GPU if at zero
        stats.record(job.engine, job.voice_key, res.chars, res.gpu_seconds)
        progress.update(job, res.chars)
        if queue.has_higher_priority_than(job):
            queue.yield_back(job)                     # segments already cached, nothing lost
            break
    else:
        queue.complete(job, next=("assemble_chapter", job.chapter_id))
```

- The dispatcher sends at most N batches in parallel (default 1–2), and the endpoint's max worker count is set to match, to bound cost.
- The endpoint is idempotent: each file is written under its `segment_key`, so resending the same batch yields the same result.

**Priority policy**

| Level | Job | When |
| --- | --- | --- |
| 0 | `voice_preview` | The user is waiting to preview a voice |
| 1 | Chapter open but without audio | App calls `POST /renders/{id}/chapters/{cid}/prioritize` |
| 2 | All remaining chapters of one book | "Prioritize" pressed on the Processing screen |
| 5 | The 2 chapters right after the listening position (lookahead) | Recomputed on every position sync |
| 10 | Chapter 1 of a new render | When the render is created |
| 100 + chapter index | Remaining chapters | Background, in order |
| 500 + chapter index | `stale` chapters after text edits | Only when nothing else is waiting |

`assemble_chapter` and `send_push` inherit the priority of their chapter.

**ETA shown in the app**: see section 5.

**Cold start and cost**: when the endpoint has scaled to zero, the first request waits for the platform to provision a GPU and load the model. To shorten this, the model is baked into the image (or placed on a network volume). The platform keeps the worker warm for a while after the last request (configurable), so consecutive batches of the same book do not cold-start again. When the endpoint is idle, the ETA adds the measured cold-start time. Cost is bounded by max workers, per-request timeout and budget alerts on the platform.

**Tuning**: `batch_size` and segment length are chosen by benchmark. Longer segments are faster but more prone to repeated or dropped words.

## 5. Completion time estimation

A book's ETA is the time worker-tts needs to finish every job ahead of it plus its own work. This uses measured speed, not constants. Since work is processed in priority order, the calculation simply simulates the queue and accumulates time.

1. **Measure speed**: `rate[engine, voice_key]` is the number of `text_tts` characters rendered per second. It is updated after each batch with an EWMA (α = 0.2) and stored in `engine_stats`. Initial values come from the benchmark; a new voice without data uses the engine's average.
2. **Remaining work**: `work(job)` is the total characters of segments not yet cached. Cached segments cost no time.
3. **Queue simulation**: sort jobs in the exact order the dispatcher will claim them (`priority`, then `created_at`) and accumulate time. If a render time window is configured, skip time outside it. Skip paused books and books awaiting confirmation.
4. **Book ETA**: `eta_first_listen` = time chapter 1 finishes rendering + assemble time. `eta_done` = time the last chapter finishes rendering + assemble time. Assembly runs in parallel on worker-cpu and is measured separately in processing seconds per minute of audio.
5. **Confidence interval**: store the relative error between predicted and actual time for the last 50 chapters and show the p10–p90 range. With fewer than 3 chapters measured, add a "rough estimate" label.

```python
def estimate(now, jobs, rate, window):
    t, eta = now, {}
    for job in sorted(jobs, key=lambda j: (j.priority, j.created_at)):
        if job.book.paused or job.book.status == "review":
            continue
        secs = job.remaining_chars / rate[job.engine, job.voice_key]
        t = window.advance(t, secs + JOB_OVERHEAD_S)   # skip hours outside the render window
        eta[job.chapter_id] = t
    return eta  # the API adds assembly time and groups by book
```

**When to recompute**: after each batch, when a book is added, when priorities change, on pause or resume, and when the worker restarts. The function is stateless and reads from Postgres. With a few hundred jobs each run takes a few milliseconds, so it is recomputed on demand without storing results.

**Stable display**

- Rounding: under 1 hour round to 5 minutes; over 1 hour round to 10 minutes.
- Anti-jitter: only change the displayed number when the new ETA differs by more than 10% or more than 5 minutes. When the queue order changes, update immediately.
- Upload, metadata extraction and chapter reading usually take seconds to minutes, so they show a "working" state, not their own ETA.

## 6. Idempotency, caching and consistency

Everything generated is content-addressed and never overwritten. The queue therefore only needs at-least-once delivery: running a job any number of times gives the same result.

**Content keys**

```text
voice_key   = hash(voice_id, engine, engine_version, voice.params)
segment_key = hash(voice_key, text_tts)                       -> cache/segments/{segment_key}.wav
chapter_key = hash([segment_key, pause_after_ms] in order)     -> audio/{book}/{render}/{chapter}-{chapter_key[:8]}.m4a
```

- Editing one sentence changes only that sentence's `segment_key` and its chapter's `chapter_key`. Other sentences come from the cache.
- Changing voice parameters or upgrading the model changes `voice_key`, so old audio is never reused by mistake.
- m4a names contain a hash, so they are immutable. The app can cache them forever, and a file never changes under someone who is listening to it.

**Write order when a chapter completes**

1. Upload the m4a and timings to MinIO under the new key.
2. In one Postgres transaction: update `chapter_audio` (`audio_key`, `chapter_key`, `status = done`), mark the job done, and call `pg_notify('render_events', …)`.
3. If the process dies between steps 1 and 2, only an orphaned object remains, never a record pointing at the wrong thing. A weekly cleanup job deletes objects no record references.

**Queue**: jobs are claimed with `FOR UPDATE SKIP LOCKED`, the lease is held via `locked_at`, and workers send a heartbeat every 30 seconds. A job without a heartbeat for more than 2 minutes returns to the queue. Running a job twice is harmless, since segments are already cached and writing an object under the same key produces the same content.

**Status updates to the app via SSE**: workers call `pg_notify('render_events', …)` inside the transaction. The API runs a background task that `LISTEN`s on a dedicated Postgres connection and fans events out to open SSE connections. Because events fire only after commit, the app never sees "done" for a chapter that is not actually done. No Redis or message broker needed.

- `chapter_ready` fires as soon as a chapter finishes assembling, with `chapter_id`, duration and `chapter_key`, so the app can add it to the playable list without waiting for the whole book. `progress` is batched per book, at most every 2 seconds. `eta` fires only when the estimate changes enough (section 5). The full contract (`app/core/events.py`, payloads carry ids and small values only):

  | Event | Payload | When |
  | --- | --- | --- |
  | `book_ready_for_review` | `book_id`, `chapters` | `parse_book` done |
  | `progress` | `book_id`, `done_chars`, `total_chars`, … | During synth, at most every 2 s per book |
  | `chapter_ready` | `book_id`, `render_id`, `chapter_id`, `duration_ms`, `chapter_key` | A chapter finished assembling |
  | `eta` | `book_id`, ETA fields | The estimate changed enough |
  | `book_done` | `book_id`, `render_id` | Last chapter of a render done |
  | `book_failed` | `book_id`, `reason` (human-readable), `code` | Upload rejected or parsing failed for good |
  | `render_failed` | `book_id`, `render_id`, `chapter_id`, `code`, `reason` | A chapter's `synth_chapter` failed for good; `code` is a request error code: `quota_exceeded`, `auth_failed`, `engine_unavailable`, `voice_unavailable`, `engine_mismatch`, `invalid_request`, else `synthesis_failed` |
  | `book_resegmented` | `book_id`, `chapters_changed`, `chapters_stale` | A `resegment_book` job finished (after `PUT /lexicon`) |
  | `resync` | `reason` | The API's `LISTEN` connection reconnected: reload `GET /processing` |

  `book_failed.code` values: `upload_invalid` (size, sha256 or magic bytes of the upload did not match; the object is deleted), `unsupported_format` (not EPUB, PDF or text), `format_mismatch` (content does not match the declared extension), `invalid_book` (damaged or DRM-protected EPUB, other generic ingest errors), `book_too_long` (size/limit guards), `no_text` (no readable text), `pdf_no_text_layer` (scanned PDF, no OCR), `pdf_encrypted`, `pdf_invalid` (damaged PDF), `pdf_timeout` (PDF too slow to read), `parse_failed` (transient failure after all retries; `reason` stays generic). The app branches on `code` and shows `reason`; unknown codes must be tolerated.
- Each event has an increasing `id`. NOTIFY does not persist events, though, so on reconnect the app always calls `GET /processing` to reload full state rather than relying on `Last-Event-ID`.
- The server sends a heartbeat comment line every 15 seconds so routers and mobile networks do not drop idle connections. Caddy must disable buffering for `/events` (`flush_interval -1`).
- The app opens SSE only on the Processing screen or the book details page, and closes it when leaving.

**Fallback**: if the SSE connection keeps dropping (e.g. a network blocks long-lived connections), the app falls back to polling `GET /processing` every 5 seconds, then retries SSE later.

**In the background**: the OS cuts long-lived connections, so per-chapter results are sent by push (FCM, relayed to APNs). Each finished chapter creates a `send_push` job. It always sends a data push so the app can update its state. Visible notifications follow settings: by default when chapter 1 is done and when the whole book is done, or per chapter if the user chooses. Push tokens live in `devices`. iOS may delay data pushes, so the app still calls `GET` to re-sync every time it opens.

**Data editing rules**

- The chapter list comes straight from the book's TOC and cannot be edited, so chapter boundaries never change after parsing.
- Editing text, the pronunciation lexicon or the language is allowed: segments are recomputed, and chapters whose `chapter_key` changed become `stale` and are queued at low priority. A lexicon edit (`PUT /lexicon`, 202) only saves the entries and queues a `resegment_book` job per affected book (for a global edit: books whose text mentions a changed term); each job emits `book_resegmented` when done.
- Initializing an upload of a duplicate file (same `source_sha`) returns the existing book instead of creating a new one.
- Listening position: the newest `updated_at` wins (last-write-wins). Bookmarks are only added or deleted by id, so they never conflict.

## 7. Security when exposed to the Internet

The app has a single entry point, Caddy on port 443. The serverless GPU never connects to the server; it only reads and writes MinIO via short-lived presigned URLs. Every API request needs a token, and audio files can only be fetched with short-lived presigned URLs. Dropping the VPN makes life easier for the user (no VPN app on the phone), at the cost of exposing the server to the Internet, so the measures below are mandatory.

**Network entry**

The server is a cloud VM with a static IP. The provider firewall (security group) allows only two inbound ports: 443 (HTTPS) and 80 (TLS certificate issuance, then redirect to 443). SSH is open only to your IP, or use the provider console. No DDNS, Cloudflare Tunnel or VPN needed. The serverless GPU endpoint is called with the platform's API key; the presigned URLs sent with each request can only read the reference audio of the right voice and only write the exact `cache/segments/{segment_key}.wav` keys, expiring after 1 hour.

**Domains and presigned URLs**: `api.<domain>` points to the API, `media.<domain>` to MinIO S3. Presigned URL signatures include the host, so the API must sign with a MinIO client pointed at the public endpoint `https://media.<domain>`, not the internal `minio:9000`. URLs expire after 1 hour, allow only GET and point only at audio objects.

**Authentication**

- A single account, password hashed with Argon2id. TOTP can be enabled.
- Login returns a 15-minute JWT access token and a 30-day refresh token, bound to the device.
- Refresh tokens are stored hashed and rotated on every refresh. If an old token is reused, that device is revoked immediately.
- Device reuse on re-login: the app sends a stable `install_id` with `/auth/login`. It is looked at only after the password (and TOTP) check succeeded, and only among the authenticated user's own non-revoked devices, so it never skips a credential and cannot reach another account's device. A match gets a new refresh token (the previous one becomes stale; presenting it later counts as reuse and revokes the device); a revoked device is never revived, a new row is created instead. Concurrent logins from one installation are serialised by an advisory lock and a partial unique index.
- The app stores tokens in secure storage (Keychain on iOS, Keystore on Android).
- More than 5 failed logins in 15 minutes from the same IP temporarily blocks that IP.
- SSE connections also require a token: the Flutter app can send an `Authorization` header. A PWA would need a short-lived token in the query string, because the browser's `EventSource` cannot set headers.
- No CORS in production: CORS headers exist only for the dev web build (`ENVIRONMENT=dev`, Part I §6); a `CORS_ALLOW_ORIGINS` set in prod is ignored and logged.

The `users` and `devices` schemas are in Part I, section 5.

**Upload**: the app uploads straight to MinIO with a presigned PUT URL, so file bytes never pass through the API. The URL can only write the single key `books/{book_id}/source.{epub,pdf,txt}` and expires after 1 hour. Caddy limits PUT request size to `media.<domain>` at 200 MB. When the app reports `/uploaded`, the server re-checks size, sha256 and format (by magic bytes) before parsing. On mismatch it deletes the object and marks the book `failed`.

**Server hardening checklist**

- [ ] Firewall (ufw) opens only 80 and 443. SSH open only to your IP, key-based login only
- [ ] Postgres, MinIO console and Grafana publish no ports
- [ ] fail2ban reading Caddy and API logs
- [ ] Caddy: rate limiting (plugin needed) and security headers (HSTS)
- [ ] Automatic security updates (unattended-upgrades)
- [ ] Encrypted `pg_dump` and bucket backups, with one copy off the server

## 8. Failure modes and recovery

Since rendered audio is static files, most failures only slow rendering and never affect listening to chapters already done. Downloaded chapters keep playing even if the server is completely down.

| Failure | Detection | Impact | Recovery |
| --- | --- | --- | --- |
| VM or serverless GPU worker stops mid-render | Job loses its heartbeat | The chapter being rendered is left unfinished | Reaper returns the job to the queue; cached segments are kept |
| Model out of memory (OOM) | worker-tts container killed, exit code 137 | Job keeps failing | Lower `batch_size` on each retry; the platform restarts the worker |
| Model produces broken audio (repeats, silence, screeching) | Audio duration far off relative to character count; overly long silences | Unpleasant listening | Re-render with a different seed; cut smaller segments; after 3 tries insert silence and log |
| Book parsing fails or yields garbage text | Empty chapters; high ratio of odd characters | Cannot render | `books.status = failed` and a `book_failed` event with a stable `code` (Part II §6); garbage that parses is caught in review via `GET /books/{id}/preview` |
| Disk full | MinIO or Postgres write errors; Prometheus alert | Every job fails | Lifecycle deletes `cache/` after 30 days; alert above 80% disk usage |
| Server unreachable (VM failure, provider incident) | API calls from the app time out | No streaming, no sync | App plays downloaded copies; progress goes to SQLite and syncs later; rebuild the VM from a block volume snapshot |
| SSE connection drops | No server heartbeat for too long | Processing screen freezes | Reconnect, then `GET /processing`; if it keeps dropping, poll every 5 s |
| Push not delivered | FCM reports the token expired or revoked | No notice that a book is done while in the background | App re-sends its push token on every start; the library badge still shows the number of books in processing |
| Presigned URL expires during playback | MinIO returns 403 | Playback stops | Player requests a new URL and resumes at the same position |
| Postgres data loss | Fails to start or corrupt data | Library and listening progress lost | Nightly `pg_dump` to object storage in another region, plus daily disk snapshots; source files and audio remain on MinIO, so books can be re-parsed |
| Serverless platform cannot provision a GPU, or requests time out | Request sits in the platform's queue > 10 min, or returns an error | No new chapters rendered; ETA cannot be computed | Dispatcher retries with backoff, switches GPU type if needed; app shows "waiting for a render machine" instead of an ETA; optionally run a light model on the server's CPU |
| Upload interrupted or app killed | Book stuck in `uploading` with no `/uploaded` | Book cannot be parsed | `background_downloader` retries and resumes when the app opens; request a new URL if expired; after 24 hours clean up the record and partial object |

**Minimal monitoring**: queued jobs by kind, average RTF per engine, re-render rate of segments, disk usage, and age of the oldest queued job.

## 9. Trade-offs

These choices all lean toward fewer components and easy operation, accepting lower performance where a single user never hits the limits.

| Decision | Rejected alternative | Why chosen | Cost |
| --- | --- | --- | --- |
| Pre-render in batches, store files | Real-time generation on play (streaming TTS) | Listening does not depend on RTF; smooth seeking and speed changes; offline listening | Waiting for the first chapter; storage used |
| Chapter as the unit, one file per chapter | One file per book; or HLS with small segments | Matches how people listen; render and re-render in parts | Chapter changes need playlist support in the player |
| Queue in Postgres | Redis + Celery; Kafka | One fewer service; job and data written in the same transaction | Not suited to thousands of jobs/s, which is not needed here |
| SSE (LISTEN/NOTIFY) while the screen is open, push in the background | Polling; WebSocket | Instant updates without wasted requests; data flows one way so SSE suffices; no broker | Must handle reconnects and reload state via GET; Caddy must be configured for long connections; push depends on FCM/APNs |
| Speed change in the player | Pre-render several speeds | Instant, no extra storage | Above 2.5x time-stretch sounds a bit distorted |
| Content-addressed keys, immutable objects | Overwrite by `chapter_id` | Idempotent; cache forever; no half-written state | Needs a cleanup job |
| Presigned URLs, stream straight from MinIO | Stream audio through the API | API carries no I/O load; Range support for free | Must handle URL expiry |
| Use the chapters from the book's TOC as-is | Re-chapter automatically; merge and split by length | Keeps the author's structure; no heuristic splitting errors; much simpler | Very long chapters become one long audio file; books without a TOC use one chapter per spine file |
| Direct Internet exposure (HTTPS + JWT) | VPN (Tailscale, WireGuard) | App works immediately, no VPN on the phone | Server exposed to the Internet; hardening is mandatory (section 7) |
| One self-managed cloud VM with Docker Compose | Managed services (managed Postgres, object storage, Kubernetes) | Cheapest for one user; identical to the dev environment; easy to move providers | Backups, updates and monitoring are on you; MinIO can move to managed object storage later via the S3 API |
| Upload via presigned PUT straight to MinIO | Multipart upload through the API | Book card appears immediately; upload runs in the background with retries; duplicates skip the upload; API carries no file bytes | Two more endpoints, an `uploading` state and a cleanup job; file must be re-verified after upload |
| Serverless GPU, dispatcher pushes work over HTTPS | Hourly GPU rental with self-managed start/stop; 24/7 GPU | No machines to manage; billed per second; no WireGuard, the VM only opens 443 and 80 | Cold starts; text and reference audio pass through a third-party platform; subject to the provider's limits and pricing |

## 10. Scaling paths

Scaling is mostly a matter of raising worker and endpoint limits; the architecture stays the same.

| When needed | Change | Unchanged |
| --- | --- | --- |
| Render several books at once | Raise the endpoint's max workers and the number of batches the dispatcher sends in parallel | Queue, cache, API, app |
| Compare several models at once | One endpoint per engine, dispatcher routes jobs by `engine` | `SKIP LOCKED` already supports many workers |
| Listen immediately without waiting for the whole first chapter | Progressive playback: append each finished group of segments to an `EVENT` HLS playlist | The chapter still ends up as one complete file |
| Listen even when the server is down | Sync rendered audio to cloud object storage and have the app read from it | Immutable keys mean a one-way sync is enough |
| Family members share the app | `users` and `devices` already exist. Add `user_id` to `books`, `voices`, `playback_progress`, `bookmarks`, and share render capacity fairly per user | The segment cache can be shared across everyone |

This design does not aim at commercialization: that would require different model licenses, book rights and verification of voice owners.

---

# Part III — D2 Diagrams

Nine diagrams written in D2, from the overview down to each processing flow. Each `.d2` source is in `diagrams/`, next to its rendered `.svg` and `.png`. Re-render with:

```bash
d2 --layout elk diagrams/<file>.d2 diagrams/<file>.svg
```

## 1. System overview

Where each component runs (app, cloud VM, serverless GPU, push service) and how they talk to each other. The VM has no GPU and opens only 443 and 80; the serverless GPU endpoint receives batches from the dispatcher and writes WAVs via presigned URLs.

![System overview](diagrams/01-overview.svg)

Source: [`diagrams/01-overview.d2`](diagrams/01-overview.d2)

## 2. Ingest flow

From picking an EPUB file to confirming it. The file is uploaded straight to MinIO with a presigned PUT, so the book card appears as soon as the file is picked. Stages 2 and 4 run in the background while the user reviews metadata.

![Ingest flow](diagrams/02-ingest.svg)

Source: [`diagrams/02-ingest.d2`](diagrams/02-ingest.d2)

## 3. Rendering one chapter

A chapter goes through synth (the dispatcher on worker-cpu sends batches to the serverless GPU), assembly on worker-cpu, and is reported to the app as soon as it is done.

![Rendering one chapter](diagrams/03-render-chapter.svg)

Source: [`diagrams/03-render-chapter.d2`](diagrams/03-render-chapter.d2)

## 4. Listening flow

Open, play and seek within a chapter; read-along mode (text follows the narration, current sentence highlighted); download for offline; sync listening position.

![Listening flow](diagrams/04-listen.svg)

Source: [`diagrams/04-listen.d2`](diagrams/04-listen.d2)

## 5. State machines

The system's three state machines: `books.status`, `chapter_audio.status` and `jobs.status`.

![State machines](diagrams/05-state-machines.svg)

Source: [`diagrams/05-state-machines.d2`](diagrams/05-state-machines.d2)

## 6. Serverless GPU

No start/stop task: the platform provisions a GPU when a request arrives, keeps it warm for a while, then scales to zero.

![Serverless GPU](diagrams/06-serverless-gpu.svg)

Source: [`diagrams/06-serverless-gpu.d2`](diagrams/06-serverless-gpu.d2)

## 7. Dispatcher loop

After each batch sent to the serverless GPU, the dispatcher checks for higher-priority work and yields the job if there is any.

![Dispatcher loop](diagrams/07-dispatcher-loop.svg)

Source: [`diagrams/07-dispatcher-loop.d2`](diagrams/07-dispatcher-loop.d2)

## 8. Authentication

Login, rotating refresh tokens, and detection of reused old tokens.

![Authentication](diagrams/08-auth.svg)

Source: [`diagrams/08-auth.d2`](diagrams/08-auth.d2)

## 9. Data model

Relationships between tables. The diagram shows only the main columns; the full schema is in Part I, section 5.

![Data model](diagrams/09-data-model.svg)

Source: [`diagrams/09-data-model.d2`](diagrams/09-data-model.d2)
