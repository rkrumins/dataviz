"""A name's words: what the board's word search finds a name by.

``order_items``, ``orderItems``, ``OrderItems`` and ``ORDER ITEMS`` all hold the words ``order`` and
``items``. A name is split at every character that is neither a letter nor a digit, where a
lower-case letter meets an upper-case one (``createdAt``), before the last capital of a run that
starts a word (``HTTPServer``), and where letters meet digits (``v2``). Words are lower-cased. A
combining mark stays with the letter it marks; a letter with no case (CJK, Hebrew) runs on like a
lower-case one.

The projector stores the words on every node it writes (``gxAlt``, a space between each), and the
word search splits what is typed the same way. ``frontend/src/lib/nameWords.ts`` is the same
function, held to the same vectors (``backend/tests/fixtures/name_words_vectors.json``).
"""
from __future__ import annotations

import unicodedata
from typing import List, Optional, Sequence, Tuple

_UPPER = "U"
_LOWER = "L"
_OTHER = "O"      # a letter with no case, or a number that is not a digit
_DIGIT = "D"
_MARK = "M"


def _kind(ch: str) -> Optional[str]:
    cat = unicodedata.category(ch)
    if cat in ("Lu", "Lt"):
        return _UPPER
    if cat == "Ll":
        return _LOWER
    if cat in ("Lm", "Lo", "Nl", "No"):
        return _OTHER
    if cat == "Nd":
        return _DIGIT
    if cat[0] == "M":
        return _MARK
    return None


def name_word_spans(text: Optional[str]) -> List[Tuple[int, int]]:
    """Where each of ``text``'s words sits, in order (repeats kept): ``(start, end)``, so that
    ``text[start:end]`` lower-cased is the word (:func:`name_words`). A word is one run of the
    text: what is between two words is never part of either."""
    spans: List[Tuple[int, int]] = []
    pos: List[int] = []           # where each letter, digit and mark of the current word sits
    kinds: List[str] = []         # the kind of each letter or digit in it (marks not)

    def flush() -> None:
        if pos:
            spans.append((pos[0], pos[-1] + 1))
        pos.clear()
        kinds.clear()

    for i, ch in enumerate(text or ""):
        kind = _kind(ch)
        if kind is None:
            flush()
            continue
        if kind == _MARK:
            if pos:
                pos.append(i)
            continue
        if kinds:
            prev = kinds[-1]
            if (prev == _DIGIT) != (kind == _DIGIT):
                flush()
            elif kind == _UPPER and prev in (_LOWER, _OTHER):
                flush()
            elif kind == _LOWER and prev == _UPPER and len(kinds) > 1 and kinds[-2] == _UPPER:
                # ``HTTPServer``: the run's last capital starts the next word.
                last = pos.pop()
                marks = []
                while pos and _kind(text[last]) == _MARK:
                    marks.append(last)
                    last = pos.pop()
                kinds.pop()
                flush()
                pos.append(last)
                pos.extend(reversed(marks))
                kinds.append(_UPPER)
        pos.append(i)
        kinds.append(kind)
    flush()
    return spans


def name_words(text: Optional[str]) -> List[str]:
    """``text``'s words, lower-cased, in order (repeats kept)."""
    return [text[start:end].lower() for start, end in name_word_spans(text)]


def query_words(text: Optional[str]) -> List[str]:
    """The words a word search looks for in what was typed: its words, each once, in order."""
    return list(dict.fromkeys(name_words(text)))


def starts_words(words: Sequence[str], wanted: Sequence[str]) -> bool:
    """The word search's test: every word of ``wanted`` starts one of ``words`` (a name's, as
    :func:`name_words` gives them). Nothing wanted matches nothing."""
    return bool(wanted) and all(any(w.startswith(q) for w in words) for q in wanted)


def words_field(text: Optional[str]) -> Optional[str]:
    """What ``gxAlt`` holds for a name: its words, each once, in order, a space between them;
    None for a name with no words."""
    words = list(dict.fromkeys(name_words(text)))
    return " ".join(words) if words else None


def words_refusal(target: Optional[str], case_sensitive: bool) -> Optional[str]:
    """Why a search by words (``match='fulltext'``) can't be answered as asked, or None: it looks
    in an entity's own name only, and words are matched whatever their case."""
    if target != "name":
        return ("A search by words looks in names only: set target to 'name', or match by "
                "'substring' to look elsewhere.")
    if case_sensitive:
        return "A search by words matches words whatever their case: leave caseSensitive off."
    return None
