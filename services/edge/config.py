"""Settings of the edge, read once at start-up."""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from .clients import Network


@dataclass(frozen=True)
class Config:
    public_origin: str  # what a visitor's browser calls this site, such as https://localhost:8290
    app_host: str = "app"
    app_port: int = 8501
    gate_url: str = "http://gate:8080"
    client_header: str = ""  # set by our own proxy; empty means "use the peer address"
    client_hops: int = 1  # how many proxies of ours add to that header
    trusted_proxies: tuple[Network, ...] = ()
    # Opening the page takes about ten requests besides its files, and an office shares one address.
    # Asking questions is limited by the messages below, not by these.
    http_burst: int = 300
    http_per_second: float = 5.0
    # It also loads well over a hundred files that never change.
    static_burst: int = 3_000
    static_per_second: float = 100.0
    ws_per_source: int = 6
    # The application holds every visit in memory, and one question keeps half a processor busy for a
    # second or more. These fit the size it has in the cloud; docs/RELIABILITY.md has the measurements.
    ws_total: int = 40
    message_burst: int = 15
    messages_per_second: float = 0.2
    max_message: int = 65_536
    idle_s: float = 900.0
    page_every_s: float = 5.0

    def __post_init__(self) -> None:
        parts = urlsplit(self.public_origin)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.path or parts.query:
            raise ValueError("EDGE_PUBLIC_ORIGIN must look like https://host or https://host:port")
        if self.client_hops < 1:
            raise ValueError("EDGE_CLIENT_HOPS must be at least 1")

    @property
    def public_host(self) -> str:
        return urlsplit(self.public_origin).netloc

    @property
    def secure(self) -> bool:
        return self.public_origin.startswith("https://")


def from_env(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    networks = tuple(ipaddress.ip_network(n.strip()) for n in env.get("EDGE_TRUSTED_PROXIES", "").split(",") if n.strip())
    header = env.get("EDGE_CLIENT_HEADER", "").strip().lower()
    if header and not networks:
        raise ValueError("EDGE_CLIENT_HEADER needs EDGE_TRUSTED_PROXIES, or anyone could write their own address")
    return Config(
        public_origin=env["EDGE_PUBLIC_ORIGIN"].rstrip("/"),
        app_host=env.get("EDGE_APP_HOST", "app"),
        app_port=int(env.get("EDGE_APP_PORT", "8501")),
        gate_url=env.get("EDGE_GATE_URL", "http://gate:8080").rstrip("/"),
        client_header=header,
        client_hops=int(env.get("EDGE_CLIENT_HOPS", "1")),
        trusted_proxies=networks,
        http_burst=int(env.get("EDGE_HTTP_BURST", "300")),
        http_per_second=float(env.get("EDGE_HTTP_PER_SECOND", "5")),
        static_burst=int(env.get("EDGE_STATIC_BURST", "3000")),
        static_per_second=float(env.get("EDGE_STATIC_PER_SECOND", "100")),
        ws_per_source=int(env.get("EDGE_WS_PER_SOURCE", "6")),
        ws_total=int(env.get("EDGE_WS_TOTAL", "40")),
        message_burst=int(env.get("EDGE_MESSAGE_BURST", "15")),
        messages_per_second=float(env.get("EDGE_MESSAGES_PER_SECOND", "0.2")),
        max_message=int(env.get("EDGE_MAX_MESSAGE_BYTES", "65536")),
        idle_s=float(env.get("EDGE_IDLE_SECONDS", "900")),
    )
