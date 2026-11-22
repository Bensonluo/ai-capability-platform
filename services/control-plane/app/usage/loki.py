"""Loki log-side query client for dual-source reconciliation.

httpx is already a control-plane dependency; unreachable Loki -> None
(the endpoint degrades instead of 500).
"""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)


class LokiClient:
    """Minimal Loki instant-query client (LogQL metric queries only)."""

    def __init__(self, base_url: str) -> None:
        self._base = base_url.rstrip("/")

    async def count_cap_lines(self, path_substring: str, minutes: int) -> int | None:
        """Count access-log lines matching the path and carrying the metering
        header. None = Loki unreachable; 0 = reachable but no matches.

        Two LogQL pitfalls verified against Loki 2.6: pipe literals need Go
        escaping (\\|); | regexp with named captures extracts but does not
        filter, so 401 lines would inflate counts - use a line filter instead.
        """
        # LogQL pitfalls (verified via a 4-variant experiment):
        # 1) LogQL strings use Go escaping: pipe literals need \\| to reach RE2 as \|;
        #    a single \| is a 400 invalid char escape.
        # 2) | regexp with named captures extracts but does not filter on Loki 2.6 -
        #    401 lines with cap="-|-" would be counted; use |~ line filtering instead.
        query = (
            f'sum(count_over_time({{namespace="cap-platform", pod=~"apisix.*"}} '
            f'|= "{path_substring}" '
            f'|~ "cap=\\"[0-9]+\\\\|" [{minutes}m]))'
        )
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                resp = await client.get(
                    f"{self._base}/loki/api/v1/query", params={"query": query}
                )
                resp.raise_for_status()
                result = resp.json()["data"]["result"]
                return int(float(result[0]["value"][1])) if result else 0
        except Exception:  # noqa: BLE001 - Loki failure degrades to non-reconcilable
            log.warning(
                "loki query failed (path=%s) — log-side count unavailable", path_substring
            )
            return None
