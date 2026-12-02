"""Deterministic checks of a research report — code, not the LLM (D.10 step 8).

* ``quote_score``: is the quote really in the source text? Word 3-gram overlap after
  normalisation (case, ё/е, quotes, dashes, punctuation), so line breaks, extra spaces
  and typographic quotes don't break a verbatim quote, but a paraphrase does.
* ``fix_citations``: every [n] in the report must point to a known source; dangling
  ones are removed and counted.
"""

import re

VERIFIED_AT = 0.8
_WORD = re.compile(r"[0-9a-zа-я]+")
_CITE = re.compile(r"\[(\d{1,3}(?:\s*[,;]\s*\d{1,3})*)\]")


def words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower().replace("ё", "е"))


def _grams(ws: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(ws[i:i + n]) for i in range(len(ws) - n + 1)}


class SourceIndex:
    """Pre-tokenised source text: many quotes are checked against one page."""

    def __init__(self, text: str):
        self.words = words(text)
        self.joined = " " + " ".join(self.words) + " "
        self.grams3 = _grams(self.words, 3)

    def score(self, quote: str) -> float:
        q = words(quote)
        if not q:
            return 0.0
        if len(q) < 4:  # too short for n-grams: must appear as a whole phrase
            return 1.0 if f" {' '.join(q)} " in self.joined else 0.0
        if f" {' '.join(q)} " in self.joined:
            return 1.0
        grams = _grams(q, 3)
        return len(grams & self.grams3) / len(grams)


def quote_score(quote: str, text: str) -> float:
    return SourceIndex(text).score(quote)


def fix_citations(report: str, valid: set[int]) -> tuple[str, dict]:
    cited: set[int] = set()
    dangling = 0

    def repl(m: re.Match) -> str:
        nonlocal dangling
        nums = [int(x) for x in re.split(r"\s*[,;]\s*", m.group(1))]
        ok = [n for n in nums if n in valid]
        dangling += len(nums) - len(ok)
        cited.update(ok)
        return "".join(f"[{n}]" for n in dict.fromkeys(ok))

    fixed = _CITE.sub(repl, report)
    fixed = re.sub(r"[ \t]+([.,;:])", r"\1", fixed)
    return fixed, {"cited": sorted(cited), "dangling_removed": dangling}
