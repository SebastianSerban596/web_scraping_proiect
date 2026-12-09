from __future__ import annotations

import gzip
import http.cookiejar
import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from typing import Any, Optional

try:
    import httpx as _httpx  # type: ignore
except ImportError:
    _httpx = None

try:
    import requests as _requests  # type: ignore
except ImportError:
    _requests = None


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Standard indicators of anti-bot / CAPTCHA gates.
# Note: We strictly detect and report blocks rather than attempting to bypass or solve CAPTCHAs.
_CHALLENGE_MARKERS = (
    "cf-challenge",
    "cf-turnstile",
    "challenges.cloudflare.com",
    "just a moment...",
    "verify you are human",
    "verificam daca esti om",
    "validare trafic",
    "g-recaptcha",
    "hcaptcha",
    "_incapsula_resource",
    "datadome",
    "captcha-delivery.com",
)


@dataclass
class HttpResponse:
    url: str
    status_code: int
    text: str
    headers: dict[str, str]
    is_blocked: bool = False
    block_reason: Optional[str] = None

    def json(self) -> Any:
        return json.loads(self.text)


class PoliteHttpClient:
    """
    Rate-limited HTTP client preferring `httpx` with HTTP/2 (`h2`) when installed,
    falling back to `requests` or Python stdlib `urllib`.
    Includes automatic IPv4 fallback on dual-stack read/connect timeouts and detects
    CAPTCHA / WAF blocks cleanly without attempting to bypass them.
    """

    def __init__(
        self,
        delay_seconds: float = 2.0,
        jitter_seconds: float = 0.6,
        timeout_seconds: float = 15.0,
        proxy_url: Optional[str] = None,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.delay_seconds = max(0.0, delay_seconds)
        self.jitter_seconds = max(0.0, jitter_seconds)
        self.timeout_seconds = timeout_seconds
        self.proxy_url = proxy_url
        self.user_agent = user_agent

        self._domain_locks: dict[str, threading.Lock] = {}
        self._last_request_at: dict[str, float] = {}
        self._global_lock = threading.Lock()

        self._httpx_client: Any = None
        self._httpx_ipv4_client: Any = None
        self._http2_enabled: bool = False
        self._session: Any = None
        self._opener: Any = None
        self.backend_name: str = "urllib (HTTP/1.1)"

        if _httpx is not None:
            self._init_httpx(proxy_url)
        elif _requests is not None:
            self._session = _requests.Session()
            if proxy_url:
                self._session.proxies.update({"http": proxy_url, "https": proxy_url})
            self.backend_name = "requests (HTTP/1.1)"
        else:
            jar = http.cookiejar.CookieJar()
            handlers: list[Any] = [urllib.request.HTTPCookieProcessor(jar)]
            if proxy_url:
                handlers.append(
                    urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
                )
            self._opener = urllib.request.build_opener(*handlers)

    def _init_httpx(self, proxy_url: Optional[str]) -> None:
        assert _httpx is not None
        timeout_cfg = _httpx.Timeout(self.timeout_seconds, connect=min(8.0, self.timeout_seconds))
        for use_h2 in (True, False):
            try:
                client_kwargs: dict[str, Any] = {
                    "http2": use_h2,
                    "follow_redirects": True,
                    "timeout": timeout_cfg,
                }
                if proxy_url:
                    client_kwargs["proxy"] = proxy_url
                self._httpx_client = _httpx.Client(**client_kwargs)

                # Separate IPv4-bound client in case dual-stack IPv6 hangs on Akamai edge
                if not proxy_url:
                    ipv4_transport = _httpx.HTTPTransport(local_address="0.0.0.0", http2=use_h2)
                    self._httpx_ipv4_client = _httpx.Client(
                        http2=use_h2,
                        follow_redirects=True,
                        timeout=timeout_cfg,
                        transport=ipv4_transport,
                    )

                self._http2_enabled = use_h2
                self.backend_name = "httpx (HTTP/2)" if use_h2 else "httpx (HTTP/1.1)"
                return
            except Exception:
                # `ImportError` is raised by httpx when `h2` package isn't installed yet
                continue

    @property
    def supports_http2(self) -> bool:
        return self._http2_enabled

    def _wait_for_domain_slot(self, url: str) -> tuple[str, threading.Lock]:
        domain = urllib.parse.urlparse(url).netloc.lower()
        with self._global_lock:
            lock = self._domain_locks.setdefault(domain, threading.Lock())

        lock.acquire()
        last_ts = self._last_request_at.get(domain)
        if last_ts is not None and self.delay_seconds > 0:
            target_gap = self.delay_seconds + random.uniform(0.0, self.jitter_seconds)
            elapsed = time.monotonic() - last_ts
            if elapsed < target_gap:
                time.sleep(target_gap - elapsed)
        return domain, lock

    def get(
        self,
        url: str,
        extra_headers: Optional[dict[str, str]] = None,
        expect_json: bool = False,
        timeout_seconds: Optional[float] = None,
    ) -> HttpResponse:
        domain, lock = self._wait_for_domain_slot(url)
        effective_timeout = timeout_seconds if timeout_seconds is not None else self.timeout_seconds
        try:
            headers: dict[str, str] = {
                "User-Agent": self.user_agent,
                "Accept": (
                    "application/json, text/plain, */*"
                    if expect_json
                    else "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"
                ),
                "Accept-Language": "ro-RO,ro;q=0.9,en-US;q=0.8,en;q=0.7",
                "Accept-Encoding": "gzip, deflate",
            }
            if expect_json:
                headers["Sec-Fetch-Dest"] = "empty"
                headers["Sec-Fetch-Mode"] = "cors"
                headers["Sec-Fetch-Site"] = "same-site"
            else:
                headers["Upgrade-Insecure-Requests"] = "1"
                headers["Sec-Fetch-Dest"] = "document"
                headers["Sec-Fetch-Mode"] = "navigate"
                headers["Sec-Fetch-Site"] = "same-origin"
                headers["Sec-Fetch-User"] = "?1"

            # Note: RFC 9113 forbids `Connection: keep-alive` in HTTP/2 frames
            if not self._http2_enabled:
                headers["Connection"] = "keep-alive"

            if extra_headers:
                headers.update(extra_headers)

            if self._httpx_client is not None:
                resp = self._get_via_httpx(url, headers, effective_timeout)
            elif self._session is not None:
                resp = self._get_via_requests(url, headers, effective_timeout)
            else:
                resp = self._get_via_urllib(url, headers, effective_timeout)

            self._classify_block(resp, expect_json=expect_json)
            return resp
        finally:
            self._last_request_at[domain] = time.monotonic()
            lock.release()

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        extra_headers: Optional[dict[str, str]] = None,
        timeout_seconds: Optional[float] = None,
    ) -> HttpResponse:
        domain, lock = self._wait_for_domain_slot(url)
        effective_timeout = timeout_seconds if timeout_seconds is not None else self.timeout_seconds
        try:
            headers: dict[str, str] = {
                "User-Agent": self.user_agent,
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Accept-Language": "ro-RO,ro;q=0.9,en-US;q=0.8,en;q=0.7",
                "Accept-Encoding": "gzip, deflate",
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "cross-site",
            }
            if not self._http2_enabled:
                headers["Connection"] = "keep-alive"
            if extra_headers:
                headers.update(extra_headers)

            body_bytes = json.dumps(payload).encode("utf-8")

            if self._httpx_client is not None:
                resp = self._post_via_httpx(url, body_bytes, headers, effective_timeout)
            elif self._session is not None:
                resp = self._post_via_requests(url, body_bytes, headers, effective_timeout)
            else:
                resp = self._post_via_urllib(url, body_bytes, headers, effective_timeout)

            self._classify_block(resp, expect_json=True)
            return resp
        finally:
            self._last_request_at[domain] = time.monotonic()
            lock.release()

    def _post_via_httpx(
        self, url: str, body_bytes: bytes, headers: dict[str, str], timeout_s: float
    ) -> HttpResponse:
        assert _httpx is not None
        req_timeout = _httpx.Timeout(timeout_s, connect=min(6.0, timeout_s))
        try:
            r = self._httpx_client.post(url, content=body_bytes, headers=headers, timeout=req_timeout)
        except (_httpx.TimeoutException, _httpx.NetworkError):
            if self._httpx_ipv4_client is None:
                raise
            r = self._httpx_ipv4_client.post(url, content=body_bytes, headers=headers, timeout=req_timeout)

        return HttpResponse(
            url=str(r.url),
            status_code=int(r.status_code),
            text=r.text,
            headers={k.lower(): v for k, v in r.headers.items()},
        )

    def _post_via_requests(
        self, url: str, body_bytes: bytes, headers: dict[str, str], timeout_s: float
    ) -> HttpResponse:
        assert self._session is not None
        r = self._session.post(
            url,
            data=body_bytes,
            headers=headers,
            timeout=(min(6.0, timeout_s), timeout_s),
            allow_redirects=True,
        )
        return HttpResponse(
            url=str(r.url),
            status_code=int(r.status_code),
            text=r.text,
            headers={k.lower(): v for k, v in r.headers.items()},
        )

    def _post_via_urllib(
        self, url: str, body_bytes: bytes, headers: dict[str, str], timeout_s: float
    ) -> HttpResponse:
        assert self._opener is not None
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
        try:
            with self._opener.open(req, timeout=timeout_s) as resp:
                raw_bytes = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                text = _decode_body(raw_bytes, resp_headers)
                return HttpResponse(
                    url=resp.geturl(),
                    status_code=int(resp.status),
                    text=text,
                    headers=resp_headers,
                )
        except urllib.error.HTTPError as exc:
            raw_bytes = exc.read() if exc.fp else b""
            resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            text = _decode_body(raw_bytes, resp_headers)
            return HttpResponse(
                url=exc.geturl() or url,
                status_code=int(exc.code),
                text=text,
                headers=resp_headers,
            )

    def _get_via_httpx(
        self, url: str, headers: dict[str, str], timeout_s: float
    ) -> HttpResponse:
        assert _httpx is not None
        req_timeout = _httpx.Timeout(timeout_s, connect=min(6.0, timeout_s))
        try:
            r = self._httpx_client.get(url, headers=headers, timeout=req_timeout)
        except (_httpx.TimeoutException, _httpx.NetworkError):
            # Retry once over explicit IPv4 if dual-stack IPv6 stalled or reset
            if self._httpx_ipv4_client is None:
                raise
            # Copy any cookies collected on primary client
            for cookie_name, cookie_val in self._httpx_client.cookies.items():
                self._httpx_ipv4_client.cookies.set(cookie_name, cookie_val)
            r = self._httpx_ipv4_client.get(url, headers=headers, timeout=req_timeout)

        return HttpResponse(
            url=str(r.url),
            status_code=int(r.status_code),
            text=r.text,
            headers={k.lower(): v for k, v in r.headers.items()},
        )

    def _get_via_requests(
        self, url: str, headers: dict[str, str], timeout_s: float
    ) -> HttpResponse:
        assert self._session is not None
        r = self._session.get(
            url,
            headers=headers,
            timeout=(min(6.0, timeout_s), timeout_s),
            allow_redirects=True,
        )
        return HttpResponse(
            url=str(r.url),
            status_code=int(r.status_code),
            text=r.text,
            headers={k.lower(): v for k, v in r.headers.items()},
        )

    def _get_via_urllib(
        self, url: str, headers: dict[str, str], timeout_s: float
    ) -> HttpResponse:
        assert self._opener is not None
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with self._opener.open(req, timeout=timeout_s) as resp:
                raw_bytes = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                text = _decode_body(raw_bytes, resp_headers)
                return HttpResponse(
                    url=resp.geturl(),
                    status_code=int(resp.status),
                    text=text,
                    headers=resp_headers,
                )
        except urllib.error.HTTPError as exc:
            raw_bytes = exc.read() if exc.fp else b""
            resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            text = _decode_body(raw_bytes, resp_headers)
            return HttpResponse(
                url=exc.geturl() or url,
                status_code=int(exc.code),
                text=text,
                headers=resp_headers,
            )

    @staticmethod
    def _classify_block(resp: HttpResponse, expect_json: bool = False) -> None:
        if resp.status_code in (403, 429, 503):
            resp.is_blocked = True
            resp.block_reason = f"HTTP {resp.status_code} access/rate-limit restriction"
            return

        lower_url = resp.url.lower()
        if "captcha" in lower_url or "challenge" in lower_url:
            resp.is_blocked = True
            resp.block_reason = f"Redirected to CAPTCHA/challenge URL ({resp.url})"
            return

        if not expect_json and len(resp.text) < 120_000:
            snippet = resp.text[:40_000].lower()
            # Only mark as blocked if challenge markers appear without actual product listings
            for marker in _CHALLENGE_MARKERS:
                if (
                    marker in snippet
                    and "product-new-price" not in snippet
                    and "nice_product_container" not in snippet
                ):
                    resp.is_blocked = True
                    resp.block_reason = f"Anti-bot/CAPTCHA gate detected ({marker})"
                    return


def _decode_body(raw_bytes: bytes, headers: dict[str, str]) -> str:
    encoding = headers.get("content-encoding", "").lower()
    data = raw_bytes
    try:
        if "gzip" in encoding:
            data = gzip.decompress(raw_bytes)
        elif "deflate" in encoding:
            data = zlib.decompress(raw_bytes)
    except Exception:
        data = raw_bytes

    content_type = headers.get("content-type", "")
    charset = "utf-8"
    if "charset=" in content_type.lower():
        charset = content_type.lower().split("charset=")[-1].split(";")[0].strip() or "utf-8"

    try:
        return data.decode(charset, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")
