# Kế hoạch triển khai — Personal Audiobook App (Kioku)

25/12/2026 · Dựa trên [architecture.md](architecture.md) (13/12/2026) và 9 diagram trong [diagrams/](diagrams/)

Tài liệu này biến kiến trúc thành các việc cụ thể: chia thành milestone, mỗi milestone có danh sách việc, file chính, tiêu chí hoàn thành (DoD) và cách test. Ký hiệu tham chiếu: **A§x** = Part I mục x, **SD§x** = Part II (System Design) mục x, **D-n** = diagram số n.

---

## Trạng thái (27/12/2026)

| | Phần việc |
| --- | --- |
| **Xong** | Phase 1 backend M1.1–M1.12 (trừ 2 CLI vertical slice, thay bằng test end-to-end); ElevenLabs là engine mặc định (giọng "Nhật Phong", `eleven_v4`), **thay thế Phase 0**; các mục G1–G15; backlog backend (chống replay TOTP, refresh token có HMAC, `PUT /lexicon` → 202 + job `resegment_book` + SSE `book_resegmented`, SSE `render_failed`, loudnorm nhanh hơn, textnorm); M3.3 PDF/TXT + `GET /books/{id}/preview`; M3.6 gợi ý ISBN; M2.1 khung app + auth (client Dart sinh bằng `app/tool/gen_client.py`); hỗ trợ app: CORS chỉ ở dev (Flutter web), tái dùng thiết bị khi đăng nhập lại (`install_id`) |
| **Đang làm** | M2.2 · Thêm sách và upload (app) |
| **Còn lại** | M2.3–M2.7 (Processing/SSE/push, player, read-along, thư viện/offline, cài đặt/phát hành); M3.1 clone giọng qua ElevenLabs IVC; M3.2 lexicon trong app; M3.4 highlight theo từ bằng timestamps của ElevenLabs. **Bỏ**: M3.5 fine-tune giọng. Deploy production chờ chốt provider/domain (`deploy/README.md`) |

---

## 0. Tóm tắt

| Phase | Milestone | Ước lượng (ngày công, 1 người) | Gate |
| --- | --- | --- | --- |
| 0 · TTS benchmark | M0 | 5 | ~~Chọn được engine mặc định + nền tảng GPU~~ — **đã thay thế**: chọn ElevenLabs (xem §3) |
| 1 · Backend MVP | M1.1 → M1.12 | ~40 | Nghe hết 1 cuốn EPUB end-to-end (bằng CLI + trình phát bất kỳ) |
| 2 · Flutter app | M2.1 → M2.7 | ~30 | Dùng hằng ngày 1 tuần không cần "chữa cháy" |
| 3 · Mở rộng | M3.1 → M3.6 | ~20–25 | — |

Tổng: khoảng **19–20 tuần** làm việc nếu làm một mình toàn thời gian; cộng ~20% dự phòng.

**Khuyến nghị về thứ tự**: roadmap A§11 yêu cầu benchmark trước. Tôi giữ đúng gate đó cho phần phụ thuộc engine (M1.6 trở đi), nhưng M1.1–M1.5 (repo, schema, queue, ingest, chuẩn hoá văn bản) **không phụ thuộc engine** (chỉ cần `max_chars`, để dạng config). Có thể làm song song với Phase 0 để rút ngắn critical path khoảng 1 tuần.

---

## 1. Nguyên tắc triển khai

1. **Vertical slice sớm**: trước khi có API đầy đủ, phải chạy được `EPUB → segments → WAV (fake engine) → m4a` bằng CLI. Mọi milestone sau chỉ thêm lớp lên một pipeline đã chạy được.
2. **Fake engine là công dân hạng nhất**: `tts/fake.py` sinh sóng sine/im lặng với độ dài tỉ lệ số ký tự. Toàn bộ test và môi trường dev chạy không cần GPU.
3. **State machine là code, không phải quy ước**: ba state machine ở D-5 được cài thành bảng chuyển trạng thái tường minh; mọi `UPDATE status` đi qua một hàm duy nhất có điều kiện `WHERE status = :from`.
4. **Idempotent theo thiết kế**: mọi handler phải chạy lại được bao nhiêu lần cũng ra cùng kết quả (SD§6). Mỗi handler có test "chạy 2 lần".
5. **Mỗi milestone kết thúc bằng DoD có thể kiểm chứng**: test xanh trên CI + một kịch bản demo chạy được.

---

## 2. Các điểm cần bổ sung hoặc chốt so với architecture

Khi đối chiếu tài liệu với diagram, có một số chỗ thiếu hoặc mâu thuẫn nhỏ. Đề xuất cách xử lý (nên cập nhật lại `architecture.md` sau khi chốt):

> **Trạng thái**: G1–G15 đã làm xong trong M1.x (mỗi mục được đánh dấu ✓ ở cột "Cần chốt trước").

| # | Vấn đề | Đề xuất | Cần chốt trước |
| --- | --- | --- | --- |
| G1 | Bảng `jobs` không có `chapter_id`, nhưng dispatcher, `prioritize`, `has_higher_priority_than` và ETA theo chương đều cần | Thêm cột `chapter_id uuid NULL` + index `(status, priority, created_at) WHERE status='queued'` | M1.2 ✓ |
| G2 | `/uploaded` "HEAD: check size, sha256" (D-2): HEAD không trả về sha256 | Ký presigned PUT kèm header `x-amz-checksum-sha256` (MinIO sẽ từ chối nếu nội dung sai); HEAD kiểm tra size; `parse_book` tính lại sha256 khi đọc file như lớp phòng thủ thứ hai | M1.9 ✓ |
| G3 | Phát hiện reuse refresh token (D-8) cần biết token cũ thuộc thiết bị nào | Định dạng refresh token `{device_id}.{random_256bit}`; lưu `refresh_hash` của phần random. Hash không khớp nhưng device tồn tại → revoke device | M1.9 ✓ |
| G4 | Giới hạn 5 lần login/15 phút/IP với 2 worker uvicorn: bộ đếm trong RAM không chia sẻ được | Bảng `login_attempts(ip, at)` trong Postgres; IP lấy từ `X-Forwarded-For` chỉ khi request đến từ Caddy | M1.9 ✓ |
| G5 | Khoảng tin cậy ETA p10–p90 (SD§5) cần lưu sai số 50 chương gần nhất, nhưng schema không có bảng | Bảng `eta_samples(chapter_id, render_id, predicted_s, actual_s, at)` | M1.10 ✓ |
| G6 | Cài đặt thông báo (ẩn tên sách, thông báo theo từng chương) không có chỗ lưu | Bảng `settings(key text PK, value jsonb)` | M1.11 ✓ |
| G7 | Segment lỗi sau 3 lần sẽ được chèn im lặng (A§7), nhưng không có chỗ ghi lại để retry/cảnh báo | Bảng `segment_failures(render_id, segment_key, chapter_id, error, at)`; assemble đọc bảng này; UI hiển thị "chương có đoạn lỗi" | M1.7 ✓ |
| G8 | D-2 có event SSE `book_ready_for_review`, nhưng SD§6 chỉ liệt kê 3 loại event | Chốt hợp đồng event gồm 6 loại: `book_ready_for_review`, `progress`, `chapter_ready`, `eta`, `book_done`, `book_failed` | M1.10 ✓ |
| G9 | "Pause" trên Processing là theo sách, nhưng cờ `paused` nằm ở `renders`. "Cancel" không có trạng thái tương ứng | Pause/Resume = set `paused` cho mọi render của sách. Cancel = huỷ job `queued` của render + thêm `renders.cancelled_at`; sách ở `review` thì cancel = xoá sách | M1.9 ✓ |
| G10 | Key MinIO cho file preview giọng chưa được định nghĩa | `voices/{voice_id}/preview-{voice_key[:8]}.wav` | M1.7 ✓ |
| G11 | Xoá sách: xoá prefix MinIO có thể chậm | Thêm job kind `delete_objects` (worker-cpu), API trả 202 | M1.9 ✓ |
| G12 | Các tác vụ định kỳ (dọn `uploading` > 24h, dọn object mồ côi hằng tuần, reaper) chưa có nơi chạy | Scheduler nhỏ trong worker-cpu, mỗi tác vụ giữ `pg_try_advisory_lock` để chỉ chạy một nơi | M1.3 ✓ |
| G13 | Encoder AAC thêm priming delay (~20–50 ms) và m4a cần `moov` ở đầu file để phát < 1 s | `-movflags +faststart`; đo offset timings so với audio thực, bù nếu > 20 ms | M1.8 ✓ |
| G14 | EPUB có nhiều chương trong 1 file xhtml (phân tách bằng anchor `#id`), hoặc 1 chương trải trên nhiều file | Parser cắt theo cặp (href, fragment) theo thứ tự spine (đã ngầm có ở A§3, cần test riêng) | M1.4 ✓ |
| G15 | Chủ đích của `linear="no"` trong spine (ghi chú, phụ lục) | Mặc định bỏ qua khi sách **không** có TOC; nếu có TOC thì theo TOC | M1.4 ✓ |

---

## 3. Phase 0 — TTS benchmark (M0, ~5 ngày) — ĐÃ THAY THẾ bởi ElevenLabs

> **Cập nhật (12/2026): Phase 0 bị thay thế / hoãn lại.** Engine mặc định là **ElevenLabs**
> (model `eleven_v4`, giọng "Nhật Phong", `voice_id` `6adFm46eyy74snVn6YrT`), gọi API ngay trong
> process dispatcher (`app/tts/elevenlabs.py`, `RoutingClient`), không cần GPU endpoint. Số đo
> spike: ~0,4 credit/ký tự, ~66 ms audio/ký tự (nằm giữa ngưỡng bất thường 20–250 ms/ký tự
> hiện có), ~12 s cho một request ~576 ký tự; gói Starter 40k credit/tháng, 3 request đồng
> thời. Benchmark GPU bên dưới chỉ làm lại nếu cần một engine tự host (Piper/VieNeu) làm dự
> phòng; fake engine và các client RunPod/Modal/local vẫn được giữ.

**Mục tiêu**: chọn engine mặc định, loại GPU, nền tảng serverless. Mọi con số ở SD§2 phụ thuộc kết quả này.

**Việc cần làm**

- [ ] `bench/corpus/`: 1 chương tiếng Việt ~20 phút đọc (văn bản tự do bản quyền), đã chuẩn hoá thủ công; thêm 30 câu "khó" (số, ngày tháng, tên nước ngoài, câu chen tiếng Anh).
- [ ] `bench/run.py`: cài `TTSEngine` (A§4) cho 2–3 ứng viên (VieNeu-TTS v3 Turbo, viXTTS, VietTTS; V-TTS làm phương án CPU dự phòng). Đo cho từng engine × GPU: RTF, VRAM đỉnh, cold start (pull image + load model), thời gian batch theo `batch_size` ∈ {16, 32, 64} và `max_chars` ∈ {150, 200, 300}.
- [ ] Chạy trên RunPod Serverless **và** Modal với cùng GPU (ví dụ L4 / A10 / RTX 4090). Ghi lại giá/giây, thời gian giữ ấm, giới hạn timeout.
- [ ] `bench/listen.html`: trang A/B nghe mù (random thứ tự), chấm điểm 1–5 cho: giọng Bắc tự nhiên, phát âm số, lặp/mất từ, độ ổn định giọng qua 100 câu.
- [ ] Phát hiện lỗi model: đo phân bố `duration_ms / chars` → lấy ngưỡng p1/p99 dùng cho cơ chế phát hiện bất thường ở M1.6.
- [ ] Báo cáo `bench/REPORT.md`: bảng RTF, chi phí/giờ audio, chi phí ước tính cho 1 cuốn 9 giờ, điểm nghe; quyết định.

**DoD**: có `engine`, `engine_version`, GPU type, platform, `max_chars`, `batch_size`, giá trị khởi tạo `engine_stats.chars_per_sec`. Cập nhật mục "Still open" của A§12.

---

## 4. Phase 1 — Backend MVP (~40 ngày)

### M1.1 · Nền tảng repo và môi trường dev (2 ngày)

Repo hiện có `app/`, `backend/`, `deploy/` rỗng. Dùng gốc repo làm `audiobook/` trong A§10; thêm `tts-endpoint/` và `bench/`.

- [x] `backend/pyproject.toml` (uv, Python 3.12): fastapi, uvicorn, sqlalchemy 2 + psycopg 3 (async, hỗ trợ `LISTEN/NOTIFY`), alembic, pydantic-settings, boto3, ebooklib, beautifulsoup4, underthesea, numpy, soundfile, argon2-cffi, pyjwt, pyotp, firebase-admin, prometheus-client, structlog. Dev: pytest, pytest-asyncio, testcontainers, ruff, pyright.
- [x] `app/core/config.py`: Settings từ env/Docker secrets.
- [x] `app/core/db.py`: async engine, session, helper transaction.
- [x] `app/core/storage.py`: **hai** S3 client: `internal` (`http://minio:9000`, dùng để đọc/ghi) và `public` (`https://media.<domain>`, chỉ để ký presigned URL, vì chữ ký chứa host, xem SD§7).
- [x] `deploy/docker-compose.dev.yml`: postgres 17, minio, `minio-init` (tạo bucket `audiobook`, lifecycle xoá `cache/` sau 30 ngày), api, worker.
- [x] CI (GitHub Actions): ruff + pyright + pytest có service Postgres/MinIO.
- [x] `Makefile`/`justfile`: `dev`, `test`, `migrate`, `fmt`.

**DoD**: `docker compose up` → `GET /healthz` 200; CI xanh.

### M1.2 · Schema, migration, state machine (2 ngày) — A§5, D-5, D-9

- [x] Alembic `0001_initial`: toàn bộ schema A§5 + bổ sung G1, G4–G7, G9. CHECK constraint cho mọi cột `status`/`kind`.
- [x] Index: `jobs (priority, created_at) WHERE status='queued'`, `jobs (status, heartbeat_at)`, `chapter_audio (render_id, status)`, `lexicon (book_id)`.
- [x] `app/models/`: SQLAlchemy model + Pydantic schema.
- [x] `app/core/states.py`: ba bảng chuyển trạng thái đúng như D-5; `transition(session, table, id, to)` dùng `UPDATE … WHERE status = ANY(:allowed_from) RETURNING`; không có hàng nào → `IllegalTransition`.

**Test**: mỗi cạnh trong D-5 được phép; mọi cạnh khác bị từ chối (sinh tự động từ bảng).

### M1.3 · Job queue và worker runtime (3 ngày) — A§7, SD§6, D-5 (jobs)

- [x] `app/jobs/queue.py`:
  - `enqueue(kind, payload, priority, render_id, chapter_id, run_after)`
  - `claim(kinds)`: `SELECT … WHERE status='queued' AND run_after<=now() AND kind=ANY(:kinds) AND render chưa paused/cancelled ORDER BY priority, created_at FOR UPDATE SKIP LOCKED LIMIT 1` → `running`, `locked_at`, `heartbeat_at`.
  - `complete(job, next_jobs=[], notify=None)` trong **một** transaction (ghi kết quả + `done` + job tiếp theo + `pg_notify`).
  - `fail(job, err)`: `attempts+1`, backoff `30s × 2^attempts`, sau 3 lần → `failed`.
  - `yield_back(job)`: trả về `queued` **không** tăng `attempts`.
  - `has_higher_priority_than(job)`, `cancel_render(render_id)`, `reprioritize(...)`.
- [x] `app/jobs/worker.py`: vòng lặp claim → handler theo `kind`; heartbeat 30s chạy nền; SIGTERM: hoàn tất batch hiện tại rồi thoát. Một image, hai vai trò: `--role worker` (parse, assemble, push, preview phụ trợ) và `--role dispatcher` (synth, voice_preview).
- [x] `app/jobs/reaper.py` + scheduler định kỳ (G12): reaper mỗi 30s, dọn `uploading` > 24h mỗi giờ, dọn object mồ côi hằng tuần.
- [x] `app/core/events.py`: `notify(event_type, payload)` qua `pg_notify('render_events', …)`; payload chỉ chứa id + số liệu nhỏ (giới hạn 8 KB của NOTIFY).
- [x] Metrics: `jobs_queued{kind}`, `oldest_queued_age_seconds`, `jobs_failed_total{kind}`.

**Test**: 4 worker song song × 200 job → không job nào bị claim 2 lần; reaper trả job mất heartbeat; backoff; render bị pause không được claim; `yield_back` giữ nguyên `attempts`.

### M1.4 · Ingest EPUB: metadata và chương (4 ngày) — A§3, A§3.1, D-2 (stage 2+4)

- [x] `app/ingest/epub.py`:
  - TOC từ `nav` (EPUB 3) hoặc `toc.ncx` (EPUB 2); mỗi mục lá = 1 chương; mục cha → `group_title`.
  - Nội dung chương = từ (href, fragment) của mục đó đến mục kế tiếp, đi theo thứ tự spine (G14).
  - Không có TOC → mỗi file spine `linear` là một chương (G15).
  - HTML → danh sách đoạn (`para_idx`): giữ ranh giới `<p>`, heading; bỏ `<img>`, `<script>`, ghi chú `epub:type="noteref"`/`<sup>` số.
- [x] `app/ingest/metadata.py`: các trường ở bảng A§3.1; mô tả bỏ HTML; năm từ `dc:date`; ISBN từ `dc:identifier`; cover theo `properties="cover-image"` hoặc `<meta name="cover">`, resize ≤ 1200 px (Pillow) → `books/{id}/cover.jpg`.
- [x] `metadata_extracted` lưu nguyên giá trị gốc.
- [x] `tests/fixtures/build_epubs.py`: sinh EPUB test bằng ebooklib (tránh vấn đề bản quyền): EPUB2+ncx, EPUB3+nav, phần/chương lồng nhau, nhiều chương trong 1 file bằng anchor, 1 chương nhiều file, không TOC, tiếng Việt có số/ngày/viết tắt.

**Test**: golden snapshot danh sách chương (`idx`, `title`, `group_title`, `char_count`) cho từng fixture.

### M1.5 · Chuẩn hoá tiếng Việt, tách segment, `parse_book` (4 ngày) — A§3 stage 4, SD§6

- [x] `app/textnorm/`:
  - `numbers.py`: số nguyên, dấu chấm hàng nghìn kiểu Việt (`1.000.000`), thập phân dấu phẩy ("phẩy"), số thứ tự, phần trăm, tiền tệ (đ, VND, $, USD), số La Mã trong heading ("Chương IV" → "Chương bốn").
  - `dates.py`: `dd/mm/yyyy`, "ngày 2/9", giờ `14h30`, `14:30`.
  - `abbreviations.py` + `lexicon.py`: lexicon chung + theo sách, khớp từ dài nhất, theo ranh giới từ.
  - `sentences.py`: tách câu (`underthesea` hoặc regex, chọn theo kết quả trên fixture); gộp câu ngắn đến ≤ `max_chars`; cắt câu dài tại `, ; :` rồi đến khoảng trắng. Không bao giờ vượt ranh giới chương.
  - `pause_after_ms` theo loại (config): heading 800, cuối đoạn 600, giữa đoạn 250.
  - Segment `intro` đầu chương 1: "{spoken_title}, {spoken_authors}".
- [x] `app/tts/keys.py`: `voice_key`, `segment_key`, `chapter_key` đúng SD§6; serialize `params` dạng JSON canonical (sort keys, không khoảng trắng) để hash ổn định.
- [x] `app/jobs/handlers/parse_book.py`: tải source → kiểm sha256 (G2) → metadata → chương → segment → bulk insert (COPY) → `books.status = review` → notify `book_ready_for_review`. Chạy lại an toàn: xoá chương/segment cũ của sách trong cùng transaction.
- [x] `app/ingest/resegment.py`: dùng khi sửa ngôn ngữ, lexicon hoặc tên đọc. Tính lại segment, giữ nguyên `chapters`; với mỗi render tính `chapter_key` mới; chương có key đổi → `chapter_audio = stale` + enqueue `synth_chapter` với priority `500 + idx`.
- [ ] CLI `python -m app.cli ingest <file.epub>` in ra chương + segment (vertical slice bước 1). *Không làm: vertical slice được kiểm bằng test pipeline end-to-end (`tests/integration/test_pipeline_e2e.py`) thay cho CLI.*

**Test**: bảng test ~150 ca chuẩn hoá (input → output mong đợi); hash key ổn định qua các lần chạy; sửa 1 câu chỉ đổi đúng 1 `segment_key` và 1 `chapter_key`.

### M1.6 · TTS engine và endpoint serverless (5 ngày) — A§4, SD§4, D-1, D-6

*Bắt đầu sau gate Phase 0.*

- [x] `app/tts/base.py` (Protocol A§4), `registry.py`, `fake.py`, adapter cho engine đã chọn: `elevenlabs.py` (ElevenLabs thay cho `vieneu.py`).
- [x] `tts-endpoint/handler.py`, hợp đồng request/response:

  ```json
  // request
  { "engine": "vieneu-v3-turbo", "engine_version": "…",
    "voice": { "voice_key": "…", "params": {}, "ref_audio_url": "…|null", "ref_transcript": "…|null" },
    "items": [ { "segment_key": "…", "text": "…", "put_url": "…" } ] }
  // response
  { "results": [ { "segment_key": "…", "ok": true, "duration_ms": 4210, "error": null } ],
    "chars": 5840, "gpu_seconds": 41.2 }
  ```

  - Load model một lần khi container khởi động; cache `VoiceState` theo `voice_key` (LRU).
  - Lỗi từng item không làm hỏng cả batch; PUT WAV (24 kHz, 16-bit, mono) có retry 3 lần.
  - Kiểm tra bất thường: `duration_ms/chars` ngoài ngưỡng p1/p99 của M0 → render lại 1 lần với seed khác, sau đó trả `ok=false`.
  - Seed và temperature cố định theo `voice.params` để giọng ổn định suốt cuốn sách.
- [x] `tts-endpoint/Dockerfile` (hiện chỉ fake engine; image GPU có model bake sẵn hoãn cùng Phase 0): build + push registry; cấu hình endpoint: max workers 1–2, idle timeout, execution timeout 600 s, budget alert.
- [x] `app/dispatch/client.py`: interface `EndpointClient` với `RunPodClient` / `ModalClient` (theo M0) và `LocalHttpClient` (chạy chính handler trong container FastAPI ở máy dev, dùng fake engine).

**Test**: contract test chung cho cả 3 client; handler chạy lại cùng batch → cùng object key (idempotent); 1 item lỗi không làm hỏng batch.

### M1.7 · Dispatcher (4 ngày) — SD§4, D-3 (stage 5), D-7

- [x] `app/dispatch/dispatcher.py`, theo đúng vòng lặp D-7:
  1. Claim `synth_chapter` → nạp segment → tính `segment_key`.
  2. HEAD song song (concurrency 16) để lọc segment đã có trong `cache/segments/`. Dùng MinIO làm nguồn sự thật, vì lifecycle 30 ngày có thể xoá cache.
  3. `chapter_audio: pending|stale → synthesizing`.
  4. Gửi batch (`BATCH_SIZE` từ M0), tối đa N batch song song (semaphore, N = max workers).
  5. Sau mỗi batch: EWMA `engine_stats` (α=0.2), cập nhật `done_chars`, notify `progress` (throttle ≤ 1 lần/2 s/sách), đọc lại `paused`/`cancelled`, rồi `has_higher_priority_than` → `yield_back`.
  6. Xong → `complete` + enqueue `assemble_chapter` cùng priority.
- [x] Segment lỗi 3 lần → ghi `segment_failures` (G7), vẫn tiếp tục chương.
- [x] Lỗi nền tảng / chờ > 10 phút: backoff; ghi trạng thái `waiting_for_gpu` (bảng `settings` hoặc metric + cột) để `/processing` hiển thị "đang chờ máy render" (D-6).
- [x] `voice_preview` handler: 1 câu cố định, priority 0, ghi `voices/{id}/preview-{voice_key[:8]}.wav` (G10).
- [x] Đo cold start: thời gian từ gửi request đến khi bắt đầu xử lý → lưu để ETA cộng thêm khi endpoint đang ở 0.

**Test** (fake endpoint): chương bị yield khi có job ưu tiên hơn rồi chạy tiếp mà không render lại segment đã có; pause giữa chương dừng sau batch hiện tại; endpoint lỗi → backoff; kill dispatcher giữa chừng → reaper → chạy lại từ cache.

### M1.8 · Assemble, loudnorm, timings (3 ngày) — A§3 stage 6, A§8, D-3 (stage 6)

- [x] `app/audio/concat.py`: tải WAV song song; ghép bằng numpy + im lặng `pause_after_ms`; segment trong `segment_failures` → im lặng dài theo ước tính. **Tính `start_ms`/`end_ms` từ số sample**, vì vậy timings khớp audio ngay từ cách xây dựng.
- [x] `loudnorm.py`: ffmpeg `loudnorm` 2 lượt (mục tiêu khoảng −19 LUFS mono, chốt sau khi nghe thử).
- [x] `encode.py`: AAC 64 kbps mono → `.m4a`, `-movflags +faststart` (G13).
- [x] `timings.py`: JSON đúng schema A§8 (chưa có `words`).
- [x] Handler `assemble_chapter`: upload m4a + timings với key chứa `chapter_key[:8]` → **một transaction**: `chapter_audio = done` (`audio_key`, `timings_key`, `duration_ms`, `chapter_key`), job done, enqueue `send_push`, notify `chapter_ready`. Chương cuối → notify `book_done`. Đúng thứ tự ghi SD§6.
- [x] Đo tốc độ assemble (giây xử lý / phút audio) để dùng cho ETA.
- [ ] CLI `python -m app.cli render <book_id> --voice <id>` → hoàn tất vertical slice CLI. *Không làm: thay bằng test pipeline end-to-end và luồng HTTP thật (system test, render thử ElevenLabs).*

**Test**: tổng timings = `duration_ms` (±1 frame AAC); `ffprobe` xác nhận moov atom ở đầu file; offset priming đo được < 20 ms sau khi bù; chạy lại assemble ra cùng key.

### M1.9 · API, auth, books, renders (5 ngày) — A§6, D-2, D-8, SD§7

- [x] `app/auth/`: argon2id, TOTP (pyotp), JWT access 15 phút, refresh 30 ngày theo G3, xoay vòng + phát hiện reuse (D-8), rate limit login (G4). CLI `create-user` (chỉ 1 tài khoản).
- [x] Router theo bảng A§6:
  - Books: `init` (dedupe theo `source_sha`, presigned PUT 1h kèm checksum header theo G2), `uploaded` (HEAD size + checksum, magic bytes → `uploaded` + `parse_book`; sai → xoá object + `failed`), list, get, `PATCH` (gọi `resegment` nếu đổi language/spoken names), cover, `confirm` (`review → ready`, tạo render mặc định + `chapter_audio pending` + `synth_chapter` × N với priority `10` cho chương 1 và `100 + idx` cho các chương còn lại), delete (G11).
  - Chapters text, renders (create, status, audio presigned URL GET 1h, prioritize → priority 1).
  - Voices (list/create preset; cloned để M3.1), lexicon (PUT → 202 + job `resegment_book` cho mỗi sách bị ảnh hưởng → SSE `book_resegmented`), bookmarks.
  - Progress: `PUT` LWW theo `updated_at` (kẹp ≤ `now()` để chống lệch đồng hồ) + tính lại priority 5 cho 2 chương lookahead.
- [x] `operationId` ổn định cho mọi route (phục vụ bộ sinh client Dart `app/tool/gen_client.py` ở M2.1).
- [x] Chính sách priority tập trung ở `app/jobs/priority.py` (bảng SD§4), không viết số cứng rải rác.

**Test**: flow D-2 đầy đủ bằng httpx + fake engine; D-8 gồm cả nhánh reuse; upload sai checksum → `failed`; init trùng sha → trả sách cũ, không có URL upload.

### M1.10 · SSE, Processing, ETA (4 ngày) — A§9.1, SD§5, SD§6

- [x] `app/api/events.py`: mỗi worker uvicorn có 1 kết nối `LISTEN render_events` riêng → pub/sub trong tiến trình (asyncio queue cho mỗi client SSE); heartbeat comment mỗi 15 s; `id` tăng dần; hợp đồng event (G8), sau đó thêm `render_failed` (ElevenLabs hết credit / sai key) và `book_resegmented`; `book_failed` có `code` ổn định (A, Part II §6).
- [x] `app/eta/estimate.py`: mô phỏng hàng đợi như SD§5, bỏ qua sách pause hoặc đang `review`; cộng cold start khi endpoint ở 0; cộng thời gian assemble.
- [x] `app/eta/engine_stats.py`: EWMA; ghi `eta_samples` (G5) khi chương xong → p10–p90; dưới 3 mẫu → nhãn "ước tính thô".
- [x] Làm tròn (5 phút / 10 phút) + chống giật (> 10% hoặc > 5 phút) phía server cho event `eta`; app vẫn giữ cùng quy tắc.
- [x] `app/api/processing.py`: hàm `stage(book)` 1–7 suy ra từ `books.status` + tổng hợp `chapter_audio`; `queue_position`; `GET /processing`, `GET /processing/{id}`, các action (G9).
- [x] Phát event `eta` khi thứ tự hàng đợi đổi (enqueue, prioritize, pause/resume, cancel).

**Test**: event chỉ đến sau commit (rollback → không có event); ETA với hàng đợi giả lập có kết quả đúng; SSE client nhận `chapter_ready` trong < 1 s sau commit.

### M1.11 · Push notification (1 ngày) — A§9.1, SD§6, D-3 (notify)

- [x] `app/push/fcm.py` (firebase-admin) + handler `send_push`: luôn gửi data push; notification hiển thị theo `settings` (mặc định: chương 1 xong và cả sách xong; tuỳ chọn ẩn tên sách, G6).
- [x] Token không hợp lệ → xoá `devices.push_token`.

### M1.12 · Deploy, bảo mật, vận hành (3 ngày) — A§10, SD§7, SD§8

- [x] `deploy/docker-compose.yml`: caddy (build bằng xcaddy kèm plugin rate limit), api (2 worker uvicorn), worker (2 replica), dispatcher (1), postgres, minio, minio-init, prometheus, grafana, backup.
- [x] `deploy/Caddyfile`: `api.<domain>` → api, `flush_interval -1` cho `/api/v1/events`; `media.<domain>` → minio:9000 giữ nguyên Host header, `request_body max_size 200MB`, chỉ GET/HEAD/PUT; HSTS và security header.
- [x] Cấu hình VM (script `deploy/provision/`; deploy thật chờ chốt provider/domain): Ubuntu LTS, security group chỉ mở 80/443 (SSH chỉ IP của bạn, chỉ dùng key), ufw, fail2ban (log Caddy + API), unattended-upgrades, block volume mã hoá mount `/data`.
- [x] Backup: `pg_dump` hằng đêm → mã hoá (age) → bucket ở region khác; mirror bucket; snapshot volume hằng ngày; **diễn tập khôi phục 1 lần**.
- [x] Grafana dashboard + alert: disk > 80%, tuổi job cũ nhất, job failed, RTF trung bình, tỉ lệ render lại segment.
- [x] Checklist hardening SD§7 tick đủ.

**Gate Phase 1**: upload 1 EPUB thật qua CLI/HTTP → confirm → nghe hết cả cuốn bằng presigned URL (VLC/trình duyệt) → đo thời gian đến chương đầu, tổng chi phí GPU, so với SD§2.

---

## 5. Phase 2 — Flutter app (~30 ngày)

### M2.1 · Khung app và auth (4 ngày) — D-8

- [x] Flutter project trong `app/`, flavor dev/prod, riverpod, go_router.
- [x] Script sinh Dart client từ OpenAPI: `app/tool/gen_client.py` (Python thuần, sinh model + API dio; **không** dùng `openapi-generator`/Java); `make app-client`, CI kiểm `--check`.
- [x] drift: bảng `books`, `chapters`, `downloads(chapter_id, render_id, chapter_key, audio_path, timings_path)`, `progress`, `bookmarks`, `outbox` (thao tác chờ đồng bộ).
- [x] flutter_secure_storage; interceptor dio: tự refresh khi 401, **single-flight** (chỉ 1 request refresh tại một thời điểm, nếu không thì xoay vòng token sẽ tự kích hoạt phát hiện reuse và đăng xuất).
- [x] Màn Login (+ TOTP).

### M2.2 · Thêm sách và upload (4 ngày) — D-2

- [ ] Chọn file → sha256 dạng stream trong isolate → `POST /books/init` → `background_downloader` PUT kèm header checksum, hiển thị % → `/uploaded`.
- [ ] Màn review metadata (form các trường A§3.1, so sánh với `metadata_extracted`, khôi phục giá trị gốc), xem trước danh sách chương theo `group_title`, chọn giọng, confirm.
- [ ] Upload tiếp tục được sau khi app bị kill; URL hết hạn thì xin URL mới.

### M2.3 · Màn Processing, SSE, push (5 ngày) — A§9.1, D-3

- [ ] SSE client trên HTTP stream có header `Authorization`; parser event; reconnect có backoff; mỗi lần mở hoặc reconnect gọi `GET /processing` trước; fallback polling 5 s.
- [ ] Card theo wireframe A§9.1: stage x/7, % theo ký tự, số chương nghe được, 2 ETA, highlight khi stage 3, các action, badge trên navigation bar, màn chi tiết theo chương.
- [ ] firebase_messaging (Android + APNs cho iOS), `PUT /devices/{id}/push-token` mỗi lần khởi động; data push → cập nhật drift; chạm thông báo → mở đúng chương (deep link).

### M2.4 · Player (6 ngày) — A§9, D-4

- [ ] just_audio + audio_service: phát nền, lock screen, tai nghe Bluetooth; `ConcatenatingAudioSource` gồm các chương đã `done`; tự thêm chương mới khi nhận `chapter_ready`.
- [ ] Tốc độ 0.5–3.0x, tua ±15/30 s, đổi chương, hẹn giờ tắt (phút / hết chương), bookmark.
- [ ] Presigned URL hết hạn (403) → xin URL mới, phát tiếp tại đúng vị trí.
- [ ] Mở chương chưa có audio → gọi `prioritize` + hiển thị ETA chương đó.
- [ ] Vị trí: ghi drift mỗi 10 s và khi pause → `PUT progress` khi có mạng; mở lại sách lùi 3–5 s.

### M2.5 · Read-along (4 ngày) — A§9.3, D-4 (read)

- [ ] Tải `timings.json` (cache theo `chapter_key`); lắng nghe `positionStream` (~200 ms) → tìm câu bằng binary search trên `start_ms`; chỉ rebuild khi câu đổi.
- [ ] Danh sách cuộn được định vị (`scrollable_positioned_list`), giữ câu hiện tại ở ~1/3 màn hình; người dùng tự cuộn → dừng auto-scroll, hiện "Back to current", tự quay lại sau 5 s.
- [ ] Chạm câu → seek; nhấn giữ → bookmark / copy / (M3.2) sửa phát âm.
- [ ] Cỡ chữ, nền sáng/tối, ghi nhớ trạng thái bật/tắt.
- [ ] **Đo** độ lệch chữ–tiếng trên thiết bị thật ở 1x và 2x: mục tiêu < 200 ms.

### M2.6 · Thư viện, chi tiết sách, offline (4 ngày) — A§8, A§9

- [ ] Lưới bìa, tab Đang nghe / Chưa nghe / Đã xong, tìm kiếm, lọc theo tác giả / series / thể loại.
- [ ] Chi tiết sách: metadata, danh sách chương kèm thời lượng và trạng thái, chọn bản giọng.
- [ ] Tải offline m4a + timings kèm `chapter_key`; phát hiện bản cũ (key khác server) → hỏi tải lại; xoá bản tải.

### M2.7 · Cài đặt, hoàn thiện, phát hành (3 ngày)

- [ ] Settings: thiết bị đã đăng nhập (thu hồi), thông báo, tốc độ mặc định, bước tua.
- [ ] Bản build Android ký release; iOS qua TestFlight (cần Apple Developer account cho APNs).
- [ ] Bảng kiểm thủ công cho các luồng D-2, D-3, D-4, D-8 trên cả 2 nền tảng.

**Gate Phase 2**: dùng hằng ngày 1 tuần, không phải can thiệp server thủ công.

---

## 6. Phase 3 — Mở rộng (~20–25 ngày)

| Milestone | Nội dung | Ghi chú |
| --- | --- | --- |
| M3.1 · Clone giọng nhanh (5 ngày) | Ghi âm / tải mẫu trong app, checkbox đồng ý; xử lý ffmpeg (mono, resample, cắt lặng, khử ồn, 5–10 s); tạo voice qua **ElevenLabs Instant Voice Cloning (IVC)**; `voice_preview`; tạo thêm render với giọng mới (`POST /books/{id}/renders`) | Chưa làm. Interface đã hỗ trợ từ đầu (A§4) |
| M3.2 · Lexicon trong app (3 ngày) | Màn lexicon; nhấn giữ một từ trong read-along → thêm cách đọc → `PUT /lexicon` (202, job `resegment_book`, SSE `book_resegmented`) → chỉ render lại câu bị ảnh hưởng | Chưa làm (phía app). Backend đã sẵn sàng |
| ✓ M3.3 · PDF và TXT (5 ngày) | `pdf.py` (có lớp text, ưu tiên outline làm chương), `txt.py`; preview văn bản trước khi confirm (`GET /books/{id}/preview`) | **Xong** (backend). Rủi ro bố cục phức tạp (A§12) |
| M3.4 · Highlight theo từ (4 ngày) | Lấy mốc thời gian theo ký tự từ ElevenLabs (endpoint `with-timestamps`) → ghi `words` vào timings mới. Dự phòng: ước lượng theo số ký tự (phía app). ~~Job `align_chapter` trên GPU~~ | Chưa làm. Đổi timings ⇒ cần key mới cho file timings |
| ~~M3.5 · Fine-tune giọng (tuỳ chọn, 5+ ngày)~~ | ~~Job huấn luyện riêng trên GPU serverless, kết quả lưu thành voice mới~~ | **Bỏ**: không còn GPU tự host; clone dùng ElevenLabs IVC (M3.1) |
| ✓ M3.6 · Tra ISBN (1 ngày) | Open Library, chỉ gợi ý (`GET /books/{id}/isbn-suggestions`) | **Xong** (backend) |

---

## 7. Chiến lược test

| Tầng | Công cụ | Phạm vi |
| --- | --- | --- |
| Unit | pytest | textnorm (bảng ca), keys, state machine, priority, ETA, timings |
| Tích hợp | pytest + testcontainers (Postgres 17, MinIO) | queue/SKIP LOCKED, handlers, transaction + NOTIFY, presign |
| Pipeline | fake engine + `LocalHttpClient` | EPUB fixture → m4a + timings, chạy lại idempotent, kill giữa chừng |
| API | httpx AsyncClient | Các luồng D-2, D-3, D-8; SSE |
| Engine thật | chạy tay / nightly với GPU | 1 chương mẫu, so RTF và ngưỡng bất thường với M0 |
| App | flutter_test + integration_test | Parser SSE, binary search timings, refresh single-flight, LWW |
| Thủ công | checklist M2.7 | Phát nền, lock screen, push iOS, offline |

---

## 8. Phụ thuộc và critical path

```text
M0 (benchmark) ─────────────────────────┐
M1.1 → M1.2 → M1.3 → M1.4 → M1.5 ───────┼─→ M1.6 → M1.7 → M1.8 → M1.9 → M1.10 → M1.11 → M1.12 ══ Gate 1
                                        │
                                        └─ (M0 chạy song song với M1.1–M1.5)

Gate 1 → M2.1 → M2.2 → M2.3 ┐
                 M2.4 → M2.5 ┼→ M2.6 → M2.7 ══ Gate 2 → Phase 3
```

- Critical path: **M0 → M1.6 → M1.7 → M1.8**. Đây là đoạn dễ trễ nhất (phụ thuộc nền tảng GPU bên ngoài).
- M2.1 có thể bắt đầu sau M1.9 (khi OpenAPI đã ổn định), không cần đợi M1.12.
- M2.4–M2.5 (player, read-along) độc lập với M2.2–M2.3, có thể đổi thứ tự.

---

## 9. Quyết định cần chốt và hạn chót

| Câu hỏi (A§12 "Still open") | Cần trước | Ai / cách chốt |
| --- | --- | --- |
| ~~Nền tảng GPU serverless + loại GPU~~ | M1.6 | **Đã chốt**: không cần GPU, ElevenLabs chạy trong dispatcher |
| ~~Engine mặc định, `max_chars`, `batch_size`~~ | M1.5 (`max_chars`), M1.6 | **Đã chốt**: ElevenLabs `eleven_v4`, giọng "Nhật Phong"; `max_chars` 200 |
| Cloud provider, region, cỡ VM/disk | M1.12 | So giá + ping từ Việt Nam |
| Domain cho `api.` và `media.` | M1.12 (presign cần host public) | Mua domain |
| Clone nhanh đã đủ giống chưa | M3.1 xong | Nghe thử (clone qua ElevenLabs IVC; M3.5 fine-tune đã bỏ) |
| ~~Các mục G1–G15 ở §2~~ | Theo cột "Cần chốt trước" | **Đã làm** trong M1.x; `architecture.md` đã cập nhật |

---

## 10. Rủi ro khi triển khai

| Rủi ro | Dấu hiệu sớm | Giảm thiểu |
| --- | --- | --- |
| Cold start GPU quá lâu (> 1–2 phút) làm hỏng mục tiêu "chương đầu trong vài phút" | Số đo M0 | Bake model vào image hoặc dùng network volume; tăng thời gian giữ ấm khi có sách đang chạy |
| Chuẩn hoá tiếng Việt tốn thời gian hơn dự kiến | Bảng ca test tăng mãi | Timebox 4 ngày, phần còn lại đẩy vào lexicon (sửa được sau) |
| Lệch chữ–tiếng do priming AAC / time-stretch | Đo ở M1.8 và M2.5 | Bù offset trong timings; kiểm trên thiết bị thật ở 2x |
| Phát nền trên iOS và silent push bị trì hoãn | Test trên máy thật ở M2.3–M2.4 | Đồng bộ lại mỗi lần mở app (đã có trong thiết kế) |
| Chi phí GPU vượt dự kiến | Dashboard chi phí của nền tảng | Max workers, timeout, budget alert từ ngày đầu deploy endpoint |
| Phạm vi Phase 2 phình to | > 30 ngày | Read-along và offline có thể lùi sang sau Gate 2 nếu cần |
