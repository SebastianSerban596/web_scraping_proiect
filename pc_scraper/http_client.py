from __future__ import annotations

import copy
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
    from curl_cffi import requests as _curl_requests  # type: ignore
except ImportError:
    _curl_requests = None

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

_PRODUCT_PAGE_MARKERS = (
    "product-new-price",
    "card-v2",
    "nice_product_container",
    "p-card",
    "p-price",
    "products-item",
    "__next_data__",
)


@dataclass
class _TransportBundle:
    curl_session: Any = None
    httpx_client: Any = None
    httpx_ipv4_client: Any = None
    requests_session: Any = None
    urllib_opener: Any = None
    http2_enabled: bool = False
    backend_name: str = "urllib (HTTP/1.1)"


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
        max_retries: int = 2,
    ) -> None:
        self.delay_seconds = max(0.0, delay_seconds)
        self.jitter_seconds = max(0.0, jitter_seconds)
        self.timeout_seconds = timeout_seconds
        self.proxy_url = proxy_url
        self.user_agent = user_agent
        self.max_retries = max(0, max_retries)

        self._domain_locks: dict[str, threading.Lock] = {}
        self._domain_min_delays: dict[str, float] = {}
        self._last_request_at: dict[str, float] = {}
        self._global_lock = threading.Lock()
        self._local = threading.local()
        self._closables_lock = threading.Lock()
        self._closables: list[Any] = []

        # Initialize the calling thread's transport bundle eagerly to expose backend metadata
        main_bundle = self._get_bundle()
        self._http2_enabled: bool = main_bundle.http2_enabled
        self.backend_name: str = main_bundle.backend_name

    def _get_bundle(self) -> _TransportBundle:
        bundle: Optional[_TransportBundle] = getattr(self._local, "bundle", None)
        if bundle is not None:
            return bundle

        bundle = _TransportBundle()
        if _curl_requests is not None and self._init_curl_bundle(bundle, self.proxy_url):
            pass
        elif _httpx is not None:
            self._init_httpx_bundle(bundle, self.proxy_url)
        elif _requests is not None:
            session = _requests.Session()
            if self.proxy_url:
                session.proxies.update({"http": self.proxy_url, "https": self.proxy_url})
            bundle.requests_session = session
            bundle.backend_name = "requests (HTTP/1.1)"
            with self._closables_lock:
                self._closables.append(session)
        else:
            jar = http.cookiejar.CookieJar()
            handlers: list[Any] = [urllib.request.HTTPCookieProcessor(jar)]
            if self.proxy_url:
                handlers.append(
                    urllib.request.ProxyHandler({"http": self.proxy_url, "https": self.proxy_url})
                )
            bundle.urllib_opener = urllib.request.build_opener(*handlers)

        self._local.bundle = bundle
        return bundle

    def _init_curl_bundle(self, bundle: _TransportBundle, proxy_url: Optional[str]) -> bool:
        assert _curl_requests is not None
        for imp in ("chrome", "chrome131", "chrome124"):
            session = None
            try:
                kwargs: dict[str, Any] = {"impersonate": imp}
                if proxy_url:
                    kwargs["proxies"] = {"http": proxy_url, "https": proxy_url}
                session = _curl_requests.Session(**kwargs)
                bundle.curl_session = session
                bundle.http2_enabled = True
                bundle.backend_name = "curl_cffi (Chrome TLS/HTTP2)"
                with self._closables_lock:
                    self._closables.append(session)
                return True
            except Exception:
                if session is not None:
                    try:
                        session.close()
                    except Exception:
                        pass
                continue
        return False

    def _init_httpx_bundle(self, bundle: _TransportBundle, proxy_url: Optional[str]) -> None:
        assert _httpx is not None
        timeout_cfg = _httpx.Timeout(self.timeout_seconds, connect=min(8.0, self.timeout_seconds))
        for use_h2 in (True, False):
            primary_client = None
            ipv4_client = None
            try:
                client_kwargs: dict[str, Any] = {
                    "http2": use_h2,
                    "follow_redirects": True,
                    "timeout": timeout_cfg,
                }
                if proxy_url:
                    client_kwargs["proxy"] = proxy_url
                primary_client = _httpx.Client(**client_kwargs)

                # Separate IPv4-bound client in case dual-stack IPv6 hangs on Akamai edge
                if not proxy_url:
                    ipv4_transport = _httpx.HTTPTransport(local_address="0.0.0.0", http2=use_h2)
                    ipv4_client = _httpx.Client(
                        http2=use_h2,
                        follow_redirects=True,
                        timeout=timeout_cfg,
                        transport=ipv4_transport,
                    )

                bundle.httpx_client = primary_client
                bundle.httpx_ipv4_client = ipv4_client
                bundle.http2_enabled = use_h2
                bundle.backend_name = "httpx (HTTP/2)" if use_h2 else "httpx (HTTP/1.1)"
                with self._closables_lock:
                    self._closables.append(primary_client)
                    if ipv4_client is not None:
                        self._closables.append(ipv4_client)
                return
            except Exception:
                # `ImportError` is raised by httpx when `h2` package isn't installed yet
                for client in (primary_client, ipv4_client):
                    if client is not None:
                        try:
                            client.close()
                        except Exception:
                            pass
                continue

    def close(self) -> None:
        """Close all underlying HTTP clients/sessions across all worker threads."""
        with self._closables_lock:
            closables = list(self._closables)
            self._closables.clear()
        for client in closables:
            try:
                client.close()
            except Exception:
                pass
        self._local = threading.local()

    def __enter__(self) -> PoliteHttpClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    @staticmethod
    def _sync_httpx_cookies(src_client: Any, dst_client: Any) -> None:
        """Copy Cookie objects preserving domain/path attributes without CookieConflict."""
        src_jar = getattr(getattr(src_client, "cookies", None), "jar", None)
        dst_jar = getattr(getattr(dst_client, "cookies", None), "jar", None)
        if src_jar is None or dst_jar is None:
            return
        for cookie in list(src_jar):
            dst_jar.set_cookie(copy.copy(cookie))

    @property
    def supports_http2(self) -> bool:
        return self._http2_enabled

    def _wait_for_domain_slot(self, url: str) -> tuple[str, threading.Lock]:
        domain = urllib.parse.urlparse(url).netloc.lower()
        with self._global_lock:
            lock = self._domain_locks.setdefault(domain, threading.Lock())
            min_delay = self._domain_min_delays.get(domain, 0.0)

        lock.acquire()
        last_ts = self._last_request_at.get(domain)
        if last_ts is not None and self.delay_seconds > 0:
            effective_delay = max(self.delay_seconds, min_delay)
            target_gap = effective_delay + random.uniform(0.0, self.jitter_seconds)
            elapsed = time.monotonic() - last_ts
            if elapsed < target_gap:
                time.sleep(target_gap - elapsed)
        return domain, lock

    @staticmethod
    def _compute_retry_wait(resp: HttpResponse, attempt: int) -> float:
        retry_after = resp.headers.get("retry-after", "").strip()
        if retry_after:
            try:
                return min(25.0, max(4.0, float(retry_after)))
            except ValueError:
                pass
        return 6.0 * (attempt + 1) + random.uniform(0.5, 2.0)

    def _build_headers(
        self,
        bundle: _TransportBundle,
        expect_json: bool,
        is_post: bool = False,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": (
                "application/json, text/plain, */*"
                if expect_json
                else "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": "ro-RO,ro;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        if is_post:
            headers["Content-Type"] = "application/json"

        # Let curl_cffi manage User-Agent, Sec-CH-UA*, and Accept-Encoding to match its Chrome TLS fingerprint
        if bundle.curl_session is None:
            headers["User-Agent"] = self.user_agent
            headers["Accept-Encoding"] = "gzip, deflate"
            headers["Sec-CH-UA"] = '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"'
            headers["Sec-CH-UA-Mobile"] = "?0"
            headers["Sec-CH-UA-Platform"] = '"Windows"'

        if expect_json:
            headers["Sec-Fetch-Dest"] = "empty"
            headers["Sec-Fetch-Mode"] = "cors"
            headers["Sec-Fetch-Site"] = "cross-site" if is_post else "same-site"
        else:
            headers["Upgrade-Insecure-Requests"] = "1"
            headers["Sec-Fetch-Dest"] = "document"
            headers["Sec-Fetch-Mode"] = "navigate"
            headers["Sec-Fetch-Site"] = "same-origin"
            headers["Sec-Fetch-User"] = "?1"

        # Note: RFC 9113 forbids `Connection: keep-alive` in HTTP/2 frames
        if not bundle.http2_enabled:
            headers["Connection"] = "keep-alive"

        if extra_headers:
            headers.update(extra_headers)
        return headers

    def get(
        self,
        url: str,
        extra_headers: Optional[dict[str, str]] = None,
        expect_json: bool = False,
        timeout_seconds: Optional[float] = None,
    ) -> HttpResponse:
        return self._request_with_retry(
            url=url,
            payload=None,
            extra_headers=extra_headers,
            expect_json=expect_json,
            timeout_seconds=timeout_seconds,
        )

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        extra_headers: Optional[dict[str, str]] = None,
        timeout_seconds: Optional[float] = None,
    ) -> HttpResponse:
        return self._request_with_retry(
            url=url,
            payload=payload,
            extra_headers=extra_headers,
            expect_json=True,
            timeout_seconds=timeout_seconds,
        )

    def _request_with_retry(
        self,
        url: str,
        payload: Optional[dict[str, Any]],
        extra_headers: Optional[dict[str, str]],
        expect_json: bool,
        timeout_seconds: Optional[float],
    ) -> HttpResponse:
        is_post = payload is not None
        domain, lock = self._wait_for_domain_slot(url)
        effective_timeout = timeout_seconds if timeout_seconds is not None else self.timeout_seconds
        bundle = self._get_bundle()
        effective_retries = self.max_retries if self.delay_seconds > 0 else 0
        body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else b""
        try:
            headers = self._build_headers(
                bundle, expect_json=expect_json, is_post=is_post, extra_headers=extra_headers
            )
            resp: Optional[HttpResponse] = None
            for attempt in range(effective_retries + 1):
                if is_post:
                    if bundle.curl_session is not None:
                        resp = self._post_via_curl(bundle, url, body_bytes, headers, effective_timeout)
                    elif bundle.httpx_client is not None:
                        resp = self._post_via_httpx(bundle, url, body_bytes, headers, effective_timeout)
                    elif bundle.requests_session is not None:
                        resp = self._post_via_requests(bundle, url, body_bytes, headers, effective_timeout)
                    else:
                        resp = self._post_via_urllib(bundle, url, body_bytes, headers, effective_timeout)
                else:
                    if bundle.curl_session is not None:
                        resp = self._get_via_curl(bundle, url, headers, effective_timeout)
                    elif bundle.httpx_client is not None:
                        resp = self._get_via_httpx(bundle, url, headers, effective_timeout)
                    elif bundle.requests_session is not None:
                        resp = self._get_via_requests(bundle, url, headers, effective_timeout)
                    else:
                        resp = self._get_via_urllib(bundle, url, headers, effective_timeout)

                self._classify_block(resp, expect_json=expect_json)
                should_retry = attempt < effective_retries and (
                    resp.status_code == 429
                    or (resp.status_code in (502, 503, 504) and not resp.is_blocked)
                )
                if not should_retry:
                    return resp

                if resp.status_code == 429:
                    with self._global_lock:
                        self._domain_min_delays[domain] = max(
                            self._domain_min_delays.get(domain, 0.0),
                            self.delay_seconds + 1.5,
                            3.5,
                        )
                time.sleep(self._compute_retry_wait(resp, attempt))

            assert resp is not None
            return resp
        finally:
            self._last_request_at[domain] = time.monotonic()
            lock.release()

    def _post_via_curl(
        self,
        bundle: _TransportBundle,
        url: str,
        body_bytes: bytes,
        headers: dict[str, str],
        timeout_s: float,
    ) -> HttpResponse:
        assert bundle.curl_session is not None
        r = bundle.curl_session.post(
            url,
            data=body_bytes,
            headers=headers,
            timeout=timeout_s,
            allow_redirects=True,
        )
        return HttpResponse(
            url=str(r.url),
            status_code=int(r.status_code),
            text=r.text,
            headers={k.lower(): v for k, v in r.headers.items()},
        )

    def _get_via_curl(
        self,
        bundle: _TransportBundle,
        url: str,
        headers: dict[str, str],
        timeout_s: float,
    ) -> HttpResponse:
        assert bundle.curl_session is not None
        r = bundle.curl_session.get(
            url,
            headers=headers,
            timeout=timeout_s,
            allow_redirects=True,
        )
        return HttpResponse(
            url=str(r.url),
            status_code=int(r.status_code),
            text=r.text,
            headers={k.lower(): v for k, v in r.headers.items()},
        )

    def _post_via_httpx(
        self,
        bundle: _TransportBundle,
        url: str,
        body_bytes: bytes,
        headers: dict[str, str],
        timeout_s: float,
    ) -> HttpResponse:
        assert _httpx is not None
        req_timeout = _httpx.Timeout(timeout_s, connect=min(6.0, timeout_s))
        try:
            r = bundle.httpx_client.post(url, content=body_bytes, headers=headers, timeout=req_timeout)
        except (_httpx.TimeoutException, _httpx.NetworkError):
            if bundle.httpx_ipv4_client is None:
                raise
            self._sync_httpx_cookies(bundle.httpx_client, bundle.httpx_ipv4_client)
            r = bundle.httpx_ipv4_client.post(url, content=body_bytes, headers=headers, timeout=req_timeout)
            self._sync_httpx_cookies(bundle.httpx_ipv4_client, bundle.httpx_client)

        return HttpResponse(
            url=str(r.url),
            status_code=int(r.status_code),
            text=r.text,
            headers={k.lower(): v for k, v in r.headers.items()},
        )

    def _post_via_requests(
        self,
        bundle: _TransportBundle,
        url: str,
        body_bytes: bytes,
        headers: dict[str, str],
        timeout_s: float,
    ) -> HttpResponse:
        assert bundle.requests_session is not None
        r = bundle.requests_session.post(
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
        self,
        bundle: _TransportBundle,
        url: str,
        body_bytes: bytes,
        headers: dict[str, str],
        timeout_s: float,
    ) -> HttpResponse:
        assert bundle.urllib_opener is not None
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
        try:
            with bundle.urllib_opener.open(req, timeout=timeout_s) as resp:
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
        self,
        bundle: _TransportBundle,
        url: str,
        headers: dict[str, str],
        timeout_s: float,
    ) -> HttpResponse:
        assert _httpx is not None
        req_timeout = _httpx.Timeout(timeout_s, connect=min(6.0, timeout_s))
        try:
            r = bundle.httpx_client.get(url, headers=headers, timeout=req_timeout)
        except (_httpx.TimeoutException, _httpx.NetworkError):
            # Retry once over explicit IPv4 if dual-stack IPv6 stalled or reset
            if bundle.httpx_ipv4_client is None:
                raise
            self._sync_httpx_cookies(bundle.httpx_client, bundle.httpx_ipv4_client)
            r = bundle.httpx_ipv4_client.get(url, headers=headers, timeout=req_timeout)
            self._sync_httpx_cookies(bundle.httpx_ipv4_client, bundle.httpx_client)

        return HttpResponse(
            url=str(r.url),
            status_code=int(r.status_code),
            text=r.text,
            headers={k.lower(): v for k, v in r.headers.items()},
        )

    def _get_via_requests(
        self,
        bundle: _TransportBundle,
        url: str,
        headers: dict[str, str],
        timeout_s: float,
    ) -> HttpResponse:
        assert bundle.requests_session is not None
        r = bundle.requests_session.get(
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
        self,
        bundle: _TransportBundle,
        url: str,
        headers: dict[str, str],
        timeout_s: float,
    ) -> HttpResponse:
        assert bundle.urllib_opener is not None
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with bundle.urllib_opener.open(req, timeout=timeout_s) as resp:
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
        if resp.status_code in (403, 429):
            resp.is_blocked = True
            resp.block_reason = f"HTTP {resp.status_code} access/rate-limit restriction"
            return

        lower_url = resp.url.lower()
        if "captcha" in lower_url or "challenge" in lower_url:
            resp.is_blocked = True
            resp.block_reason = f"Redirected to CAPTCHA/challenge URL ({resp.url})"
            return

        if resp.status_code == 503:
            snippet_503 = resp.text[:40_000].lower()
            for marker in _CHALLENGE_MARKERS:
                if marker in snippet_503:
                    resp.is_blocked = True
                    resp.block_reason = f"HTTP 503 anti-bot challenge ({marker})"
                    return
            return

        if not expect_json and len(resp.text) < 120_000:
            lower_full = resp.text.lower()
            if any(pm in lower_full for pm in _PRODUCT_PAGE_MARKERS):
                return
            snippet = lower_full[:40_000]
            for marker in _CHALLENGE_MARKERS:
                if marker in snippet:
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
