"""Minimal Google Places API (New) client. Two calls only, each with the narrowest field mask:
  * Text Search, IDs only      -> places.id, nextPageToken   (the cheap/ID-only SKU)
  * Place Details, website only -> websiteUri                 (one paid-tier SKU)
The API key goes in a header (never the URL) and never appears in log lines or exception messages."""
import re

import httpx

BASE = "https://places.googleapis.com/v1"
SEARCH_MASK = "places.id,nextPageToken"
DETAILS_MASK = "websiteUri"
_PLACE_ID = re.compile(r"^[A-Za-z0-9_-]{10,300}$")  # validated before use in a URL path (poisoned-response guard)


class PlacesError(Exception):
    """Transient/other failure. Messages never contain the API key."""


class PlacesAuthError(PlacesError):
    """401/403: bad key, API not enabled, or billing off. Stop the whole run."""


class PlacesRateLimited(PlacesError):
    """429: stop the run and try again tomorrow."""


class PlacesNotFound(PlacesError):
    """404: the place no longer exists (place IDs can go stale)."""


class PlacesClient:
    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None, timeout: float = 15.0):
        if not api_key:
            raise PlacesAuthError("GOOGLE_PLACES_API_KEY is not set")
        self._client = httpx.Client(headers={"X-Goog-Api-Key": api_key, "Content-Type": "application/json"},
                                    timeout=timeout, transport=transport)

    def close(self) -> None:
        self._client.close()

    def _send(self, method: str, url: str, mask: str, **kw) -> dict:
        try:
            r = self._client.request(method, url, headers={"X-Goog-FieldMask": mask}, **kw)
        except httpx.HTTPError as e:
            raise PlacesError(f"network error: {type(e).__name__}") from None  # no request details -> no key leak
        if r.status_code in (401, 403):
            raise PlacesAuthError(f"HTTP {r.status_code}: check API key, Places API (New) enabled, billing")
        if r.status_code == 429:
            raise PlacesRateLimited("HTTP 429")
        if r.status_code == 404:
            raise PlacesNotFound("HTTP 404")
        if r.status_code >= 400:
            raise PlacesError(f"HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise PlacesError("non-JSON response") from None

    def search_ids(self, query: str, page_token: str | None = None, page_size: int = 20,
                   region: str = "IN") -> tuple[list[str], str | None]:
        body: dict = {"textQuery": query, "pageSize": page_size, "regionCode": region}
        if page_token:
            body["pageToken"] = page_token
        data = self._send("POST", f"{BASE}/places:searchText", SEARCH_MASK, json=body)
        ids = [p["id"] for p in data.get("places", []) if isinstance(p, dict) and _PLACE_ID.match(str(p.get("id", "")))]
        token = data.get("nextPageToken")
        return ids, token if isinstance(token, str) and token else None

    def website_for(self, place_id: str) -> str | None:
        if not _PLACE_ID.match(place_id):
            raise PlacesError("invalid place id")
        data = self._send("GET", f"{BASE}/places/{place_id}", DETAILS_MASK)
        uri = data.get("websiteUri")
        return uri.strip() if isinstance(uri, str) and uri.strip() else None
