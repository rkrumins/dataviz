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
from typing import List, Optional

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


def name_words(text: Optional[str]) -> List[str]:
    """``text``'s words, lower-cased, in order (repeats kept)."""
    words: List[str] = []
    cur: List[str] = []
    kinds: List[str] = []         # the kind of each letter or digit in ``cur`` (marks not)

    def flush() -> None:
        if cur:
            words.append("".join(cur).lower())
        cur.clear()
        kinds.clear()

    for ch in text or "":
        kind = _kind(ch)
        if kind is None:
            flush()
            continue
        if kind == _MARK:
            if cur:
                cur.append(ch)
            continue
        if kinds:
            prev = kinds[-1]
            if (prev == _DIGIT) != (kind == _DIGIT):
                flush()
            elif kind == _UPPER and prev in (_LOWER, _OTHER):
                flush()
            elif kind == _LOWER and prev == _UPPER and len(kinds) > 1 and kinds[-2] == _UPPER:
                # ``HTTPServer``: the run's last capital starts the next word.
                last = cur.pop()
                marks = []
                while cur and _kind(last) == _MARK:
                    marks.append(last)
                    last = cur.pop()
                kinds.pop()
                flush()
                cur.append(last)
                cur.extend(reversed(marks))
                kinds.append(_UPPER)
        cur.append(ch)
        kinds.append(kind)
    flush()
    return words


def words_field(text: Optional[str]) -> Optional[str]:
    """What ``gxAlt`` holds for a name: its words, each once, in order, a space between them;
    None for a name with no words."""
    words = list(dict.fromkeys(name_words(text)))
    return " ".join(words) if words else None
