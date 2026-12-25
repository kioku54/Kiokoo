"""Deterministic synthetic Vietnamese content for the performance tests.

Text is invented (no copyrighted material) and built from sentence templates that exercise the
normalizer the way real novels do: numbers, dates, times, money, percentages, abbreviations,
Roman numerals, dialogue, and the occasional very long sentence that must be split at the
200-character segment limit.
"""

import io
import random
import wave
from collections.abc import Iterator

import numpy as np

from tests.fixtures.build_epubs import Item, Ref, build_epub, nav_doc, opf, simple_metadata, xhtml

NAMES = ["Minh", "Lan", "Hùng", "Thảo", "Quân", "Mai", "Tuấn", "Hoa", "Dũng", "Ngọc", "Bảo"]
PLACES = ["Hà Nội", "TP.HCM", "Huế", "Đà Nẵng", "Hải Phòng", "Cần Thơ", "Sa Pa", "Hội An"]
THINGS = ["lá thư", "chiếc đồng hồ", "cuốn sổ", "tấm ảnh", "chiếc chìa khóa", "bức tranh"]
FEELINGS = ["bồi hồi", "lặng lẽ", "ngập ngừng", "vui mừng", "lo lắng", "bình thản"]
WEATHER = ["Mưa phùn", "Nắng hạ", "Gió mùa", "Sương sớm", "Trời âm u", "Nắng vàng"]

TEMPLATES = [
    "{n1} bước vào căn phòng nhỏ ở {p1}, nơi {t1} vẫn nằm yên trên bàn như {k} năm trước.",
    "{w} phủ kín con phố, và {n1} nghĩ về những ngày còn ở {p1} với {n2}.",
    "Ngày {d}/{m}/{y}, {n1} nhận được {t1} từ {n2}, kèm theo một lời nhắn ngắn ngủi.",
    "Lúc {h}:{mi}, chuyến tàu từ {p1} đến {p2} chậm mất {k} phút.",
    "Giá vé đã tăng lên {money}.000 đồng, nhiều hơn {pct}% so với năm ngoái.",
    "“Anh có chắc không?” {n2} hỏi, giọng {f}.",
    "“Tôi chắc chắn,” {n1} đáp. “Chúng ta sẽ gặp lại nhau ở {p2}.”",
    "Chương {roman} của cuốn sách cũ kể về {t1} mà ông nội {n1} để lại.",
    "PGS.TS. {n2} từng nói rằng mỗi {t1} đều mang theo một câu chuyện riêng.",
    "Quãng đường {km} km dường như dài vô tận khi {n1} cảm thấy {f}.",
    "{n1} mỉm cười.",
    "Không ai trả lời.",
    (
        "Trong suốt những năm tháng ấy, {n1} đã đi qua {p1}, {p2} và rất nhiều thị trấn nhỏ "
        "khác, gặp gỡ những con người xa lạ, lắng nghe những câu chuyện không đầu không cuối, "
        "và dần hiểu ra rằng điều quan trọng nhất không phải là nơi mình đến mà là những người "
        "đã cùng mình đi qua quãng đường dài ấy, dù chỉ trong chốc lát, dù chẳng bao giờ gặp lại."
    ),
]
ROMANS = ["I", "II", "III", "IV", "V", "VI", "VII", "IX", "XII", "XIV"]


def _sentence(rng: random.Random) -> str:
    tpl = rng.choice(TEMPLATES)
    n1, n2 = rng.sample(NAMES, 2)
    p1, p2 = rng.sample(PLACES, 2)
    return tpl.format(
        n1=n1,
        n2=n2,
        p1=p1,
        p2=p2,
        t1=rng.choice(THINGS),
        f=rng.choice(FEELINGS),
        w=rng.choice(WEATHER),
        k=rng.randint(2, 59),
        d=rng.randint(1, 28),
        m=rng.randint(1, 12),
        y=rng.randint(1945, 2024),
        h=rng.randint(0, 23),
        mi=f"{rng.randint(0, 59):02d}",
        money=rng.randint(15, 950),
        pct=rng.randint(2, 75),
        roman=rng.choice(ROMANS),
        km=rng.randint(3, 1700),
    )


def paragraphs(rng: random.Random, chars: int) -> Iterator[str]:
    """Paragraphs of 1-8 sentences, about ``chars`` characters in total."""
    total = 0
    while total < chars:
        para = " ".join(_sentence(rng) for _ in range(rng.randint(1, 8)))
        total += len(para)
        yield para


def chapter_xhtml(rng: random.Random, title: str, chars: int) -> tuple[str, int]:
    body = [f"<h1>{title}</h1>"]
    count = 0
    for i, para in enumerate(paragraphs(rng, chars)):
        if i and i % 40 == 0:
            body.append("<p>* * *</p>")  # scene break
        body.append(f"<p>{para}</p>")
        count += len(para)
    return xhtml("\n".join(body), title), count


def synthetic_epub(*, chapters: int, total_chars: int, seed: int = 1) -> tuple[bytes, int]:
    """An EPUB 3 (nav TOC) with ``chapters`` chapters of roughly equal size.

    Returns the EPUB bytes and the number of body characters written.
    """
    rng = random.Random(seed)
    per_chapter = total_chars // chapters
    files: dict[str, str | bytes] = {}
    items = [Item("nav", "nav.xhtml", properties="nav")]
    spine = [Ref("nav", linear=False)]
    toc = []
    written = 0
    for i in range(chapters):
        title = f"Chương {i + 1}"
        doc, n = chapter_xhtml(rng, title, per_chapter)
        written += n
        href = f"Text/ch{i + 1:03d}.xhtml"
        files[f"OEBPS/{href}"] = doc
        items.append(Item(f"ch{i + 1}", href))
        spine.append(Ref(f"ch{i + 1}"))
        toc.append(f'<li><a href="{href}">{title}</a></li>')
    files["OEBPS/nav.xhtml"] = nav_doc("<ol>\n" + "\n".join(toc) + "\n</ol>")
    files["OEBPS/content.opf"] = opf(
        metadata=simple_metadata(f"Sách thử hiệu năng {seed}"), items=items, spine=spine
    )
    return build_epub(files), written


# ---- Audio ------------------------------------------------------------------------------------

SAMPLE_RATE = 24_000
_NOISE_SECONDS = 30
_noise: np.ndarray | None = None


def _noise_pcm16() -> np.ndarray:
    """30 s of quiet speech-like noise (PCM16), sliced to build WAVs quickly."""
    global _noise
    if _noise is None:
        rng = np.random.default_rng(0)
        n = _NOISE_SECONDS * SAMPLE_RATE
        t = np.arange(n) / SAMPLE_RATE
        signal = 0.2 * np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
        signal += 0.02 * rng.standard_normal(n)
        _noise = (signal * 32767).astype("<i2")
    return _noise


def wav_bytes(seconds: float, *, offset: int = 0) -> bytes:
    """PCM16 mono WAV at 24 kHz of ``seconds`` (what the TTS endpoint uploads per segment)."""
    noise = _noise_pcm16()
    n = max(1, round(seconds * SAMPLE_RATE))
    start = offset % (len(noise) - 1)
    reps = (start + n) // len(noise) + 1
    pcm = np.tile(noise, reps)[start : start + n]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()
