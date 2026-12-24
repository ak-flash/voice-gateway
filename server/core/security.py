from __future__ import annotations

"""Проверки безопасности внешних URL (TLS/SSRF) для LLM."""

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse


class UrlSecurityError(ValueError):
    """URL не прошёл проверку безопасности."""


def _parse_ip(host: str):
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def _check_ip(ip, *, allow_private: bool) -> None:
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved or ip.is_link_local:
        raise UrlSecurityError(f"запрещённый адрес LLM: {ip}")
    if ip.is_loopback and not allow_private:
        raise UrlSecurityError(f"loopback-адрес LLM запрещён: {ip}")
    if ip.is_private and not allow_private:
        raise UrlSecurityError(f"приватный адрес LLM запрещён: {ip}")
    if not ip.is_global and not (allow_private and (ip.is_private or ip.is_loopback)):
        raise UrlSecurityError(f"непубличный адрес LLM запрещён: {ip}")


def validate_llm_base_url(url: str, *, allow_insecure_http: bool = False) -> str:
    """Статическая проверка base_url: HTTPS (кроме явного dev-флага), без кредов/SSRF-адресов."""
    raw = (url or "").strip()
    if not raw:
        raise UrlSecurityError("LLM base_url пуст")
    parsed = urlparse(raw)
    if parsed.username or parsed.password:
        raise UrlSecurityError("LLM base_url не должен содержать логин/пароль")
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise UrlSecurityError(f"неподдерживаемая схема LLM base_url: {scheme or '<пусто>'}")
    if scheme == "http" and not allow_insecure_http:
        raise UrlSecurityError("LLM base_url должен использовать HTTPS (LLM_ALLOW_INSECURE_HTTP=1 только для тестов)")
    host = (parsed.hostname or "").strip()
    if not host:
        raise UrlSecurityError("LLM base_url без хоста")
    if parsed.port is not None and not (1 <= parsed.port <= 65535):
        raise UrlSecurityError("некорректный порт LLM base_url")
    ip = _parse_ip(host)
    if ip is not None:
        _check_ip(ip, allow_private=allow_insecure_http)
    elif host.lower() == "localhost" and not allow_insecure_http:
        raise UrlSecurityError("localhost в LLM base_url запрещён (только с LLM_ALLOW_INSECURE_HTTP=1)")
    return raw.rstrip("/")


async def validate_llm_target(url: str, *, allow_insecure_http: bool = False) -> None:
    """Статическая проверка + DNS-резолв с блокировкой приватных/метадата IP (анти-SSRF)."""
    normalized = validate_llm_base_url(url, allow_insecure_http=allow_insecure_http)
    parsed = urlparse(normalized)
    host = parsed.hostname or ""
    if _parse_ip(host) is not None:
        return
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UrlSecurityError(f"не удалось разрешить хост LLM {host}: {type(exc).__name__}") from exc
    if not infos:
        raise UrlSecurityError(f"хост LLM {host} не имеет адресов")
    for info in infos:
        addr = info[4][0]
        ip = _parse_ip(str(addr))
        if ip is None:
            raise UrlSecurityError(f"некорректный адрес LLM: {addr}")
        _check_ip(ip, allow_private=allow_insecure_http)
