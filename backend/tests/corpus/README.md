# Real-world EPUB corpus

Robustness tests of the ingest parser and the Vietnamese text normalizer on ~25 public-domain /
freely licensed books (Wikisource vi via WS Export, Project Gutenberg EPUB2/EPUB3, Standard
Ebooks, one derived book without a TOC).

```sh
make test-corpus            # fetch missing books, then pytest -m corpus tests/corpus
```

- `manifest.toml` — pinned URLs, sha256 (where the source serves a stable file), licence notes,
  expected language and structural features of each book.
- `fetch.py` — standard-library downloader (`python -I tests/corpus/fetch.py`). Books go to the
  git-ignored `.cache/` and are never committed. They are untrusted data: only the app's ingest
  code and the small reference extractor in `corpus.py` open them.
- `test_corpus.py` — per-book checks (marker `corpus`, deselected from the default run): parse
  result, metadata, chapter sanity, text coverage against an independent extractor (90–101 %),
  segment limits, no digits left in Vietnamese TTS text. Heuristic findings are reported in the
  terminal summary and `.cache/corpus-report.json` instead of failing.
- `textnorm_review.py` — regenerates the generated part of `docs/textnorm-review.md`
  (`uv run python -I tests/corpus/textnorm_review.py`).

On a sha256 mismatch for a pinned book, check the new file and update the pin
(`python -I tests/corpus/fetch.py --print-hashes`).
