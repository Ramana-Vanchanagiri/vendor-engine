from dataclasses import dataclass, field
from typing import Protocol

from vendor_engine.schemas import PageResult


@dataclass
class CategoryMatch:
    slug: str
    confidence: float
    evidence: dict = field(default_factory=dict)


class Classifier(Protocol):
    """Interface so an LLM-based classifier can replace/augment the keyword one later."""

    def classify(self, pages: list[PageResult]) -> list[CategoryMatch]: ...
