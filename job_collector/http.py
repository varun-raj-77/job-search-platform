from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional

from .cache import SQLiteCache
from .filters import visible_page_rejection_reason
from .utils import strip_html


@dataclass
class HttpResponse:
    url: str
    status_code: int
    text: str


@dataclass
class LinkInspection:
    reachable: bool
    rejection_reason: str = ""


class HttpRequestError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class HttpClient:
    def __init__(
        self,
        cache: SQLiteCache,
        logger: logging.Logger,
        user_agent: str,
        cache_ttl_seconds: int = 900,
        max_retries: int = 3,
        timeout_seconds: int = 20,
    ):
        self.cache = cache
        self.logger = logger
        self.user_agent = user_agent
        self.cache_ttl_seconds = cache_ttl_seconds
        self.max_retries = max_retries
        self.timeout_seconds = timeout_seconds

    def get_json(
        self,
        url: str,
        params: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        accept_status: Iterable[int] = (200,),
        cache_ttl_seconds: Optional[int] = None,
    ) -> Any:
        response = self.get(url, params, headers, accept_status, cache_ttl_seconds)
        return json.loads(response.text)

    def post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        headers: Optional[Mapping[str, str]] = None,
        accept_status: Iterable[int] = (200,),
        cache_ttl_seconds: Optional[int] = None,
    ) -> Any:
        cache_key = f"POST:{url}:{json.dumps(payload, sort_keys=True, separators=(',', ':'))}"
        accept = set(accept_status)
        ttl = self.cache_ttl_seconds if cache_ttl_seconds is None else cache_ttl_seconds
        cached = self.cache.get_http(cache_key, ttl)
        if cached is not None:
            return json.loads(cached)

        request_headers = {
            "Accept": "application/json, */*;q=0.8",
            "Accept-Encoding": "identity",
            "Content-Type": "application/json",
            "User-Agent": self.user_agent,
        }
        if headers:
            request_headers.update(dict(headers))

        data = json.dumps(payload).encode("utf-8")
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                request = urllib.request.Request(url, data=data, headers=request_headers, method="POST")
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    status_code = int(response.status)
                    body = response.read().decode(response.headers.get_content_charset() or "utf-8", errors="replace")
                    if status_code not in accept:
                        raise HttpRequestError(f"Unexpected status {status_code} for {url}", status_code)
                    self.cache.set_http(cache_key, status_code, body)
                    return json.loads(body)
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code in {404, 410}:
                    raise HttpRequestError(f"HTTP {exc.code} for {url}", exc.code) from exc
                if exc.code not in {408, 425, 429, 500, 502, 503, 504}:
                    raise HttpRequestError(f"HTTP {exc.code} for {url}", exc.code) from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc

            if attempt < self.max_retries:
                sleep_seconds = min(2**attempt, 8)
                self.logger.debug("Retrying POST %s in %ss after %s", url, sleep_seconds, last_error)
                time.sleep(sleep_seconds)

        raise HttpRequestError(f"Failed to POST {url}: {last_error}") from last_error

    def is_reachable(self, url: str) -> bool:
        return self.inspect_link(url).reachable

    def inspect_link(self, url: str) -> LinkInspection:
        try:
            response = self.get(
                url,
                accept_status=(200, 201, 202, 204, 301, 302, 303, 307, 308),
                cache_ttl_seconds=86400,
            )
            page_text = strip_html(response.text[:500_000])
            reason = visible_page_rejection_reason(page_text)
            if reason:
                return LinkInspection(False, reason)
            return LinkInspection(True)
        except HttpRequestError as exc:
            if exc.status_code in {401, 403, 405, 429}:
                self.logger.debug("Treating protected-but-existing link as reachable: %s", url)
                return LinkInspection(True)
            return LinkInspection(False, "link verification")
        except Exception:
            return LinkInspection(False, "link verification")

    def get(
        self,
        url: str,
        params: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        accept_status: Iterable[int] = (200,),
        cache_ttl_seconds: Optional[int] = None,
    ) -> HttpResponse:
        full_url = self._full_url(url, params)
        accept = set(accept_status)
        ttl = self.cache_ttl_seconds if cache_ttl_seconds is None else cache_ttl_seconds
        cached = self.cache.get_http(full_url, ttl)
        if cached is not None:
            return HttpResponse(full_url, 200, cached)

        request_headers = {
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            "Accept-Encoding": "identity",
            "User-Agent": self.user_agent,
        }
        if headers:
            request_headers.update(dict(headers))

        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                request = urllib.request.Request(full_url, headers=request_headers, method="GET")
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    status_code = int(response.status)
                    body = response.read().decode(response.headers.get_content_charset() or "utf-8", errors="replace")
                    if status_code not in accept:
                        raise HttpRequestError(f"Unexpected status {status_code} for {full_url}", status_code)
                    self.cache.set_http(full_url, status_code, body)
                    return HttpResponse(full_url, status_code, body)
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code in {404, 410}:
                    raise HttpRequestError(f"HTTP {exc.code} for {full_url}", exc.code) from exc
                if exc.code not in {408, 425, 429, 500, 502, 503, 504}:
                    raise HttpRequestError(f"HTTP {exc.code} for {full_url}", exc.code) from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last_error = exc

            if attempt < self.max_retries:
                sleep_seconds = min(2**attempt, 8)
                self.logger.debug("Retrying %s in %ss after %s", full_url, sleep_seconds, last_error)
                time.sleep(sleep_seconds)

        raise HttpRequestError(f"Failed to fetch {full_url}: {last_error}") from last_error

    @staticmethod
    def _full_url(url: str, params: Optional[Mapping[str, Any]]) -> str:
        if not params:
            return url
        clean_params = {key: value for key, value in params.items() if value not in (None, "")}
        query = urllib.parse.urlencode(clean_params, doseq=True)
        separator = "&" if "?" in url else "?"
        return f"{url}{separator}{query}"
