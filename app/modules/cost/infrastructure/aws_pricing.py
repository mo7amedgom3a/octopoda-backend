"""AWS Price List bulk API client (public, unauthenticated): ``PriceListSource`` over httpx.

    GET /offers/v1.0/aws/index.json                          → every offer + its region index URL
    GET /offers/v1.0/aws/{offer}/current/region_index.json   → current version URL per region
    GET /offers/v1.0/aws/{offer}/{version}/{region}/index.csv → 5 metadata lines, header, rows

Files are streamed line by line and never held in memory (AmazonEC2 for one region is ~300 MB).
Only ``OnDemand`` rows are parsed; a cheap substring test skips the rest before CSV decoding.
"""

import csv
from collections.abc import AsyncIterator
from types import TracebackType
from typing import Any, Self

import httpx

from app.modules.cost.ports.outbound import OfferFile

_GLOBAL_INDEX = "/offers/v1.0/aws/index.json"
_TIMEOUT = httpx.Timeout(30.0, read=300.0)
_ON_DEMAND = '"OnDemand"'
_VERSION_SEGMENT = 4  # offers/v1.0/aws/{offer}/{version}/...


class AwsPriceListClient:
    def __init__(self, base_url: str, *, client: httpx.AsyncClient | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._http = client or httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=True)
        self._owns_client = client is None
        self._indexes: dict[str, dict[str, Any]] = {}
        self._offers: dict[str, Any] | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    async def _offer_index(self) -> dict[str, Any]:
        """The global offer index: the only place the offer's region-index URL is published."""
        if self._offers is None:
            response = await self._http.get(self._base + _GLOBAL_INDEX)
            response.raise_for_status()
            self._offers = response.json().get("offers") or {}
        return self._offers

    async def _region_index(self, offer: str) -> dict[str, Any]:
        if offer not in self._indexes:
            entry = (await self._offer_index()).get(offer)
            url = entry.get("currentRegionIndexUrl") if entry else None
            if not url:
                return {}
            response = await self._http.get(self._base + url)
            response.raise_for_status()
            self._indexes[offer] = response.json()
        return self._indexes[offer]

    async def locate(self, offer: str, region: str) -> OfferFile | None:
        index = await self._region_index(offer)
        entry = (index.get("regions") or {}).get(region)
        if not entry:
            return None
        json_url: str = entry["currentVersionUrl"]  # /offers/v1.0/aws/{offer}/{version}/{region}/index.json
        parts = json_url.strip("/").split("/")
        version = (
            parts[_VERSION_SEGMENT] if len(parts) > _VERSION_SEGMENT else index.get("publicationDate", "")
        )
        return OfferFile(
            offer=offer,
            region=region,
            version=version,
            url=self._base + json_url.removesuffix(".json") + ".csv",
            published_at=index.get("publicationDate"),
        )

    async def rows(self, file: OfferFile) -> AsyncIterator[dict[str, str]]:
        async with self._http.stream("GET", file.url) as response:
            response.raise_for_status()
            header: list[str] | None = None
            async for line in response.aiter_lines():
                if header is None:
                    if line.startswith('"SKU"'):
                        header = next(csv.reader([line]))
                    continue
                if _ON_DEMAND not in line:
                    continue
                values = next(csv.reader([line]))
                if len(values) == len(header):  # a field with an embedded newline is skipped
                    yield dict(zip(header, values, strict=True))
