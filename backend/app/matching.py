"""Fuzzy title matching with an explicit 'am I sure?' answer."""
import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz

CLEAR_SCORE = 90
CLEAR_GAP = 15
FLOOR = 65
STOP = {"the", "a", "an", "my", "task", "card", "item", "ticket", "one", "this", "that", "called", "named", "titled"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s)).strip()


def dedupe_key(s: str) -> str:
    """Looser than equality, stricter than norm(): 'C++' and 'C#' must stay different."""
    s = unicodedata.normalize("NFKC", s or "").casefold()
    return re.sub(r"\s+", " ", s).strip().strip(".,;:!").strip() or s.strip()


def _token(q: str, t: str) -> float:
    if q == t:
        return 100
    if len(q) >= 3 and len(t) >= 3 and (t.startswith(q) or q.startswith(t)):
        # doc/docs is nearly the same word, doc/documentation is only a hint
        return 96 if abs(len(q) - len(t)) <= 2 else 86
    if any(c.isdigit() for c in q + t):  # q1 and q2 look alike but mean different things
        return 0
    return fuzz.ratio(q, t)


def score(query: str, title: str) -> float:
    q, t = norm(query), norm(title)
    if not q or not t:
        return 100 if dedupe_key(query) == dedupe_key(title) else 0
    if q == t:
        return 100
    qt = [w for w in q.split() if w not in STOP] or q.split()
    tt = t.split()
    if qt == ([w for w in tt if w not in STOP] or tt):
        return 99
    total = sum(len(w) for w in qt)
    cover = sum(max(_token(w, x) for x in tt) * len(w) for w in qt) / total
    return round(min(97, max(cover, fuzz.ratio(q, t))), 1)


@dataclass
class Match:
    candidates: list  # [(task, score)], best first
    clear: bool       # exactly one task is safe to act on

    @property
    def top(self):
        return self.candidates[0][0] if self.candidates else None


def numbered(query: str, tasks: list):
    """The card whose number is '#42' or '42', if any."""
    m = re.fullmatch(r"\s*(?:#|no\.?|number)?\s*(\d{1,9})\s*", query, re.I)
    return next((t for t in tasks if m and t.number == int(m[1])), None)


def find(query: str, tasks: list) -> Match:
    if query.strip().startswith("#") and re.fullmatch(r"#\s*\d+", query.strip()):
        t = numbered(query, tasks)
        return Match([(t, 100)] if t else [], bool(t))
    scored = sorted(((t, score(query, t.title)) for t in tasks), key=lambda x: -x[1])
    scored = [x for x in scored if x[1] >= FLOOR]
    if not scored:
        t = numbered(query, tasks)  # a plain '42' is a title first, then a number
        return Match([(t, 100)], True) if t else Match([], False)
    raw = [x for x in scored if dedupe_key(x[0].title) == dedupe_key(query)]
    if raw:  # a full, exact title beats partial matches
        rest = [x for x in scored if x not in raw]
        return Match(raw + rest, len(raw) == 1)
    top = scored[0][1]
    gap = top - (scored[1][1] if len(scored) > 1 else 0)
    return Match(scored, top >= CLEAR_SCORE and gap >= CLEAR_GAP)
