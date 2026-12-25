from __future__ import annotations

from dataclasses import dataclass

from app.textnorm import Lexicon, normalize_for_tts


@dataclass
class Row:
    term: str
    spoken: str


def test_longest_match_wins() -> None:
    lex = Lexicon([("New", "niu"), ("New York", "niu oóc")])
    assert lex.apply("New York và New") == "niu oóc và niu"


def test_word_boundaries_with_vietnamese_letters() -> None:
    lex = Lexicon([("Lan", "Lăn")])
    assert lex.apply("Lan và Lành, Lanh") == "Lăn và Lành, Lanh"
    assert lex.apply("(Lan)") == "(Lăn)"


def test_terms_with_punctuation_edges() -> None:
    lex = Lexicon([("C++", "xi cộng cộng"), ("Mr.", "mít tơ")])
    assert lex.apply("học C++ với Mr. Smith") == "học xi cộng cộng với mít tơ Smith"


def test_case_sensitive_by_default() -> None:
    lex = Lexicon([("AI", "ây ai")])
    assert lex.apply("AI là ai?") == "ây ai là ai?"


def test_case_insensitive_option() -> None:
    lex = Lexicon([("iphone", "ai phôn")], case_sensitive=False)
    assert lex.apply("iPhone, IPHONE, iphone") == "ai phôn, ai phôn, ai phôn"


def test_book_layer_overrides_global() -> None:
    global_entries = [("Harry", "Ha-ri"), ("Hogwarts", "Hóc-oát")]
    book_entries = [Row("Harry", "Hen-ri")]
    lex = Lexicon.merged(global_entries, book_entries)
    assert lex.apply("Harry ở Hogwarts") == "Hen-ri ở Hóc-oát"
    assert len(lex) == 2


def test_single_pass_no_recursive_replacement() -> None:
    lex = Lexicon([("A", "B"), ("B", "C")])
    assert lex.apply("A B") == "B C"


def test_empty_and_blank_terms_ignored() -> None:
    lex = Lexicon([("", "x"), ("   ", "y")])
    assert not lex
    assert lex.apply("abc") == "abc"


def test_terms_are_unicode_normalized() -> None:
    lex = Lexicon([("“Kio”", "ki ô")])
    assert lex.apply('nói "Kio" đi') == "nói ki ô đi"
    decomposed = Lexicon([("Ho\u0300a", "Hoa")])
    assert decomposed.apply("Hòa") == "Hoa"


def test_fingerprint_is_deterministic_and_order_independent() -> None:
    a = Lexicon([("x", "1"), ("y", "2")])
    b = Lexicon([("y", "2"), ("x", "1")])
    assert a.fingerprint() == b.fingerprint()
    assert len(a.fingerprint()) == 64
    assert a.fingerprint() == Lexicon([("x", "1"), ("y", "2")]).fingerprint()


def test_fingerprint_changes_with_content_and_flags() -> None:
    base = Lexicon([("x", "1")])
    assert base.fingerprint() != Lexicon([("x", "2")]).fingerprint()
    assert base.fingerprint() != Lexicon([("x", "1"), ("z", "3")]).fingerprint()
    assert base.fingerprint() != Lexicon([("x", "1")], case_sensitive=False).fingerprint()
    assert Lexicon().fingerprint() != base.fingerprint()


def test_fingerprint_pinned() -> None:
    assert Lexicon().fingerprint() == (
        "be2d77db275a32ddd430027c9f9628ecc6e79ed528e9c8715e0e6881f3bae84e"
    )
    assert Lexicon([("AI", "ây ai")]).fingerprint() == (
        "83b640b2e552ebad1c5ba0b4ae253531639688388ab2414c27ee4821c30b287a"
    )


def test_user_lexicon_runs_before_builtin_abbreviations() -> None:
    lex = Lexicon([("TP.HCM", "Sài Gòn")])
    assert normalize_for_tts("Về TP.HCM.", lexicon=lex) == "Về Sài Gòn."


def test_english_code_switching_via_lexicon() -> None:
    lex = Lexicon([("email", "i-meo"), ("Facebook", "phây-búc")])
    assert (
        normalize_for_tts("Gửi email qua Facebook 2 lần.", lexicon=lex)
        == "Gửi i-meo qua phây-búc hai lần."
    )


def test_entries_sorted_and_effective() -> None:
    lex = Lexicon.merged([("b", "1"), ("a", "2")], [("b", "3")])
    assert [(e.term, e.spoken) for e in lex.entries] == [("a", "2"), ("b", "3")]
