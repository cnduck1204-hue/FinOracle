"""受控 HTTP 抓取器：URL 规范化、域名白名单、SSRF 内网防护、robots.txt 与限速。"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

HostResolver = Callable[[str], list[str]]


@dataclass(frozen=True)
class CrawlConfig:
    adapter: str
    allowed_hosts: tuple[str, ...]
    seeds: tuple[str, ...]
    link_pattern: str = r"\.pdf($|\?)"
    title_include_pattern: str | None = None
    title_exclude_pattern: str | None = None
    max_depth: int = 2
    max_tasks: int = 100
    interval_seconds: float = 1.0
    timeout_seconds: int = 20
    max_bytes: int = 20 * 1024 * 1024
    respect_robots: bool = True
    user_agent: str = "FinOracleCrawler/1.0"
    allow_private_ips: bool = False
    max_retries: int = 2


@dataclass(frozen=True)
class FetchResult:
    body: bytes
    final_url: str
    headers: dict[str, str]
    encoding: str


class FetcherProtocol(Protocol):
    def get(self, url: str, *, robots: bool = True) -> FetchResult: ...


def normalize_url(url: str) -> str:
    """规范化 URL：仅允许 http/https，拒绝凭据，去除 fragment，统一小写主机名。"""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"仅支持 http/https 协议: {url}")
    if parsed.username or parsed.password:
        raise ValueError(f"URL 不允许包含认证凭据: {url}")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError(f"URL 缺少有效主机名: {url}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"URL 端口无效: {url}") from exc
    default_port = (scheme == "http" and port == 80) or (
        scheme == "https" and port == 443
    )
    host_display = f"[{host}]" if ":" in host else host
    netloc = (
        host_display
        if port is None or default_port
        else f"{host_display}:{port}"
    )
    path = parsed.path or "/"
    return urlunsplit((scheme, netloc, path, parsed.query, ""))


def _default_resolve_host(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"域名解析失败: {host}") from exc
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            ips.append(str(sockaddr[0]))
    if not ips:
        raise ValueError(f"域名未解析到有效 IP: {host}")
    return ips


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_host_ssrf(
    host: str,
    *,
    allow_private_ips: bool = False,
    resolver: HostResolver | None = None,
) -> None:
    """拒绝解析到内网/环回/链路本地/保留网段的主机，防止 SSRF。"""
    if allow_private_ips:
        return
    # 若本身是 IP 字面量，直接校验
    try:
        if _is_forbidden_ip(host):
            raise ValueError(f"禁止访问内网或保留地址: {host}")
        return
    except ValueError as exc:
        if "禁止访问内网" in str(exc):
            raise
    resolve = resolver or _default_resolve_host
    for ip_str in resolve(host):
        if _is_forbidden_ip(ip_str):
            raise ValueError(f"目标域名解析到内网或保留地址 ({ip_str}): {host}")


def check_url(
    url: str,
    allowed_hosts: Sequence[str],
    *,
    allow_private_ips: bool = False,
    resolver: HostResolver | None = None,
) -> str:
    """规范化 URL 并校验主机白名单与 SSRF 安全边界。"""
    normalized = normalize_url(url)
    host = (urlsplit(normalized).hostname or "").lower()
    allowed = {h.strip().lower() for h in allowed_hosts if h.strip()}
    if host not in allowed:
        raise ValueError(f"主机不在白名单内: {host}")
    validate_host_ssrf(host, allow_private_ips=allow_private_ips, resolver=resolver)
    return normalized


class Fetcher:
    """带重定向白名单/SSRF 复检、robots.txt 遵守与限速的 HTTP 抓取器。"""

    def __init__(
        self,
        config: CrawlConfig,
        *,
        resolver: HostResolver | None = None,
    ) -> None:
        self.config = config
        self._resolver = resolver
        self._last_request = 0.0
        self._robots: dict[str, RobotFileParser] = {}
        owner = self

        class _SafeRedirectHandler(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                check_robots = bool(getattr(req, "_check_robots", True))
                owner.allowed(newurl, robots=check_robots)
                owner.throttle()
                redirected = super().redirect_request(
                    req, fp, code, msg, headers, newurl
                )
                if redirected is not None:
                    redirected._check_robots = check_robots  # type: ignore[attr-defined]
                return redirected

        self._opener = build_opener(_SafeRedirectHandler())

    def throttle(self) -> None:
        if self.config.interval_seconds <= 0:
            return
        now = time.monotonic()
        if self._last_request > 0:
            wait = self.config.interval_seconds - (now - self._last_request)
            if wait > 0:
                time.sleep(wait)
        self._last_request = time.monotonic()

    def allowed(self, url: str, *, robots: bool = True) -> str:
        normalized = check_url(
            url,
            self.config.allowed_hosts,
            allow_private_ips=self.config.allow_private_ips,
            resolver=self._resolver,
        )
        if robots and self.config.respect_robots:
            parsed = urlsplit(normalized)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            if origin not in self._robots:
                rp = RobotFileParser()
                rp.disallow_all = True
                self._robots[origin] = rp
                try:
                    result = self.get(f"{origin}/robots.txt", robots=False)
                    rp.disallow_all = False
                    robots_text = result.body.decode("utf-8", errors="replace").lstrip("\ufeff")
                    rp.parse(robots_text.splitlines())
                except HTTPError as exc:
                    if exc.code == 404:
                        rp.disallow_all = False
                        rp.allow_all = True
                    else:
                        self._robots.pop(origin, None)
                        raise
                except Exception:
                    self._robots.pop(origin, None)
                    raise
            if not self._robots[origin].can_fetch(self.config.user_agent, normalized):
                raise ValueError(f"robots.txt 禁止访问: {normalized}")
        return normalized

    def _open(self, req: Request, *, robots: bool = True) -> FetchResult:
        req._check_robots = robots  # type: ignore[attr-defined]
        max_attempts = max(1, 1 + int(self.config.max_retries))
        last_exc: Exception | None = None
        for attempt in range(max_attempts):
            try:
                with self._opener.open(req, timeout=self.config.timeout_seconds) as response:
                    status = getattr(response, "status", 200)
                    if status != 200:
                        raise ValueError(f"不支持的响应状态 {status}")
                    limit = self.config.max_bytes
                    length_header = response.headers.get("Content-Length")
                    if length_header and int(length_header) > limit:
                        raise ValueError("文件超过大小限制")
                    data = response.read(limit + 1)
                    if len(data) > limit or (length_header and len(data) != int(length_header)):
                        raise ValueError("文件超限或下载不完整")
                    encoding = response.headers.get_content_charset() or "utf-8"
                    return FetchResult(
                        body=data,
                        final_url=response.geturl(),
                        headers=dict(response.headers),
                        encoding=encoding,
                    )
            except HTTPError as exc:
                last_exc = exc
                if exc.code not in (429, 500, 502, 503, 504) or attempt + 1 >= max_attempts:
                    raise
            except (URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt + 1 >= max_attempts:
                    raise
            time.sleep(min(4.0, 0.6 * (2**attempt)))
        assert last_exc is not None
        raise last_exc

    def get(self, url: str, *, robots: bool = True) -> FetchResult:
        normalized = self.allowed(url, robots=robots)
        self.throttle()
        req = Request(
            normalized,
            headers={
                "User-Agent": self.config.user_agent,
                "Accept-Encoding": "identity",
            },
        )
        return self._open(req, robots=robots)

    def post_json(
        self,
        url: str,
        payload: dict[str, object],
        *,
        robots: bool = True,
    ) -> FetchResult:
        normalized = self.allowed(url, robots=robots)
        self.throttle()
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(
            normalized,
            data=encoded,
            method="POST",
            headers={
                "User-Agent": self.config.user_agent,
                "Accept-Encoding": "identity",
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        return self._open(req, robots=robots)
