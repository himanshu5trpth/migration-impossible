"""Fail-closed target execution guard for Migration Impossible (`migratecheck`).

Only permits explicitly disposable rehearsal targets:
- static (no SQL execution)
- sqlite-memory / ephemeral temp SQLite file
- localhost Docker PostgreSQL ONLY when MIGRATECHECK_DISPOSABLE=1 or --disposable-docker is set

Unconditionally blocks production/cloud hosts and unverified DATABASE_URL targets.
"""

from __future__ import annotations

import ipaddress
import os
import tempfile
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

from .models import TargetDecision

BLOCKED_CLOUD_SUBSTRINGS = (
    "rds.amazonaws.com",
    "amazonaws.com",
    "supabase.co",
    "supabase.com",
    "pooler.supabase.com",
    "neon.tech",
    "render.com",
    "heroku",
    "postgres.database.azure.com",
    "database.windows.net",
    "cloudsql",
    "googleapis.com",
    "cockroachlabs.cloud",
    "planetscale",
    "aivencloud.com",
    "elephantsql.com",
    "railway.app",
    "rlwy.net",
    "fly.dev",
    "flycast",
    "digitaloceanspaces",
    "ondigitalocean.com",
    "timescale.com",
    "crunchybridge.com",
)

ALLOWED_LOCAL_HOSTS = {
    "localhost",
    "127.0.0.1",
    "::1",
    "host.docker.internal",
    "postgres-rehearsal",
    "migratecheck-postgres",
}

SQLITE_MEMORY_ALIASES = {
    "",
    "sqlite-memory",
    ":memory:",
    "sqlite:///:memory:",
    "sqlite://:memory:",
}


def _redact_dsn(dsn: str) -> str:
    """Mask password credentials in DSN strings before emitting logs/reports."""
    if "://" not in dsn:
        return dsn
    parsed = urlparse(dsn)
    if not parsed.password:
        return dsn
    netloc = parsed.hostname or ""
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    if parsed.username:
        netloc = f"{parsed.username}:***@{netloc}"
    return parsed._replace(netloc=netloc).geturl()


def _detect_blocked_host(host: str) -> str | None:
    low = host.strip().lower()
    if not low:
        return None
    for marker in BLOCKED_CLOUD_SUBSTRINGS:
        if marker in low:
            return low
    if low in ALLOWED_LOCAL_HOSTS:
        return None
    # Any IP address outside loopback is blocked
    try:
        ip = ipaddress.ip_address(low)
        if ip.is_loopback:
            return None
        return low
    except ValueError:
        # Non-localhost hostname is blocked fail-closed
        return low


def _is_temp_sqlite_path(raw_path: str) -> bool:
    if raw_path.strip().lower() in SQLITE_MEMORY_ALIASES:
        return True
    cleaned = raw_path
    if cleaned.startswith("sqlite:///"):
        cleaned = cleaned[len("sqlite:///") :]
    try:
        resolved = Path(cleaned).resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
        return resolved == temp_root or temp_root in resolved.parents
    except OSError:
        return False


def evaluate_target(
    engine: str,
    target_dsn: str | None = None,
    *,
    disposable_docker: bool = False,
    env: Mapping[str, str] | None = None,
) -> TargetDecision:
    """Evaluate target execution safety fail-closed before touching any database."""
    env_map = env if env is not None else os.environ
    norm_engine = (engine or "sqlite").strip().lower()
    raw_dsn = (target_dsn or "").strip()
    env_db_url = (env_map.get("DATABASE_URL") or "").strip()
    env_disposable = (env_map.get("MIGRATECHECK_DISPOSABLE") or "").strip() == "1"

    if norm_engine == "static":
        return TargetDecision(
            allowed=True,
            engine="static",
            target_dsn="static://no-execution",
            reason="Static DDL inspection only; zero database connections opened.",
            is_disposable=True,
        )

    # Reject cloud/network DSNs even if passed alongside --engine sqlite
    candidate_for_host_check = raw_dsn or env_db_url
    if candidate_for_host_check and "://" in candidate_for_host_check:
        scheme = urlparse(candidate_for_host_check).scheme.lower()
        if scheme not in ("sqlite", "static"):
            host = urlparse(candidate_for_host_check).hostname or ""
            blocked = _detect_blocked_host(host)
            if blocked is not None:
                return TargetDecision(
                    allowed=False,
                    engine=norm_engine,
                    target_dsn=_redact_dsn(candidate_for_host_check),
                    reason=(
                        f"FAIL-CLOSED BLOCK: Host '{blocked}' is a remote or cloud database target. "
                        "Migration Impossible refuses to run DDL against production or non-disposable hosts."
                    ),
                    is_disposable=False,
                    blocked_host=blocked,
                )

    if norm_engine == "sqlite":
        if not raw_dsn or raw_dsn.lower() in SQLITE_MEMORY_ALIASES:
            return TargetDecision(
                allowed=True,
                engine="sqlite",
                target_dsn="sqlite:///:memory:",
                reason="Authorized ephemeral in-memory SQLite sandbox.",
                is_disposable=True,
            )
        if "://" in raw_dsn and not raw_dsn.lower().startswith("sqlite:///"):
            return TargetDecision(
                allowed=False,
                engine="sqlite",
                target_dsn=_redact_dsn(raw_dsn),
                reason="FAIL-CLOSED BLOCK: Non-SQLite DSN supplied to sqlite sandbox engine.",
                is_disposable=False,
                blocked_host=urlparse(raw_dsn).hostname,
            )
        if _is_temp_sqlite_path(raw_dsn):
            return TargetDecision(
                allowed=True,
                engine="sqlite",
                target_dsn=raw_dsn,
                reason="Authorized ephemeral temp-directory SQLite sandbox file.",
                is_disposable=True,
            )
        return TargetDecision(
            allowed=False,
            engine="sqlite",
            target_dsn=raw_dsn,
            reason=(
                "FAIL-CLOSED BLOCK: Persistent local SQLite file outside system temp directory "
                "is not marked ephemeral. Omit --target-dsn for :memory: or use a temp path."
            ),
            is_disposable=False,
            blocked_host="local-persistent-sqlite",
        )

    if norm_engine == "postgres-docker":
        effective_dsn = raw_dsn or env_db_url
        if not effective_dsn:
            return TargetDecision(
                allowed=False,
                engine="postgres-docker",
                target_dsn="",
                reason=(
                    "FAIL-CLOSED BLOCK: postgres-docker requires an explicit localhost DSN "
                    "(--target-dsn or DATABASE_URL) AND --disposable-docker / MIGRATECHECK_DISPOSABLE=1."
                ),
                is_disposable=False,
                blocked_host="missing-dsn",
            )
        parsed = urlparse(effective_dsn)
        if parsed.scheme.lower() not in ("postgres", "postgresql"):
            return TargetDecision(
                allowed=False,
                engine="postgres-docker",
                target_dsn=_redact_dsn(effective_dsn),
                reason="FAIL-CLOSED BLOCK: postgres-docker requires a postgres:// or postgresql:// DSN.",
                is_disposable=False,
                blocked_host=parsed.hostname,
            )
        host = parsed.hostname or ""
        blocked = _detect_blocked_host(host)
        if blocked is not None:
            return TargetDecision(
                allowed=False,
                engine="postgres-docker",
                target_dsn=_redact_dsn(effective_dsn),
                reason=(
                    f"FAIL-CLOSED BLOCK: Host '{blocked}' is not an authorized local Docker rehearsal container."
                ),
                is_disposable=False,
                blocked_host=blocked,
            )
        if not (disposable_docker or env_disposable):
            return TargetDecision(
                allowed=False,
                engine="postgres-docker",
                target_dsn=_redact_dsn(effective_dsn),
                reason=(
                    "FAIL-CLOSED BLOCK: Local PostgreSQL DSN lacks disposable confirmation. "
                    "Pass --disposable-docker or set MIGRATECHECK_DISPOSABLE=1 to confirm container is throwaway."
                ),
                is_disposable=False,
                blocked_host=host or "localhost",
            )
        return TargetDecision(
            allowed=True,
            engine="postgres-docker",
            target_dsn=_redact_dsn(effective_dsn),
            reason="Authorized disposable localhost Docker PostgreSQL rehearsal container.",
            is_disposable=True,
        )

    return TargetDecision(
        allowed=False,
        engine=norm_engine,
        target_dsn=_redact_dsn(raw_dsn),
        reason=f"FAIL-CLOSED BLOCK: Unsupported rehearsal engine '{norm_engine}'.",
        is_disposable=False,
        blocked_host=norm_engine,
    )
