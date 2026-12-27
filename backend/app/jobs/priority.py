"""Job priority policy (architecture Part II §4). Lower values run first.

| Level      | Job                                              | When                         |
| ---------- | ------------------------------------------------ | ---------------------------- |
| 0          | ``voice_preview``                                | user waits for a preview     |
| 1          | chapter open but without audio                   | ``POST .../prioritize``      |
| 2          | all remaining chapters of one book               | "Prioritize" on Processing   |
| 5          | the 2 chapters after the listening position      | every position sync          |
| 10         | chapter 1 of a new render                        | render created               |
| 100 + idx  | remaining chapters                               | background, in order         |
| 500 + idx  | ``stale`` chapters after text edits              | only when nothing else waits |

``assemble_chapter`` and ``send_push`` inherit the priority of their chapter. Jobs outside the
table (``parse_book``, ``resegment_book``, ``delete_objects``) use the extra levels below.
Every priority in the codebase must come from this module.
"""

VOICE_PREVIEW = 0
OPEN_CHAPTER = 1
PRIORITIZE_BOOK = 2
LOOKAHEAD = 5
FIRST_CHAPTER = 10
BACKGROUND_BASE = 100
STALE_BASE = 500

# Not in the architecture table:
PARSE_BOOK = OPEN_CHAPTER  # the user is waiting for the review screen
# Resegment after a lexicon edit: after the assembly of chapters someone is about to hear
# (levels <= 10), before background assembly (100 + idx). Its output is only ``stale`` work.
RESEGMENT_BOOK = 50
MAINTENANCE = 1000  # cleanup (delete_objects): after everything else

LOOKAHEAD_CHAPTERS = 2


def background(idx: int) -> int:
    """Remaining chapters of a render, in book order."""
    return BACKGROUND_BASE + idx


def stale(idx: int) -> int:
    """A ``stale`` chapter re-rendered after a text, lexicon or language edit."""
    return STALE_BASE + idx


def new_render_chapter(idx: int, *, first_idx: int = 0) -> int:
    """Initial priority of a chapter when a render is created: chapter 1 jumps the queue."""
    return FIRST_CHAPTER if idx == first_idx else background(idx)
