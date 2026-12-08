from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "blocklist.yaml"


def load_blocklist(path: Path = DEFAULT_PATH) -> dict[str, str]:
    data = yaml.safe_load(path.read_text()) or {}
    return {e["domain"].lower(): e.get("reason", "blocked") for e in data.get("blocked_domains", [])}


def check_blocked(domain: str, blocklist: dict[str, str]) -> str | None:
    d = domain.lower()
    for blocked, reason in blocklist.items():
        if d == blocked or d.endswith("." + blocked):
            return reason
    return None
