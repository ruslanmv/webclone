"""Polite HTTP client for wiki hosts: robots, pacing, retries, size limits."""

from __future__ import annotations

import asyncio
import json
import os
import random
import socket
import time
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from aiohttp.resolver import ThreadedResolver

from webclone import __version__
from webclone.kb.robots import RobotsPolicy
from webclone.utils.security import is_private_or_special_host, validate_safe_http_url

MAX_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_RETRIES = 5
MAX_RETRY_WAIT = 120.0
_REDIRECTS = {301, 302, 303, 307, 308}


class WikiError(RuntimeError):
    """A wiki could not be read."""


class RobotsDisallowedError(WikiError):
    """robots.txt does not permit the request."""


def default_user_agent() -> str:
    """Return the configured user agent.

    Set ``WEBCLONE_KB_USER_AGENT`` to add a contact, as wiki operators ask.
    """
    return os.environ.get("WEBCLONE_KB_USER_AGENT") or f"webclone-kb/{__version__}"


class _PublicResolver(AbstractResolver):
    """Refuse host names that resolve to private or loopback addresses."""

    def __init__(self) -> None:
        self._inner = ThreadedResolver()

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        results = await self._inner.resolve(host, port, family)
        if any(is_private_or_special_host(result["host"]) for result in results):
            raise OSError(f"{host} resolves to a non-public address")
        return results

    async def close(self) -> None:
        await self._inner.close()


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


class PoliteClient:
    """GET-only client that honours robots.txt and spaces out request starts."""

    def __init__(
        self,
        *,
        delay: float = 0.2,
        user_agent: str | None = None,
        allow_private_networks: bool = False,
    ) -> None:
        """Create a client; ``delay`` is the minimum gap between requests in seconds."""
        self.delay = delay
        self.user_agent = user_agent or default_user_agent()
        self.requests = 0
        self._allow_private = allow_private_networks
        self._robots: dict[str, RobotsPolicy] = {}
        self._session: aiohttp.ClientSession | None = None
        self._pace = asyncio.Lock()
        self._next_start = 0.0

    async def __aenter__(self) -> PoliteClient:
        """Open the HTTP session."""
        resolver = None if self._allow_private else _PublicResolver()
        self._session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(resolver=resolver, limit_per_host=4),
            headers={"User-Agent": self.user_agent},
            timeout=aiohttp.ClientTimeout(total=90, connect=20),
        )
        return self

    async def __aexit__(self, *_exc: object) -> None:
        """Close the HTTP session."""
        if self._session:
            await self._session.close()

    async def robots(self, url: str) -> RobotsPolicy:
        """Return the (cached) robots policy for the origin of ``url``."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            status, body, _ = await self._request(f"{origin}/robots.txt", check_robots=False)
            if status >= 500:
                raise WikiError(f"robots.txt of {origin} is unavailable (HTTP {status})")
            text = body.decode("utf-8", "replace") if status == 200 else ""
            policy = RobotsPolicy(text, self.user_agent)
            self._robots[origin] = policy
            self.delay = max(self.delay, policy.crawl_delay)
        return self._robots[origin]

    async def get(self, url: str) -> tuple[int, bytes, str]:
        """GET ``url`` and return status, body and final URL."""
        return await self._request(url, check_robots=True)

    async def get_json(self, url: str, params: dict[str, str]) -> dict[str, Any]:
        """GET a MediaWiki API query, retrying while the server reports lag."""
        full = f"{url}?{urlencode(params)}"
        for attempt in range(MAX_RETRIES):
            status, body, _ = await self.get(full)
            if status != 200:
                raise WikiError(f"HTTP {status} from {url}")
            try:
                data = json.loads(body)
            except ValueError as exc:
                raise WikiError(f"{url} did not return JSON") from exc
            if not isinstance(data, dict):
                raise WikiError(f"{url} returned unexpected JSON")
            error = data.get("error")
            if not error:
                return data
            if error.get("code") not in {"maxlag", "ratelimited", "readonly"}:
                raise WikiError(f"{url}: {error.get('info', error)}")
            await asyncio.sleep(min(5.0 * 2**attempt, MAX_RETRY_WAIT))
        raise WikiError(f"{url} stayed overloaded; try again later")

    async def _wait_turn(self) -> None:
        async with self._pace:
            wait = self._next_start - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_start = time.monotonic() + self.delay

    async def _request(self, url: str, *, check_robots: bool) -> tuple[int, bytes, str]:
        assert self._session is not None, "use PoliteClient as an async context manager"  # nosec
        redirects = attempt = 0
        while True:
            validate_safe_http_url(url, allow_private_networks=self._allow_private)
            if check_robots and not (await self.robots(url)).allows(url):
                raise RobotsDisallowedError(f"robots.txt disallows {url.split('?')[0]}")
            await self._wait_turn()
            self.requests += 1
            retry_wait: float | None = None
            try:
                async with self._session.get(url, allow_redirects=False) as response:
                    status = response.status
                    location = response.headers.get("Location")
                    if status in _REDIRECTS and location:
                        redirects += 1
                        if redirects > 5:
                            raise WikiError(f"too many redirects at {url}")
                        url = urljoin(url, location)
                        continue
                    if status in {429, 502, 503, 504}:
                        retry_wait = _retry_after(response.headers.get("Retry-After"))
                    else:
                        body = bytearray()
                        async for block in response.content.iter_chunked(1 << 16):
                            body += block
                            if len(body) > MAX_RESPONSE_BYTES:
                                raise WikiError(f"response from {url} is too large")
                        return status, bytes(body), url
                failure = f"HTTP {status}"
            except (TimeoutError, aiohttp.ClientError) as exc:
                failure = str(exc) or type(exc).__name__
            attempt += 1
            if attempt >= MAX_RETRIES or (retry_wait or 0) > MAX_RETRY_WAIT:
                raise WikiError(f"{url.split('?')[0]} failed: {failure}")
            backoff = 2.0**attempt + random.random()  # nosec B311 - jitter only
            await asyncio.sleep(retry_wait if retry_wait is not None else backoff)
