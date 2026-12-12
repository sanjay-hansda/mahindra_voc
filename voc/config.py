"""Loads the Company-owned configuration (catalog, aspects, queries) and env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
DB_PATH = Path(os.environ.get("VOC_DB_PATH", DATA_DIR / "voc.db"))

load_dotenv(ROOT / ".env")


SECRETS_DIR = ROOT / "secrets"  # git-ignored; holds keys.json and any service-account JSON


def _load_keys_file() -> Path | None:
    """Optional JSON file of API keys. Path: VOC_KEYS_FILE, else
    secrets/keys.json. Fills only values that .env leaves empty."""
    import json
    path = Path(os.environ.get("VOC_KEYS_FILE") or SECRETS_DIR / "keys.json").expanduser()
    if not path.is_file():
        return None
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    for k, v in data.items():
        if v not in (None, "") and not os.environ.get(k):
            os.environ[k] = str(v)
    return path


KEYS_FILE = _load_keys_file()

CHANNELS = [
    ("youtube", "YouTube"),
    ("instagram", "Instagram"),
    ("facebook", "Facebook"),
    ("x", "X"),
    ("reddit", "Reddit"),
    ("news", "News / digital publishers"),
    ("teambhp", "Team-BHP"),
    ("forums", "Other owner forums"),
]
# Channels with data coming in: a collector (YouTube, Reddit, News) or, for
# Team-BHP, `python -m voc import-teambhp`. The rest show in the dropdown as
# gaps (BRD §13.1: "the business will not accept a silent hole").
LIVE_CHANNELS = {"youtube", "reddit", "news", "teambhp"}
# Whose voice each channel carries (BRD: the public, not the press).
# "both" = YouTube: creators' videos are press, viewers' comments are public.
CHANNEL_VOICES = {"youtube": ["public", "press"], "reddit": ["public"], "news": ["press"],
                  "teambhp": ["public"], "instagram": ["public"], "facebook": ["public"],
                  "x": ["public"], "forums": ["public"]}
VOICES = [("public", "Public voice"), ("press", "Press & creators")]

SENTIMENTS = ["positive", "negative", "neutral", "mixed"]


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def confidence_floor() -> float:
    try:
        return float(env("VOC_CONFIDENCE_FLOOR", "0.5"))
    except ValueError:
        return 0.5


@dataclass
class Product:
    id: str
    name: str
    business_unit: str
    aliases: list[str]
    parent: str | None = None  # model id for a variant
    children: list[str] = field(default_factory=list)

    @property
    def level(self) -> str:
        return "variant" if self.parent else "model"


@dataclass
class Catalog:
    company_id: str
    company_name: str
    company_aliases: list[str]
    business_units: list[dict]
    products: dict[str, Product]  # models and variants, insertion-ordered

    def models(self) -> list[Product]:
        return [p for p in self.products.values() if p.parent is None]

    def subtree(self, product_id: str) -> set[str]:
        """The product and all its descendants."""
        out = {product_id}
        for c in self.products[product_id].children:
            out |= self.subtree(c)
        return out

    def bu_of(self, product_id: str) -> str:
        p = self.products[product_id]
        while p.parent:
            p = self.products[p.parent]
        return p.business_unit


@dataclass
class Aspect:
    key: str
    label: str
    family: str
    hints: list[str]


def _read(name: str) -> dict:
    with open(CONFIG_DIR / name, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@lru_cache(maxsize=1)
def catalog() -> Catalog:
    raw = _read("catalog.yaml")
    products: dict[str, Product] = {}
    for m in raw.get("models", []):
        products[m["id"]] = Product(m["id"], m["name"], m["business_unit"],
                                    [a.lower() for a in m.get("aliases", [])])
    for v in raw.get("variants", []):
        parent = products[v["parent"]]
        products[v["id"]] = Product(v["id"], v["name"], parent.business_unit,
                                    [a.lower() for a in v.get("aliases", [])],
                                    parent=v["parent"])
        parent.children.append(v["id"])
    c = raw["company"]
    return Catalog(c["id"], c["name"], [a.lower() for a in c.get("aliases", [])],
                   raw.get("business_units", []), products)


@lru_cache(maxsize=1)
def aspects() -> dict[str, Aspect]:
    raw = _read("aspects.yaml")
    out: dict[str, Aspect] = {}
    for family, items in raw["families"].items():
        for key, spec in items.items():
            out[key] = Aspect(key, spec["label"], family,
                              [h.lower() for h in spec.get("hints", [])])
    return out


@lru_cache(maxsize=1)
def queries() -> dict:
    return _read("queries.yaml")
