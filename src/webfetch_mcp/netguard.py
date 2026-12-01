"""出站地址检查。

服务部署在服务器上并通过 HTTP 对外提供时，如果不加限制，调用方可以让它去访问
部署环境内部的地址（回环、内网、云厂商元数据接口）。默认拒绝这些地址；
设置 WEBFETCH_ALLOW_PRIVATE=1 可关闭此检查。
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from urllib.parse import urlsplit


class BlockedAddressError(Exception):
    """目标地址属于回环、内网或链路本地范围。"""


_INTERNAL_NETWORKS = [
    ipaddress.ip_network(net)
    for net in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",  # 运营商级 NAT；阿里云元数据 100.100.100.200 在此范围
        "127.0.0.0/8",
        "169.254.0.0/16",  # 链路本地；AWS/GCP/Azure/腾讯云元数据 169.254.169.254
        "172.16.0.0/12",
        "192.168.0.0/16",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
]
# 注意：198.18.0.0/15 不在名单内。本地代理的 fake-ip 模式会把所有域名解析到这个段，
# 拦掉它会导致在这类环境里什么都抓不了。

_INTERNAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".intranet", ".home.arpa")

_dns_cache: dict[str, tuple[float, bool]] = {}
_DNS_TTL = 60.0


def ip_is_internal(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in net for net in _INTERNAL_NETWORKS if net.version == ip.version)


async def _host_is_internal(host: str) -> bool:
    now = time.monotonic()
    cached = _dns_cache.get(host)
    if cached and cached[0] > now:
        return cached[1]
    internal = False
    try:
        loop = asyncio.get_running_loop()
        infos = await asyncio.wait_for(loop.getaddrinfo(host, None, type=socket.SOCK_STREAM), timeout=5)
        for info in infos:
            try:
                if ip_is_internal(ipaddress.ip_address(info[4][0].split("%")[0])):
                    internal = True
                    break
            except ValueError:
                continue
    except (OSError, asyncio.TimeoutError):
        # 本机解析不了时不拦截：走代理的环境里域名由代理解析，后续请求自会成功或失败
        internal = False
    if len(_dns_cache) > 2048:
        _dns_cache.clear()
    _dns_cache[host] = (now + _DNS_TTL, internal)
    return internal


async def check_url(url: str, *, allow_private: bool) -> None:
    """地址不允许访问时抛出 BlockedAddressError。"""
    if allow_private:
        return
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if not host:
        raise BlockedAddressError("URL 缺少主机名")
    if host == "localhost" or host.endswith(_INTERNAL_SUFFIXES):
        raise BlockedAddressError(f"目标主机 {host} 属于本机或内网名称（WEBFETCH_ALLOW_PRIVATE=1 可放开）")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if ip_is_internal(literal):
            raise BlockedAddressError(f"目标地址 {host} 属于回环或内网范围（WEBFETCH_ALLOW_PRIVATE=1 可放开）")
        return
    if await _host_is_internal(host):
        raise BlockedAddressError(f"目标主机 {host} 解析到回环或内网地址（WEBFETCH_ALLOW_PRIVATE=1 可放开）")
