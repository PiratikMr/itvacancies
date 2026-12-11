import json
import os
from pathlib import Path
from threading import Lock

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

DB_HOST = os.environ["DB_HOST"]
DB_PORT = os.environ["DB_PORT"]
DB_USER = os.environ["DB_USER"]
DB_PASS = os.environ["DB_PASS"]
DB_NAME = os.environ["DB_NAME"]

DB_URL = f"postgresql+psycopg://{DB_USER}:{DB_PASS}@{DB_HOST}:{DB_PORT}/{DB_NAME}"

WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.getenv("WEB_PORT", "5000"))

# LaBSE дала лучший AP на разметке навыков (research/REPORT.md, B). Меняется через NLP_MODEL.
SEMANTIC_MODEL_NAME = os.getenv("NLP_MODEL", "sentence-transformers/LaBSE")

# Каскад: пара проходит, если её принял первый уровень или косинус не ниже порога.

# Веса старой формулы, нужны только research.
SEMANTIC_WEIGHT = 0.45
TOKEN_SORT_WEIGHT = 0.25
WRATIO_WEIGHT = 0.15
JACCARD_WEIGHT = 0.15

NOISE_PREFIXES = [
    "знание", "знания", "опыт работы с", "опыт работы", "опыт",
    "навыки", "навык", "умение", "владение", "работа с", "работа в",
    "уверенное знание", "глубокое знание", "базовое знание",
    "понимание", "использование", "применение",
]

# Шумовые слова не мешают считать вложенность совпадением.
GENERIC_TOKENS = frozenset(
    {w for p in NOISE_PREFIXES for w in p.split()}
    | {"ооо", "оао", "зао", "пао", "ао", "ип", "нко", "llc", "ltd", "inc", "gmbh", "corp", "co",
       "группа", "компаний", "компания", "group", "company"}
)

# Сколько эталонов на кандидата считать точно.
TOP_K = 10

DIMENSIONS = {
    "skill":           {"label": "Навыки",            "relation_type": "bridge"},
    "employer":        {"label": "Работодатели",      "relation_type": "fact"},
    "schedule":        {"label": "График",            "relation_type": "bridge"},
    "location":        {"label": "Локации",           "relation_type": "bridge"},
    "platform":        {"label": "Площадки",          "relation_type": "fact"},
    "field":           {"label": "Специальности",     "relation_type": "bridge"},
    "currency":        {"label": "Валюты",            "relation_type": "fact"},
    "employment":      {"label": "Занятость",         "relation_type": "bridge"},
    "experience":      {"label": "Опыт работы",       "relation_type": "fact"},
    "grade":           {"label": "Грейды",            "relation_type": "bridge"},
    "language":        {"label": "Языки",             "relation_type": "language_bridge"},
    "language_level":  {"label": "Уровень языка",     "relation_type": "language_level_bridge"},
    "country":         {"label": "Страны",            "relation_type": "country_dim"},
}

THRESHOLDS_PATH = Path(__file__).parent / "thresholds.json"
DEFAULT_THRESHOLD = 0.88
_lock = Lock()


def load_thresholds() -> dict[str, float]:
    if not THRESHOLDS_PATH.exists():
        return {name: DEFAULT_THRESHOLD for name in DIMENSIONS}
    with THRESHOLDS_PATH.open(encoding="utf-8") as f:
        data = json.load(f)
    return {name: float(data.get(name, DEFAULT_THRESHOLD)) for name in DIMENSIONS}


def save_threshold(name: str, value: float):
    if name not in DIMENSIONS:
        raise ValueError(f"Неизвестное измерение: {name}")
    with _lock:
        thresholds = load_thresholds()
        thresholds[name] = round(float(value), 4)
        with THRESHOLDS_PATH.open("w", encoding="utf-8") as f:
            json.dump(thresholds, f, ensure_ascii=False, indent=4)
