#!/usr/bin/env python3
"""Minimal ClickHouse HTTP client for the independent analytical verification.

Read-only queries only: verification must never mutate the projection.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request


class ClickHouseError(RuntimeError):
    pass


class ClickHouseClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8123", timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def query(self, sql: str) -> str:
        request = urllib.request.Request(self.base_url, data=sql.encode("utf-8"), method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:600]
            raise ClickHouseError(f"clickhouse query failed ({error.code}): {sql[:120]}: {detail}") from error
        except OSError as error:
            raise ClickHouseError(f"clickhouse unreachable: {error}") from error

    def query_json(self, sql: str) -> list[dict]:
        text = self.query(sql + "\nFORMAT JSONEachRow").strip()
        if not text:
            return []
        rows = []
        for line in text.splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows

    def scalar(self, sql: str):
        rows = self.query_json(sql)
        if not rows:
            return None
        return next(iter(rows[0].values()))

    def ping(self) -> bool:
        try:
            return self.query("SELECT 1").strip() == "1"
        except ClickHouseError:
            return False
