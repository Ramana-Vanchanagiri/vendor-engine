"""Optional LLM classifier hook. NOT enabled by default and no provider is wired in: the integrator supplies
`complete(prompt) -> str`. Safeguards: only titles/headings/meta text are sent (never contacts), output is validated
JSON restricted to known slugs, every label needs a quote that really appears in the page text, and confidence is
capped below strong keyword evidence."""
import json
import re
from typing import Callable

from vendor_engine.categorize.base import CategoryMatch, Classifier
from vendor_engine.categorize.keyword import KeywordCategorizer
from vendor_engine.schemas import PageResult
from vendor_engine.storage.seed import load_category_config


def _page_text(pages: list[PageResult], max_chars: int = 3000) -> str:
    parts: list[str] = []
    for pg in pages:
        sg = pg.signals
        if sg is None:
            continue
        parts += [sg.title, sg.meta_description, *sg.headings[:15]]
    seen, out = set(), []
    for t in parts:
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return "\n".join(out)[:max_chars]


class LLMClassifier:
    def __init__(self, complete: Callable[[str], str], entries: list[dict] | None = None,
                 max_confidence: float = 0.7, min_confidence: float = 0.3):
        entries = entries if entries is not None else load_category_config()
        self.complete, self.max_conf, self.min_conf = complete, max_confidence, min_confidence
        self.allowed = {e["slug"]: e["name"] for e in entries if e.get("keywords")}  # leaf categories only

    def _prompt(self, text: str) -> str:
        cats = "\n".join(f"- {slug}: {name}" for slug, name in self.allowed.items())
        return ("Classify this business website text into the allowed categories. Only use categories the text "
                "clearly supports; return [] if unsure. Reply with JSON only: "
                '{"categories":[{"slug":"...","confidence":0-1,"evidence_quote":"exact text copied from below"}]}\n'
                f"Allowed categories:\n{cats}\n\nTEXT:\n{text}")

    def classify(self, pages: list[PageResult]) -> list[CategoryMatch]:
        text = _page_text(pages)
        if not text:
            return []
        try:
            raw = self.complete(self._prompt(text))
            m = re.search(r"\{.*\}", raw, re.S)
            items = json.loads(m.group(0)).get("categories", []) if m else []
        except Exception:  # noqa: BLE001 - provider/parse failures degrade to "no LLM opinion"
            return []
        low, out = text.lower(), {}
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            slug, quote = it.get("slug"), str(it.get("evidence_quote", "")).strip()
            try:
                conf = float(it.get("confidence"))
            except (TypeError, ValueError):
                continue
            if slug not in self.allowed or len(quote) < 3 or quote.lower() not in low:
                continue  # unknown label, or evidence not actually in the page text -> discard
            conf = round(min(max(conf, 0.0), self.max_conf), 3)
            if conf >= self.min_conf and (slug not in out or conf > out[slug].confidence):
                out[slug] = CategoryMatch(slug, conf, {"method": "llm", "quote": quote})
        return sorted(out.values(), key=lambda m: -m.confidence)


class CombinedClassifier:
    """Deterministic keywords first; the LLM is consulted only if keywords found nothing (or always=True).
    Union by slug, keeping the higher confidence."""

    def __init__(self, keyword: Classifier | None = None, llm: Classifier | None = None, always: bool = False):
        self.keyword, self.llm, self.always = keyword or KeywordCategorizer(), llm, always

    def classify(self, pages: list[PageResult]) -> list[CategoryMatch]:
        base = self.keyword.classify(pages)
        if self.llm is None or (base and not self.always):
            return base
        merged = {m.slug: m for m in base}
        for m in self.llm.classify(pages):
            if m.slug not in merged or m.confidence > merged[m.slug].confidence:
                merged[m.slug] = m
        return sorted(merged.values(), key=lambda m: -m.confidence)
