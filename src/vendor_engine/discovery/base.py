from typing import Iterable, Protocol


class DiscoverySource(Protocol):
    """Anything that yields candidate vendor website URLs. Future: Places API, permitted search APIs."""

    def urls(self) -> Iterable[str]: ...


class ManualSource:
    def __init__(self, urls: Iterable[str]):
        self._urls = list(urls)

    def urls(self) -> Iterable[str]:
        return self._urls
