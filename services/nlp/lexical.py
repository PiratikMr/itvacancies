"""Первый уровень нормализации (L1 v1) для второго уровня: та же формула, что в ETL.

Источник истины — Scala: DefaultSimilarityStrategy (numberBonus = false, shortTokenGuard = true),
TextNormalizer, ScoringAlgorithms; веса — conf/base/normalization.conf.
Python-перенос и его паритет со Spark: research/ash_research/level1.py, algos.l1_v1.
snowballstemmer закреплён на 2.2.0: эта версия стеммит так же, как стеммер ETL.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import lru_cache

import snowballstemmer
from rapidfuzz.distance import Levenshtein


@dataclass(frozen=True)
class Settings:
    min_score: float = 0.85
    number_penalty: float = 0.6
    ngram_weight: float = 0.6
    lev_weight: float = 0.4
    ngram_size: int = 3


_D = Settings()
_STRICT = replace(_D, ngram_weight=0.3, lev_weight=0.7, ngram_size=2)
_TECH = replace(_D, number_penalty=1.0, ngram_weight=0.5, lev_weight=0.5, ngram_size=2)
_LOCATION = replace(_D, number_penalty=0.1, ngram_weight=0.4, lev_weight=0.6)

SETTINGS = {
    "employer": replace(_D, ngram_weight=0.75, lev_weight=0.35, min_score=0.7),
    "currency": _STRICT, "schedule": _STRICT, "employment": _STRICT, "platform": _STRICT,
    "skill": _TECH, "experience": _TECH, "language_level": _TECH, "grade": _TECH,
    "location": _LOCATION, "country": _LOCATION,
}

_GARBAGE = re.compile(r"http[s]?://\S+|<[^>]+>|&[a-z0-9#]+;|\[(.*?)\]\([^)]+\)")
_KEEP = re.compile(r"[^a-z0-9а-я+#]")
_NUM = re.compile(r"[0-9]+")
_RU = snowballstemmer.stemmer("russian")
_EN = snowballstemmer.stemmer("english")


@lru_cache(maxsize=200_000)
def _stem(word: str) -> str:
    ru = any("Ѐ" <= c <= "ӿ" for c in word)
    return (_RU if ru else _EN).stemWord(word)


@lru_cache(maxsize=200_000)
def normalize(text: str) -> str:
    """Отсортированные стемы `_стем_` через пробел (DefaultSimilarityStrategy.normalize)."""
    if not text or not text.strip():
        return ""
    s = text.lower().replace("ё", "е").replace("й", "и")
    s = _KEEP.sub(" ", _GARBAGE.sub(" ", s))
    return " ".join(sorted(f"_{_stem(w)}_" for w in s.split() if w))


def _ngrams(s: str, n: int) -> set[str]:
    return {s[i:i + n] for i in range(len(s) - n + 1)} if len(s) >= n else set()


def _words(norm: str) -> set[str]:
    return {t.strip("_") for t in norm.split()} - {""}


def short_token_conflict(na: str, nb: str) -> bool:
    a, b = _words(na), _words(nb)
    da = {w for w in a - b if len(w) <= 4 and not w.isdigit()}
    db = {w for w in b - a if len(w) <= 4 and not w.isdigit()}
    return bool(da) and bool(db) and all(Levenshtein.distance(x, y) >= 2 for x in da for y in db)


def score(na: str, nb: str, st: Settings) -> float:
    """R = S·(1 + γ·min(P, 0)), 0 при конфликте коротких слов."""
    if na == nb:
        return 1.0 if na else 0.0
    m = max(len(na), len(nb))
    lev = 1.0 if m == 0 else 1.0 - Levenshtein.distance(na, nb) / m
    g1, g2 = _ngrams(na, st.ngram_size), _ngrams(nb, st.ngram_size)
    dice = 2.0 * len(g1 & g2) / (len(g1) + len(g2)) if g1 or g2 else 0.0
    s = lev * st.lev_weight + dice * st.ngram_weight
    n1, n2 = set(_NUM.findall(na)), set(_NUM.findall(nb))
    p = 0.0 if not n1 and not n2 else 2.0 * len(n1 & n2) / len(n1 | n2) - 1.0
    if short_token_conflict(na, nb):
        return 0.0
    return min(1.0, max(0.0, s * (1 + st.number_penalty * min(p, 0.0))))
