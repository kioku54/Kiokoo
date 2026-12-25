"""Seed a realistic library straight in SQL (seconds for 225k segments, vs minutes via ORM).

Shape (Part II §2): ``books`` books of ``chapters`` chapters with ``segments`` segments each
(~145 chars of text, the average the segmenter produces on Vietnamese prose). Every book has:

* an old, non-default render that is fully ``done`` (with its done synth/assemble/push jobs:
  the ``jobs`` table keeps history forever);
* a default render whose chapters are all ``pending`` with one queued ``synth_chapter`` job
  each (worst case for the Processing view: the whole library waiting), priorities as the
  policy assigns them (10 for chapter 0, 100 + idx after);
* a listening position on chapter 0.

Optionally one extra book with ``big_chapters`` chapters (a long TOC) for ``GET /books/{id}``.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


@dataclass(frozen=True)
class Library:
    books: int
    chapters: int
    segments_per_chapter: int
    big_book_id: uuid.UUID | None
    voice_id: uuid.UUID


SENTENCE = "Mưa phùn tháng Giêng phủ kín con phố nhỏ ở Hà Nội, nơi Minh vẫn chờ lá thư của Lan. "

_SQL = [
    # one voice
    "INSERT INTO voices (id, name, kind, engine, params) "
    "VALUES (:voice, 'Giọng Bắc', 'preset', 'fake', '{\"seed\": 1}')",
    # books
    """
    INSERT INTO books (id, status, source_key, source_sha, size_bytes, format, title, authors,
                       language, created_at, updated_at)
    SELECT gen_random_uuid(), 'ready', 'books/x/source.epub', md5(:tag || b) || md5(b::text),
           400000, 'epub', 'Sách số ' || b, ARRAY['Tác giả ' || (b % 17)], 'vi',
           now() - make_interval(mins => (:books - b) * 10), now()
    FROM generate_series(1, :books) b
    """,
    # chapters
    """
    INSERT INTO chapters (id, book_id, idx, title, source_href, char_count)
    SELECT gen_random_uuid(), bk.id, c, 'Chương ' || (c + 1), 'Text/ch' || c || '.xhtml',
           :chapter_chars
    FROM books bk CROSS JOIN generate_series(0, :chapters - 1) c
    WHERE bk.id <> ALL(:exclude)
    """,
    # renders: an old finished one and the default one
    """
    INSERT INTO renders (id, book_id, voice_id, engine, engine_version, is_default, created_at)
    SELECT gen_random_uuid(), bk.id, :voice, 'fake', '1', d, bk.created_at
    FROM books bk CROSS JOIN (VALUES (false), (true)) v(d)
    """,
    # chapter_audio: done for the old render, pending for the default one
    """
    INSERT INTO chapter_audio (render_id, chapter_id, status, done_chars, total_chars,
                               audio_key, timings_key, duration_ms, chapter_key)
    SELECT r.id, ch.id,
           CASE WHEN r.is_default THEN 'pending' ELSE 'done' END,
           CASE WHEN r.is_default THEN 0 ELSE ch.char_count END, ch.char_count,
           CASE WHEN r.is_default THEN NULL ELSE 'audio/' || r.id || '/' || ch.id || '.m4a' END,
           CASE WHEN r.is_default THEN NULL ELSE 'audio/' || r.id || '/' || ch.id || '.json' END,
           CASE WHEN r.is_default THEN NULL ELSE ch.char_count * 70 END,
           CASE WHEN r.is_default THEN NULL ELSE md5(ch.id::text) || md5(r.id::text) END
    FROM renders r JOIN chapters ch ON ch.book_id = r.book_id
    """,
    # job history of the old render: synth, assemble, push per chapter, all done
    """
    INSERT INTO jobs (kind, payload, render_id, chapter_id, priority, status, attempts,
                      run_after, created_at)
    SELECT k, jsonb_build_object('render_id', r.id, 'chapter_id', ch.id), r.id, ch.id,
           100 + ch.idx, 'done', 0, r.created_at, r.created_at
    FROM renders r JOIN chapters ch ON ch.book_id = r.book_id
         CROSS JOIN (VALUES ('synth_chapter'), ('assemble_chapter'), ('send_push')) v(k)
    WHERE NOT r.is_default
    """,
    # parse_book history
    """
    INSERT INTO jobs (kind, payload, priority, status, run_after, created_at)
    SELECT 'parse_book', jsonb_build_object('book_id', bk.id), 1, 'done', bk.created_at,
           bk.created_at
    FROM books bk
    """,
    # the queue: one queued synth job per chapter of the default render
    """
    INSERT INTO jobs (kind, payload, render_id, chapter_id, priority, status, run_after,
                      created_at)
    SELECT 'synth_chapter', jsonb_build_object('render_id', r.id, 'chapter_id', ch.id),
           r.id, ch.id, CASE WHEN ch.idx = 0 THEN 10 ELSE 100 + ch.idx END, 'queued',
           r.created_at, r.created_at + make_interval(secs => ch.idx)
    FROM renders r JOIN chapters ch ON ch.book_id = r.book_id
    WHERE r.is_default AND :queue
    """,
    # listening positions
    """
    INSERT INTO playback_progress (book_id, render_id, chapter_id, position_ms, speed, finished,
                                   updated_at)
    SELECT r.book_id, r.id, ch.id, 60000, 1.0, false, now() - make_interval(mins => ch.idx)
    FROM renders r JOIN chapters ch ON ch.book_id = r.book_id AND ch.idx = 0
    WHERE r.is_default AND :progress
    """,
    # segments
    """
    INSERT INTO segments (chapter_id, idx, para_idx, kind, text_display, text_tts, text_hash,
                          pause_after_ms)
    SELECT ch.id, s, s / 4, CASE WHEN s = 0 THEN 'heading' ELSE 'body' END,
           left(repeat(:sentence, 3), 100 + (s * 37) % 90) || ' ' || s,
           left(repeat(:sentence, 3), 100 + (s * 37) % 90) || ' ' || s,
           md5(ch.id::text || s), CASE WHEN s % 4 = 3 THEN 600 ELSE 250 END
    FROM chapters ch CROSS JOIN generate_series(0, :segments - 1) s
    """,
]


async def seed_library(
    engine: AsyncEngine,
    *,
    books: int,
    chapters: int,
    segments: int,
    big_chapters: int = 0,
    queue: bool = True,
    progress: bool = True,
) -> Library:
    voice_id = uuid.uuid4()
    big_id = uuid.uuid4() if big_chapters else None
    params = {
        "voice": voice_id,
        "books": books,
        "chapters": chapters,
        "segments": segments,
        # 90 x 145 chars per chapter even when no segment rows are seeded (ETA inputs).
        "chapter_chars": max(segments, 90) * 145,
        "tag": uuid.uuid4().hex,
        "queue": queue,
        "progress": progress,
        "sentence": SENTENCE,
        "exclude": [big_id] if big_id else [],
    }
    async with engine.begin() as conn:
        for i, sql in enumerate(_SQL):
            if i == 2 and big_id is not None:
                # The long-TOC book: inserted after the others, with its own chapter count.
                await conn.execute(
                    text(
                        "INSERT INTO books (id, status, source_key, source_sha, size_bytes, "
                        "format, title, language) VALUES (:id, 'ready', 'books/big/source.epub',"
                        " :sha, 1500000, 'epub', 'Sách rất dài', 'vi')"
                    ),
                    {"id": big_id, "sha": uuid.uuid4().hex},
                )
                await conn.execute(
                    text(
                        "INSERT INTO chapters (id, book_id, idx, title, char_count) "
                        "SELECT gen_random_uuid(), :id, c, 'Chương ' || (c + 1), 7500 "
                        "FROM generate_series(0, :n - 1) c"
                    ),
                    {"id": big_id, "n": big_chapters},
                )
            await conn.execute(text(sql), params)
        await conn.execute(text("ANALYZE"))
    return Library(books, chapters, segments, big_id, voice_id)
