"""Pure duplicate scoring. Nothing here merges anything; it only proposes pairs for human review."""
import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz

THRESHOLD = 0.5
_ADDR_STOP = {"hyderabad", "secunderabad", "telangana", "india", "road", "street", "near", "opp", "opposite",
              "shop", "plot", "floor", "main", "the", "and", "no"}


@dataclass
class VendorProfile:
    id: int
    name_normalized: str | None = None
    domain: str | None = None
    phones: set[str] = field(default_factory=set)
    postal_code: str | None = None
    address_tokens: set[str] = field(default_factory=set)


def address_tokens(addresses: list[str]) -> set[str]:
    toks = set()
    for a in addresses:
        toks |= {t for t in re.findall(r"[a-z0-9]+", a.lower()) if len(t) >= 3 and t not in _ADDR_STOP}
    return toks


def score_pair(a: VendorProfile, b: VendorProfile) -> tuple[float, dict]:
    shared_phones = sorted(a.phones & b.phones)
    shared_domain = bool(a.domain and a.domain == b.domain)
    name_sim = (fuzz.token_sort_ratio(a.name_normalized, b.name_normalized) / 100
                if a.name_normalized and b.name_normalized else 0.0)
    union = a.address_tokens | b.address_tokens
    addr = len(a.address_tokens & b.address_tokens) / len(union) if union else 0.0
    score = 0.0
    score += 0.5 if shared_phones else 0.0
    score += 0.5 if shared_domain else 0.0
    score += 0.5 * name_sim if name_sim >= 0.8 else 0.0
    score += 0.3 * addr
    notes = []
    if shared_phones and name_sim < 0.5:
        notes.append("shared phone but different names (head office/branch or unrelated?)")
    if name_sim >= 0.95 and addr == 0 and a.postal_code and b.postal_code and a.postal_code != b.postal_code:
        notes.append("same name, different postal code: possibly separate branches")
    return min(1.0, round(score, 3)), {
        "shared_phones": shared_phones, "shared_domain": shared_domain, "name_similarity": round(name_sim, 3),
        "address_overlap": round(addr, 3), "same_postal_code": bool(a.postal_code and a.postal_code == b.postal_code),
        "notes": notes}
