"""Who is asking, and how much of the service one source may use."""

from __future__ import annotations

import ipaddress
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(text.strip().strip("[]"))
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped or address


def _from_header(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An address, or CloudFront's ``address:port``. Its IPv6 form has no brackets, so try the port first there."""
    host, _, port = value.strip().rpartition(":")
    if host and port.isdigit():
        with_port = _address(host)
        # "2001:db8::1:443" also reads as an address without a port. CloudFront always sends the port.
        if with_port is not None:
            return with_port
    return _address(value)


def source_of(peer: str | None, header: str | None, trusted: Sequence[Network]) -> str:
    """The key that limits are counted under.

    The header is believed only when the connection comes from our own proxy. Anyone else could
    write any address into it, and get a fresh allowance with every request.
    """
    address = _address(peer or "")
    if address is not None and header and any(address in network for network in trusted):
        address = _from_header(header) or address
    if address is None:
        return "unknown"
    if address.version == 6:
        # One household or server usually holds a whole /64, so it counts as one source.
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


class Buckets:
    """Token buckets, one per source: a burst is fine, a steady flood is not."""

    def __init__(self, burst: int, per_second: float, keep: int = 10_000, clock: Callable[[], float] = time.monotonic) -> None:
        if burst < 1 or per_second <= 0:
            raise ValueError("a limit needs a burst of at least one and a positive rate")
        self._burst, self._rate, self._keep, self._clock = float(burst), per_second, keep, clock
        self._levels: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def _level(self, key: str, now: float) -> float:
        level, at = self._levels.get(key, (self._burst, now))
        return min(self._burst, level + (now - at) * self._rate)

    def _store(self, key: str, level: float, now: float) -> None:
        self._levels[key] = (level, now)
        self._levels.move_to_end(key)
        while len(self._levels) > self._keep:  # the table cannot be grown without end by many sources
            self._levels.popitem(last=False)

    def allow(self, key: str) -> bool:
        """Take one token, or say no. A refusal costs nothing."""
        now = self._clock()
        level = self._level(key, now)
        if level < 1:
            self._store(key, level, now)
            return False
        self._store(key, level - 1, now)
        return True

    def delay(self, key: str) -> float:
        """Take one token now or in advance, and say how long to wait for it.

        The debt has a floor. Without one, opening and dropping connections could lock a shared
        address, such as an office, out for hours.
        """
        now = self._clock()
        level = max(-self._burst, self._level(key, now) - 1)
        self._store(key, level, now)
        return max(0.0, -level / self._rate)


class Connections:
    """How many WebSockets are open, per source and in total."""

    def __init__(self, per_source: int, total: int) -> None:
        self._per_source, self._total = per_source, total
        self._open: dict[str, int] = {}

    @property
    def total(self) -> int:
        return sum(self._open.values())

    def enter(self, key: str) -> bool:
        if self.total >= self._total or self._open.get(key, 0) >= self._per_source:
            return False
        self._open[key] = self._open.get(key, 0) + 1
        return True

    def leave(self, key: str) -> None:
        left = self._open.get(key, 0) - 1
        if left > 0:
            self._open[key] = left
        else:
            self._open.pop(key, None)
