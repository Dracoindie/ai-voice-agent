"""Approved knowledge base with fast lexical retrieval (BM25).

Why lexical and not embeddings: the knowledge base is small and curated, BM25 runs
in well under a millisecond with no extra API call or cost, it is deterministic
(easy to regression-test), and it gives a clear "no match" signal, which is what
lets the agent refuse questions the knowledge base doesn't cover instead of
guessing. Hindi and Hinglish words are mapped to English terms first.
"""

from __future__ import annotations

import math
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shared.config import ROOT

DEFAULT_KB_DIR = ROOT / "knowledge_base"

_STOP = set(
    """a an the is are was were be been am do does did doing have has had i me my we our you your he she it its they
    them this that these those of in on at to for from by with about as and or but if then so than too very can could
    would should will shall may might must what which who whom whose when why how any some there here please tell
    know want need like just also get got go going come into out up down over again more most other such only own same
    let us okay ok hi hello yes no sir madam ji hai है हैं क्या का की के में से को मुझे आप कब कितना कितनी और कल आज भी तो hain ka ki ke ko se me mein kya kyaa kab kahan kaise kitna kitne
    kitni aap aapka aapke aapki mujhe mera meri mere hum hamara batao bataiye bataye chahiye tha thi the bhi aur ya to
    ho hota hoti haan han haa achha acha accha theek thik arre arey yaar bhai umm um uh uhh hmm hmmm ah oh
    actually basically sorry thanks thank
    sunrise multispeciality multispecialty""".split()  # the clinic's own name says nothing about the question
)

# Hinglish / Hindi / common variants -> canonical English terms
_SYNONYMS = {
    "timing": "hours", "timings": "hours", "time": "hours", "samay": "hours", "khulta": "open", "khula": "open",
    "band": "closed", "chutti": "holidays", "holiday": "holidays", "sunday": "sundays", "ravivar": "sundays",
    "fee": "fees", "charges": "fees", "charge": "fees", "cost": "fees", "price": "fees", "paisa": "fees",
    "paise": "fees", "rupees": "fees", "consultation": "consultation", "shulk": "fees", "फीस": "fees",
    "pay": "payment", "paying": "payment", "upi": "upi", "gpay": "upi", "paytm": "upi", "phonepe": "upi",
    "card": "cards", "cash": "cash", "address": "address", "location": "address", "where": "address",
    "pata": "address", "kidhar": "address", "located": "address", "directions": "directions",
    "metro": "metro", "parking": "parking", "park": "parking", "gaadi": "parking", "car": "parking",
    "bike": "parking", "wheelchair": "accessibility", "lift": "accessibility", "ramp": "accessibility",
    "number": "contact", "phone": "contact", "call": "contact", "insurance": "insurance", "cashless": "cashless",
    "claim": "insurance", "mediclaim": "insurance", "bima": "insurance", "followup": "follow", "follow": "follow",
    "cancel": "cancellation", "cancelling": "cancellation", "cancellation": "cancellation",
    "reschedule": "rescheduling", "late": "late", "bring": "bring", "documents": "bring", "id": "bring",
    "walk": "walk", "walkin": "walk", "lab": "lab", "test": "tests", "tests": "tests", "blood": "blood",
    "xray": "x-ray", "ecg": "ecg", "report": "reports", "reports": "reports", "fasting": "fasting",
    "khali": "fasting", "pharmacy": "pharmacy", "medical": "pharmacy", "chemist": "pharmacy", "dawai": "pharmacy",
    "medicine": "pharmacy", "medicines": "pharmacy", "vaccine": "vaccinations", "vaccination": "vaccinations",
    "vaccines": "vaccinations", "vaccinated": "vaccinations", "vaccinate": "vaccinations", "teeka": "vaccinations", "tika": "vaccinations", "online": "teleconsultation",
    "video": "teleconsultation", "tele": "teleconsultation", "package": "packages", "checkup": "check-up",
    "emergency": "emergencies", "urgent": "emergencies", "ambulance": "emergencies",
    "heart": "cardiologist", "dil": "cardiologist", "skin": "dermatologist", "twacha": "dermatologist",
    "child": "pediatrician", "children": "pediatrician", "baby": "pediatrician", "bachcha": "pediatrician",
    "bachche": "pediatrician", "bachchon": "pediatrician", "kids": "pediatrician", "bones": "orthopedic",
    "haddi": "orthopedic", "knee": "orthopedic", "ear": "ent", "nose": "ent", "throat": "ent", "kaan": "ent",
    "naak": "ent", "gala": "ent", "women": "gynecologist", "pregnancy": "gynecologist",
    "समय": "hours", "खुलता": "open", "पार्किंग": "parking", "पता": "address", "बीमा": "insurance",
    "दवाई": "pharmacy", "टीका": "vaccinations", "रिपोर्ट": "reports", "जांच": "tests", "टेस्ट": "tests",
    "छुट्टी": "holidays", "रविवार": "sundays", "दिल": "cardiologist", "बच्चों": "pediatrician",
    "त्वचा": "dermatologist", "हड्डी": "orthopedic", "कान": "ent", "नाक": "ent", "गला": "ent",
}

_WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)?|[ऀ-ॿ]+")


def _stem(w: str) -> str:
    if len(w) > 5 and w.endswith("ing"):
        return w[:-3]
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


_NOISE = re.compile(r"\[[^\]]{0,40}\]|\([^)]{0,40}(noise|inaudible|unclear|crosstalk)[^)]{0,40}\)", re.IGNORECASE)


def tokenize(text: str) -> list[str]:
    out = []
    # drop transcript noise markers like "[background traffic]" or "(inaudible)"
    for w in _WORD.findall(_NOISE.sub(" ", text.lower())):
        if w in _STOP:
            continue
        w = _SYNONYMS.get(w, w)
        out.append(_stem(w))
    return out


@dataclass
class Passage:
    id: str          # "<doc-id>#<n>"
    doc_id: str
    title: str       # section heading
    text: str
    source: str      # file path relative to the KB dir
    tokens: list[str] = field(default_factory=list)


@dataclass
class Hit:
    passage: Passage
    score: float
    coverage: float  # IDF-weighted share of the query's terms found in the passage

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.passage.id,
            "title": self.passage.title,
            "text": self.passage.text,
            "source": self.passage.source,
            "score": round(self.score, 2),
            "coverage": round(self.coverage, 2),
        }


def parse_markdown(text: str, source: str) -> list[Passage]:
    doc_id, doc_title = Path(source).stem, Path(source).stem
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].strip().splitlines():
                k, _, v = line.partition(":")
                if k.strip() == "id":
                    doc_id = v.strip()
                elif k.strip() == "title":
                    doc_title = v.strip()
            body = text[end + 4:]
    passages = []
    for i, block in enumerate(re.split(r"(?m)^##\s+", body)):
        block = block.strip()
        if not block:
            continue
        heading, _, content = block.partition("\n")
        content = " ".join(content.split())
        if not content:
            continue
        p = Passage(id=f"{doc_id}#{i}", doc_id=doc_id, title=heading.strip(), text=content, source=source)
        # the heading counts twice: it is the best summary of the passage
        p.tokens = tokenize(f"{doc_title} {p.title} {p.title} {content}")
        passages.append(p)
    return passages


class KnowledgeBase:
    """BM25 index over the markdown files of one directory (recursively)."""

    K1, B = 1.4, 0.75
    MIN_SCORE = 3.0      # below this the best passage is not a real answer
    MIN_COVERAGE = 0.5   # at least half of the question's key terms must appear

    def __init__(self, directory: str | Path = DEFAULT_KB_DIR, extra: list[tuple[str, str]] | None = None) -> None:
        self.directory = Path(directory)
        self._lock = threading.Lock()
        self._extra = extra or []
        self.version = ""
        self.reload()

    def _fingerprint(self) -> str:
        files = sorted(self.directory.rglob("*.md")) if self.directory.exists() else []
        return "|".join(f"{f.name}:{f.stat().st_mtime_ns}:{f.stat().st_size}" for f in files)

    def reload_if_changed(self) -> bool:
        if self._fingerprint() != self.version:
            self.reload()
            return True
        return False

    def reload(self) -> None:
        passages: list[Passage] = []
        if self.directory.exists():
            for f in sorted(self.directory.rglob("*.md")):
                if f.name.lower().startswith("readme"):
                    continue
                passages.extend(parse_markdown(f.read_text(encoding="utf-8"), str(f.relative_to(self.directory))))
        for source, text in self._extra:
            passages.extend(parse_markdown(text, source))
        df: Counter[str] = Counter()
        for p in passages:
            df.update(set(p.tokens))
        n = max(1, len(passages))
        with self._lock:
            self.passages = passages
            self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}
            self.avgdl = sum(len(p.tokens) for p in passages) / n
            self.tf = [Counter(p.tokens) for p in passages]
            self.version = self._fingerprint()

    def search(self, query: str, k: int = 3) -> list[Hit]:
        q = list(dict.fromkeys(tokenize(query)))
        if not q:
            return []
        hits = []
        with self._lock:
            # coverage is IDF-weighted: a rare or unknown word in the question ("MRI",
            # "covid") that no passage contains counts heavily against a match
            max_idf = max(self.idf.values(), default=1.0)
            total_w = sum(self.idf.get(t, max_idf) for t in q)
            for p, tf in zip(self.passages, self.tf):
                score = 0.0
                matched_w = 0.0
                dl = len(p.tokens)
                for t in q:
                    f = tf.get(t, 0)
                    if not f:
                        continue
                    idf = self.idf.get(t, 0.0)
                    matched_w += idf
                    score += idf * f * (self.K1 + 1) / (f + self.K1 * (1 - self.B + self.B * dl / self.avgdl))
                if score > 0:
                    hits.append(Hit(p, score, matched_w / total_w if total_w else 0.0))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]

    def answer(self, query: str, k: int = 3) -> dict[str, Any]:
        """Search and decide whether the knowledge base actually covers the question."""
        hits = self.search(query, k)
        good = [h for h in hits if h.score >= self.MIN_SCORE and h.coverage >= self.MIN_COVERAGE]
        return {
            "found": bool(good),
            "results": [h.as_dict() for h in good],
            "best_score": round(hits[0].score, 2) if hits else 0.0,
        }


_default: KnowledgeBase | None = None


def get_kb() -> KnowledgeBase:
    global _default
    if _default is None:
        import os

        _default = KnowledgeBase(os.getenv("KB_DIR") or DEFAULT_KB_DIR)
    else:
        _default.reload_if_changed()
    return _default
