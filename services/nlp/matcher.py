import re

import numpy as np
from rapidfuzz import fuzz, process
from sentence_transformers import SentenceTransformer, util

import config
import lexical


class TextNormalizer:
    """Препроцессинг текста перед матчингом."""

    _version_re = re.compile(r"\s+\d[\d.]*(?:\s*(?:lts|rc|beta|alpha|sp)\d*)?$", re.IGNORECASE)
    _brackets_re = re.compile(r"\s*[\(\[\{].*?[\)\]\}]\s*")
    _multi_space_re = re.compile(r"\s{2,}")
    # + и # не удаляем: иначе C++ и C# сводятся к c.
    _punct_re = re.compile(r"[,;:!?\"'`~@$%^&*=<>{}|\\]")
    _slash_sep_re = re.compile(r"\s*/\s*")
    _numbers_re = re.compile(r"\d+")

    _char_map = str.maketrans("соаерхум", "coaepxym")

    def __init__(self):
        sorted_prefixes = sorted(config.NOISE_PREFIXES, key=len, reverse=True)
        pattern = "|".join(re.escape(p) for p in sorted_prefixes)
        self._noise_re = re.compile(rf"^(?:{pattern})\s+", re.IGNORECASE)

    def normalize(self, text: str) -> str:
        t = text.strip().lower()
        t = self._brackets_re.sub(" ", t)
        t = self._noise_re.sub("", t)
        t = self._punct_re.sub(" ", t)
        t = self._multi_space_re.sub(" ", t).strip()
        return t

    def strip_version(self, text: str) -> str:
        return self._version_re.sub("", text).strip()

    def numbers(self, text: str) -> frozenset[str]:
        return frozenset(self._numbers_re.findall(text))

    def visual_normalize(self, text: str) -> str:
        return text.translate(self._char_map)

    def tokenize(self, text: str) -> set[str]:
        return set(text.split())

    def split_slash(self, text: str) -> list[str]:
        parts = self._slash_sep_re.split(text)
        return [p.strip() for p in parts if p.strip()]


def pair_score(norm: TextNormalizer, c_norm: str, g_norm: str, sem_score: float, threshold: float) -> dict:
    """Итоговая оценка пары (кандидат, эталон) и её слагаемые."""
    c_vis = norm.visual_normalize(c_norm)
    g_vis = norm.visual_normalize(g_norm)
    c_tokens = norm.tokenize(c_norm)
    g_tokens = norm.tokenize(g_norm)

    token_sort = fuzz.token_sort_ratio(c_vis, g_vis) / 100.0
    wratio = fuzz.WRatio(c_vis, g_vis) / 100.0
    union = c_tokens | g_tokens
    jaccard = len(c_tokens & g_tokens) / len(union) if union else 0.0

    final_score = (
        sem_score * config.SEMANTIC_WEIGHT
        + token_sort * config.TOKEN_SORT_WEIGHT
        + wratio * config.WRATIO_WEIGHT
        + jaccard * config.JACCARD_WEIGHT
    )

    c_nums, g_nums = norm.numbers(c_norm), norm.numbers(g_norm)
    versions_conflict = bool(c_nums) and bool(g_nums) and c_nums != g_nums

    # Версии не противоречат: PostgreSQL 14 и PostgreSQL 15 разные значения.
    if not versions_conflict and norm.strip_version(c_norm) == norm.strip_version(g_norm):
        final_score = max(final_score, 0.98)

    # Вложенность считается совпадением только при шумовых лишних словах.
    if c_tokens and g_tokens and (c_tokens <= g_tokens or g_tokens <= c_tokens):
        extra = c_tokens ^ g_tokens
        if extra and extra <= config.GENERIC_TOKENS:
            final_score = max(final_score, threshold + 0.05)

    if versions_conflict:
        final_score = min(final_score, threshold - 0.01)

    exact = fuzz.ratio(c_vis, g_vis) / 100.0
    len_c, len_g = len(c_norm), len(g_norm)
    if len_g <= 3 and len_c <= 3:
        if exact < 0.90:
            final_score = 0.0
    elif len_g <= 2 and len_c > len_g + 2:
        final_score = 0.0
    elif len_c <= 2 and len_g > len_c + 2:
        final_score = 0.0
    elif max(len_g, len_c) <= 6 and exact < 0.80:
        if sem_score < 0.90:
            final_score = 0.0

    return {
        "final_score": round(final_score, 4),
        "sem_score": round(sem_score, 4),
        "fuzz_score": round(wratio, 4),
        "token_sort": round(token_sort, 4),
        "jaccard": round(jaccard, 4),
        "versions_conflict": versions_conflict,
    }


class HybridMatcher:
    """Второй уровень: каскад L1 v1 (lexical) и косинуса модели эмбеддингов."""

    def __init__(self):
        print(f"[matcher] Загрузка модели '{config.SEMANTIC_MODEL_NAME}'...")
        self.model = SentenceTransformer(config.SEMANTIC_MODEL_NAME)
        self.normalizer = TextNormalizer()
        self.golden_embeddings = None
        self.golden_names: list[str] = []
        self.golden_ids: list[int] = []
        self._golden_normalized: list[str] = []

    def prepare_golden(self, golden_records: list[tuple[int, str]]):
        if not golden_records:
            return

        self.golden_ids = [r[0] for r in golden_records]
        self.golden_names = [r[1] for r in golden_records]
        self._golden_normalized = [self.normalizer.normalize(n) for n in self.golden_names]

        print(f"[matcher] Кодирование {len(self._golden_normalized)} эталонных записей...")
        self.golden_embeddings = self.model.encode(
            self._golden_normalized, convert_to_tensor=True, show_progress_bar=False,
            normalize_embeddings=True,
        )
        print("[matcher] Готово.")

    def match_all(
        self,
        candidates: list[tuple[int, str]],
        threshold: float,
        rejected: set[tuple[int, int]] | None = None,
        top_k: int = config.TOP_K,
        dimension: str | None = None,
    ) -> list[dict]:
        """Лучший эталон для каждого кандидата — каскад первого уровня v1 и косинуса модели.

        Пара проходит, если L1 v1 ≥ порога справочника из ETL (опечатки, перестановки) или
        косинус ≥ threshold (синонимы, перевод), и у неё нет конфликта коротких слов.
        Оценка пары — максимум из прошедших.
        Кандидаты отбираются top-k по косинусу и top-k по token_sort, а не перебором всех пар.
        Пары, отклонённые оператором, пропускаются.
        """
        if self.golden_embeddings is None or not self.golden_names or not candidates:
            return []
        rejected = rejected or set()
        norm = self.normalizer
        l1_settings = lexical.SETTINGS.get(dimension or "", lexical.Settings())

        c_norms = [norm.normalize(n) for _, n in candidates]
        c_emb = self.model.encode(c_norms, convert_to_tensor=True, show_progress_bar=False,
                                  normalize_embeddings=True)
        sem = util.cos_sim(c_emb, self.golden_embeddings).cpu().numpy()

        k = min(top_k, len(self.golden_names))
        sem_top = np.argpartition(-sem, k - 1, axis=1)[:, :k]
        g_vis = [norm.visual_normalize(g) for g in self._golden_normalized]
        lex = process.cdist([norm.visual_normalize(c) for c in c_norms], g_vis,
                            scorer=fuzz.token_sort_ratio, workers=-1)
        lex_top = np.argpartition(-lex, k - 1, axis=1)[:, :k]
        g_l1 = [lexical.normalize(n) for n in self.golden_names]

        out = []
        for i, (cand_id, cand_name) in enumerate(candidates):
            c_l1 = lexical.normalize(cand_name)
            best = None
            for j in set(sem_top[i].tolist()) | set(lex_top[i].tolist()):
                g_id = self.golden_ids[j]
                if g_id == cand_id or (cand_id, g_id) in rejected:
                    continue
                if c_norms[i] == self._golden_normalized[j]:
                    continue
                # Разные короткие аббревиатуры не склеиваем, даже если модель считает их близкими.
                if lexical.short_token_conflict(c_l1, g_l1[j]):
                    continue
                sem_score = float(sem[i, j])
                l1_score = lexical.score(c_l1, g_l1[j], l1_settings)
                passed = []
                if l1_score >= l1_settings.min_score:
                    passed.append(("l1", l1_score))
                if sem_score >= threshold:
                    passed.append(("semantic", sem_score))
                if not passed:
                    continue
                via, final = max(passed, key=lambda x: x[1])
                if best is None or final > best["final_score"]:
                    best = {
                        "golden_id": g_id,
                        "golden_name": self.golden_names[j],
                        "candidate_id": cand_id,
                        "candidate_name": cand_name,
                        "final_score": round(final, 4),
                        "sem_score": round(sem_score, 4),
                        "l1_score": round(l1_score, 4),
                        "via": via,
                        # совместимость с интерфейсом
                        "fuzz_score": round(l1_score, 4),
                        "token_sort": round(float(lex[i, j]) / 100.0, 4),
                        "jaccard": None,
                    }
            if best is not None:
                out.append(best)
        return out
