from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

import pytest

from app.textnorm import Lexicon, build_segments
from app.tts.keys import canonical_json, chapter_key, segment_key, voice_key

HEX64 = re.compile(r"^[0-9a-f]{64}$")
VOICE_ID = "8f14e45f-ceea-467f-a0e6-5f4f2a6c8e1b"
PARAMS = {"temperature": 0.7, "speed": 1.0, "accent": "north"}

# Pinned values: if one of these changes, every cached WAV/m4a is invalidated. Only change them
# together with KEY_SCHEME_VERSION.
PINNED_VOICE_KEY = "e9fe6b374317fd88f2093d4a132fabdfada70bfea70a75f21ff8beb9aa34a2f0"
PINNED_SEGMENT_KEY = "238f9e27236e1c4d11df83881a6432369e7f7c79132a8a153d4039d5e7b57545"
PINNED_CHAPTER_KEY = "3c8f655b1995b7be772cd31489f628bfe5d61d194c2f65b9fe16645bbb9b885c"


def test_canonical_json_sorted_compact_utf8() -> None:
    assert canonical_json({"b": 1, "a": [1, 2], "c": "Việt"}) == '{"a":[1,2],"b":1,"c":"Việt"}'


def test_canonical_json_nested_order_independent() -> None:
    a = {"x": {"b": 1, "a": 2}, "y": [{"d": 1, "c": 2}]}
    b = {"y": [{"c": 2, "d": 1}], "x": {"a": 2, "b": 1}}
    assert canonical_json(a) == canonical_json(b)


def test_canonical_json_float_normalization() -> None:
    assert canonical_json({"s": 1.0}) == canonical_json({"s": 1}) == '{"s":1}'
    assert canonical_json(-0.0) == "0"
    assert canonical_json(0.1) == "0.1"
    assert canonical_json([True, False, None]) == "[true,false,null]"
    assert canonical_json((1, 2)) == "[1,2]"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), {1: "x"}, {"a": {1, 2}}, b"x"])
def test_canonical_json_rejects(bad: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        canonical_json(bad)


def test_voice_key_pinned_and_format() -> None:
    key = voice_key(VOICE_ID, "vieneu-v3-turbo", "3.0.1", PARAMS)
    assert HEX64.match(key)
    assert key == PINNED_VOICE_KEY


def test_voice_key_param_order_and_uuid_independent() -> None:
    reordered = {"accent": "north", "speed": 1, "temperature": 0.7}
    a = voice_key(VOICE_ID, "vieneu-v3-turbo", "3.0.1", PARAMS)
    assert voice_key(UUID(VOICE_ID), "vieneu-v3-turbo", "3.0.1", reordered) == a


@pytest.mark.parametrize(
    ("voice_id", "engine", "version", "params"),
    [
        ("00000000-0000-0000-0000-000000000000", "vieneu-v3-turbo", "3.0.1", PARAMS),
        (VOICE_ID, "valtec", "3.0.1", PARAMS),
        (VOICE_ID, "vieneu-v3-turbo", "3.0.2", PARAMS),
        (VOICE_ID, "vieneu-v3-turbo", "3.0.1", {**PARAMS, "speed": 1.1}),
        (VOICE_ID, "vieneu-v3-turbo", "3.0.1", {}),
    ],
)
def test_voice_key_changes_with_any_input(
    voice_id: str, engine: str, version: str, params: dict[str, object]
) -> None:
    base = voice_key(VOICE_ID, "vieneu-v3-turbo", "3.0.1", PARAMS)
    assert voice_key(voice_id, engine, version, params) != base


def test_segment_key_pinned() -> None:
    key = segment_key(PINNED_VOICE_KEY, "Xin chào các bạn.")
    assert HEX64.match(key)
    assert key == PINNED_SEGMENT_KEY


def test_segment_key_depends_on_voice_and_text() -> None:
    vk1 = voice_key(VOICE_ID, "e", "1", {})
    vk2 = voice_key(VOICE_ID, "e", "2", {})
    assert segment_key(vk1, "a") != segment_key(vk2, "a")
    assert segment_key(vk1, "a") != segment_key(vk1, "b")
    assert segment_key(vk1, "a") == segment_key(vk1, "a")


def test_segment_key_no_concatenation_ambiguity() -> None:
    assert segment_key("ab", "c") != segment_key("a", "bc")


def test_chapter_key_pinned_and_sensitive() -> None:
    items = [("a" * 64, 250), ("b" * 64, 600)]
    key = chapter_key(items)
    assert HEX64.match(key)
    assert key == PINNED_CHAPTER_KEY
    assert chapter_key(list(reversed(items))) != key
    assert chapter_key([("a" * 64, 250), ("b" * 64, 601)]) != key
    assert chapter_key(tuple(items)) == key
    assert chapter_key([]) != key


def test_chapter_key_rejects_non_int_pause() -> None:
    with pytest.raises(TypeError):
        chapter_key([("a" * 64, 250.0)])  # type: ignore[list-item]
    with pytest.raises(TypeError):
        chapter_key([("a" * 64, True)])


@dataclass(frozen=True)
class Block:
    kind: str
    text: str


def _chapter_keys(paragraphs: list[str]) -> tuple[list[str], str]:
    vk = voice_key(VOICE_ID, "vieneu-v3-turbo", "3.0.1", PARAMS)
    blocks = [Block("heading", "Chương I")] + [Block("paragraph", p) for p in paragraphs]
    segs = build_segments(blocks, max_chars=40, lexicon=Lexicon())
    seg_keys = [segment_key(vk, s.text_tts) for s in segs]
    pauses = [s.pause_after_ms for s in segs]
    return seg_keys, chapter_key(list(zip(seg_keys, pauses, strict=True)))


def test_editing_one_sentence_changes_exactly_one_segment_and_chapter_key() -> None:
    original = [
        "Sáng nay trời mưa rất to ở Hà Nội. Đường phố ngập nước khắp nơi.",
        "Tôi ở nhà đọc sách cả ngày. Buổi tối trời tạnh.",
    ]
    edited = [
        "Sáng nay trời mưa rất to ở Hà Nội. Đường phố ngập nước khắp chốn.",
        "Tôi ở nhà đọc sách cả ngày. Buổi tối trời tạnh.",
    ]
    keys_a, chapter_a = _chapter_keys(original)
    keys_b, chapter_b = _chapter_keys(edited)
    assert len(keys_a) == len(keys_b) == 5
    assert sum(a != b for a, b in zip(keys_a, keys_b, strict=True)) == 1
    assert chapter_a != chapter_b


def test_unchanged_text_gives_same_keys() -> None:
    paragraphs = ["Ngày 2/9/1945. Một câu khác."]
    assert _chapter_keys(paragraphs) == _chapter_keys(list(paragraphs))
