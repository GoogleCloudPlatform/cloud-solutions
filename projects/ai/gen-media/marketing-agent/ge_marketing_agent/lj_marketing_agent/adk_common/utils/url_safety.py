# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Server-side request forgery (SSRF) guard for user-supplied URLs.

Every URL that comes from a user or from scraped page content is checked
before the agent fetches it: only HTTPS is allowed, and the host must resolve
to public (globally routable) IP addresses only. This blocks loopback,
private (RFC 1918), link-local (including the 169.254.169.254 metadata
server), carrier-grade NAT, multicast, and reserved ranges. Redirects are
followed manually so that every hop is validated the same way.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx
import requests

MAX_REDIRECTS = 5


class UnsafeUrlError(ValueError):
    """Raised when a URL is not allowed to be fetched."""


def _is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def validate_public_url(url: str) -> str:
    """Validates that a URL is HTTPS and resolves only to public IPs.

    Args:
        url: The URL to validate.

    Returns:
        The validated URL.

    Raises:
        UnsafeUrlError: If the URL is not HTTPS, has no host, cannot be
            resolved, or resolves to a non-public IP address.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise UnsafeUrlError("Only HTTPS URLs can be fetched.")
    host = parsed.hostname
    if not host:
        raise UnsafeUrlError("The URL has no host.")
    try:
        addresses = {
            info[4][0]
            for info in socket.getaddrinfo(
                host, parsed.port or 443, proto=socket.IPPROTO_TCP
            )
        }
    except (socket.gaierror, UnicodeError) as e:
        raise UnsafeUrlError(f"Cannot resolve host: {host}") from e
    if not addresses or not all(_is_public_ip(a) for a in addresses):
        raise UnsafeUrlError(
            f"Host does not resolve to a public address: {host}"
        )
    return url


def fetch_public_url(
    url: str,
    *,
    method: str = "GET",
    timeout: float = 30.0,
    headers: dict | None = None,
) -> requests.Response:
    """Fetches a URL with `requests`, validating the URL and every redirect."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        validate_public_url(current)
        response = requests.request(
            method,
            current,
            allow_redirects=False,
            timeout=timeout,
            headers=headers,
        )
        location = response.headers.get("location")
        if response.is_redirect and location:
            current = urljoin(current, location)
            continue
        return response
    raise UnsafeUrlError("Too many redirects.")


async def fetch_public_url_async(
    url: str,
    *,
    timeout: float = 30.0,
    headers: dict | None = None,
) -> httpx.Response:
    """Fetches a URL with `httpx`, validating the URL and every redirect."""
    current = url
    async with httpx.AsyncClient(
        follow_redirects=False, timeout=timeout, headers=headers
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            await asyncio.to_thread(validate_public_url, current)
            response = await client.get(current)
            location = response.headers.get("location")
            if response.is_redirect and location:
                current = urljoin(str(response.url), location)
                continue
            return response
    raise UnsafeUrlError("Too many redirects.")
