"""SQLite WAL experiment registry, optimistic revision locking, and atomic ledger store."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any


class RegistryRevisionConflictError(RuntimeError):
    """Raised when a registry commit or breaker trip targets an outdated revision."""

    def __init__(self, registry_id: str, expected_rev: int, current_rev: int) -> None:
        self.registry_id = registry_id
        self.expected_rev = expected_rev
        self.current_rev = current_rev
        super().__init__(
            f"STALE_REGISTRY_REVISION: {registry_id} expected={expected_rev} current={current_rev}"
        )


class RegistryHashMismatchError(ValueError):
    """Raised when downstream routing, breaker, or ledger uses an invalidated config_hash."""

    def __init__(self, active_hash: str, given_hash: str) -> None:
        self.active_hash = active_hash
        self.given_hash = given_hash
        super().__init__(f"STALE_CONFIG_HASH: active={active_hash} given={given_hash}")


def _epoch_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class LuthierRegistryStore:
    """Thread-safe SQLite WAL backing store for luthier experiment layers and circuit breakers."""

    def __init__(self, sqlite_target: str | Path = ":memory:") -> None:
        self.target = str(sqlite_target)
        self.read_only_fallback = False
        self.fallback_diagnostic: str | None = None
        self._guard = threading.RLock()
        self._db = self._connect_with_fallback(self.target)
        self._bootstrap_tables()

    def _connect_with_fallback(self, target: str) -> sqlite3.Connection:
        if target == ":memory:":
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.row_factory = sqlite3.Row
            return conn
        target_path = Path(target)
        try:
            parent_dir = target_path.parent
            if str(parent_dir) not in {".", ""}:
                parent_dir.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(target_path), check_same_thread=False, timeout=5.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            return conn
        except (OSError, sqlite3.Error) as err:
            self.read_only_fallback = True
            self.fallback_diagnostic = f"STORE_READONLY_FALLBACK: {type(err).__name__}: {err}"
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.row_factory = sqlite3.Row
            return conn

    def _bootstrap_tables(self) -> None:
        with self._guard:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS exp_registry_editions (
                    registry_id TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    spec_json TEXT NOT NULL,
                    overlap_conflicts_json TEXT NOT NULL,
                    committed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS exp_layer_windows (
                    layer_id TEXT PRIMARY KEY,
                    mutex_domain TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    effective_start INTEGER NOT NULL,
                    effective_end INTEGER NOT NULL,
                    tripped INTEGER NOT NULL,
                    revision INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ortho_route_cache (
                    route_key TEXT PRIMARY KEY,
                    config_hash TEXT NOT NULL,
                    decision_json TEXT NOT NULL,
                    stored_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS breaker_trip_history (
                    trip_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    registry_id TEXT NOT NULL,
                    layer_id TEXT NOT NULL,
                    trigger_rule TEXT NOT NULL,
                    rework_rate REAL NOT NULL,
                    rework_zscore REAL NOT NULL,
                    srm_chi2 REAL NOT NULL,
                    previous_hash TEXT NOT NULL,
                    new_hash TEXT NOT NULL,
                    tripped_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ab_assignment_ledger (
                    receipt_id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    status_code TEXT NOT NULL,
                    assignments_json TEXT NOT NULL,
                    rejected_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS registry_propagation_log (
                    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    registry_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    targets_json TEXT NOT NULL,
                    event_kind TEXT NOT NULL,
                    logged_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS monitoring_verdict_records (
                    verdict_id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    layer_id TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    station_id TEXT,
                    disposition TEXT NOT NULL,
                    review_required INTEGER NOT NULL,
                    release_evidence INTEGER NOT NULL,
                    preserved_disposition TEXT,
                    hold_reason_code TEXT,
                    record_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                """
            )
            self._db.commit()

    def close(self) -> None:
        with self._guard:
            self._db.close()

    def fetch_edition(self, registry_id: str = "workshop-soundpost-ab") -> dict[str, Any] | None:
        with self._guard:
            row = self._db.execute(
                "SELECT registry_id, revision, config_hash, spec_json, overlap_conflicts_json, committed_at "
                "FROM exp_registry_editions WHERE registry_id = ?",
                (registry_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "registry_id": row["registry_id"],
                "revision": int(row["revision"]),
                "config_hash": row["config_hash"],
                "spec": json.loads(row["spec_json"]),
                "overlap_conflicts": json.loads(row["overlap_conflicts_json"]),
                "committed_at": row["committed_at"],
            }

    def commit_edition(
        self,
        registry_id: str,
        expected_revision: int,
        config_hash: str,
        spec: dict[str, Any],
        overlap_conflicts: list[dict[str, Any]],
        propagation_targets: list[str],
        event_kind: str = "EDITION_PUBLISHED",
    ) -> dict[str, Any]:
        ts = _epoch_iso()
        with self._guard:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                cur = self._db.execute(
                    "SELECT revision, config_hash FROM exp_registry_editions WHERE registry_id = ?",
                    (registry_id,),
                ).fetchone()
                if cur is not None:
                    cur_rev = int(cur["revision"])
                    if cur_rev != expected_revision:
                        self._db.execute("ROLLBACK")
                        raise RegistryRevisionConflictError(registry_id, expected_revision, cur_rev)
                    next_rev = cur_rev + 1
                else:
                    if expected_revision not in (0, 1):
                        self._db.execute("ROLLBACK")
                        raise RegistryRevisionConflictError(registry_id, expected_revision, 0)
                    next_rev = max(1, expected_revision)

                enriched = dict(spec)
                enriched["registry_id"] = registry_id
                enriched["revision"] = next_rev
                enriched["config_hash"] = config_hash

                self._db.execute(
                    """
                    INSERT INTO exp_registry_editions
                    (registry_id, revision, config_hash, spec_json, overlap_conflicts_json, committed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(registry_id) DO UPDATE SET
                        revision = excluded.revision,
                        config_hash = excluded.config_hash,
                        spec_json = excluded.spec_json,
                        overlap_conflicts_json = excluded.overlap_conflicts_json,
                        committed_at = excluded.committed_at
                    """,
                    (
                        registry_id,
                        next_rev,
                        config_hash,
                        json.dumps(enriched, ensure_ascii=False),
                        json.dumps(overlap_conflicts, ensure_ascii=False),
                        ts,
                    ),
                )
                self._db.execute("DELETE FROM exp_layer_windows")
                for layer in enriched.get("layers") or ():
                    self._db.execute(
                        """
                        INSERT INTO exp_layer_windows
                        (layer_id, mutex_domain, priority, effective_start, effective_end, tripped, revision)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(layer["layer_id"]),
                            str(layer["mutex_domain"]),
                            int(layer["priority"]),
                            int(layer["effective_start"]),
                            int(layer["effective_end"]),
                            1 if layer.get("tripped") else 0,
                            next_rev,
                        ),
                    )
                evicted = self._db.execute(
                    "DELETE FROM ortho_route_cache WHERE config_hash != ?",
                    (config_hash,),
                ).rowcount
                self._db.execute(
                    """
                    INSERT INTO registry_propagation_log
                    (registry_id, revision, config_hash, targets_json, event_kind, logged_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (registry_id, next_rev, config_hash, json.dumps(propagation_targets), event_kind, ts),
                )
                self._db.commit()
            except RegistryRevisionConflictError:
                raise
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        return {
            "registry_id": registry_id,
            "revision": next_rev,
            "config_hash": config_hash,
            "evicted_cache_rows": int(evicted),
            "propagation_targets": list(propagation_targets),
            "committed_at": ts,
        }

    def save_route_cache(self, route_key: str, config_hash: str, decision: dict[str, Any]) -> None:
        ts = _epoch_iso()
        with self._guard:
            self._db.execute(
                """
                INSERT INTO ortho_route_cache (route_key, config_hash, decision_json, stored_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(route_key) DO UPDATE SET
                    config_hash = excluded.config_hash,
                    decision_json = excluded.decision_json,
                    stored_at = excluded.stored_at
                """,
                (route_key, config_hash, json.dumps(decision, ensure_ascii=False), ts),
            )
            self._db.commit()

    def load_route_cache(self, route_key: str, expected_hash: str) -> dict[str, Any] | None:
        with self._guard:
            row = self._db.execute(
                "SELECT config_hash, decision_json FROM ortho_route_cache WHERE route_key = ?",
                (route_key,),
            ).fetchone()
            if row is None or row["config_hash"] != expected_hash:
                return None
            return json.loads(row["decision_json"])

    def log_breaker_trip(
        self,
        registry_id: str,
        layer_id: str,
        trigger_rule: str,
        rework_rate: float,
        rework_zscore: float,
        srm_chi2: float,
        previous_hash: str,
        new_hash: str,
    ) -> None:
        with self._guard:
            self._db.execute(
                """
                INSERT INTO breaker_trip_history
                (registry_id, layer_id, trigger_rule, rework_rate, rework_zscore, srm_chi2, previous_hash, new_hash, tripped_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    registry_id,
                    layer_id,
                    trigger_rule,
                    rework_rate,
                    rework_zscore,
                    srm_chi2,
                    previous_hash,
                    new_hash,
                    _epoch_iso(),
                ),
            )
            self._db.commit()

    def append_assignment_receipt(
        self,
        receipt_id: str,
        batch_id: str,
        config_hash: str,
        revision: int,
        status_code: str,
        assignments: list[dict[str, Any]],
        rejected: list[dict[str, Any]],
    ) -> dict[str, Any]:
        ts = _epoch_iso()
        with self._guard:
            found = self._db.execute(
                "SELECT receipt_id, config_hash, revision, status_code, recorded_at "
                "FROM ab_assignment_ledger WHERE receipt_id = ?",
                (receipt_id,),
            ).fetchone()
            if found is not None:
                return {
                    "receipt_id": found["receipt_id"],
                    "config_hash": found["config_hash"],
                    "revision": int(found["revision"]),
                    "status_code": found["status_code"],
                    "replayed": True,
                    "recorded_at": found["recorded_at"],
                }
            self._db.execute(
                """
                INSERT INTO ab_assignment_ledger
                (receipt_id, batch_id, config_hash, revision, status_code, assignments_json, rejected_json, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt_id,
                    batch_id,
                    config_hash,
                    revision,
                    status_code,
                    json.dumps(assignments, ensure_ascii=False),
                    json.dumps(rejected, ensure_ascii=False),
                    ts,
                ),
            )
            self._db.commit()
        return {
            "receipt_id": receipt_id,
            "config_hash": config_hash,
            "revision": revision,
            "status_code": status_code,
            "replayed": False,
            "recorded_at": ts,
        }

    def query_ledger_receipts(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._guard:
            rows = self._db.execute(
                """
                SELECT receipt_id, batch_id, config_hash, revision, status_code,
                       assignments_json, rejected_json, recorded_at
                FROM ab_assignment_ledger
                ORDER BY recorded_at DESC, receipt_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [
                {
                    "receipt_id": r["receipt_id"],
                    "batch_id": r["batch_id"],
                    "config_hash": r["config_hash"],
                    "revision": int(r["revision"]),
                    "status_code": r["status_code"],
                    "assignments": json.loads(r["assignments_json"]),
                    "rejected": json.loads(r["rejected_json"]),
                    "recorded_at": r["recorded_at"],
                }
                for r in rows
            ]

    def query_trip_history(self) -> list[dict[str, Any]]:
        with self._guard:
            rows = self._db.execute(
                "SELECT trip_id, registry_id, layer_id, trigger_rule, rework_rate, "
                "rework_zscore, srm_chi2, previous_hash, new_hash, tripped_at "
                "FROM breaker_trip_history ORDER BY trip_id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def query_propagation_events(self) -> list[dict[str, Any]]:
        with self._guard:
            rows = self._db.execute(
                "SELECT seq_id, registry_id, revision, config_hash, targets_json, event_kind, logged_at "
                "FROM registry_propagation_log ORDER BY seq_id ASC"
            ).fetchall()
            return [
                {
                    "seq_id": int(r["seq_id"]),
                    "registry_id": r["registry_id"],
                    "revision": int(r["revision"]),
                    "config_hash": r["config_hash"],
                    "targets": json.loads(r["targets_json"]),
                    "event_kind": r["event_kind"],
                    "logged_at": r["logged_at"],
                }
                for r in rows
            ]

    def append_verdict_record(self, record: dict[str, Any]) -> dict[str, Any]:
        """Persist a consolidated stop/release/pending-review verdict record."""
        verdict_id = str(record["verdict_id"])
        ts = str(record.get("recorded_at") or _epoch_iso())
        with self._guard:
            found = self._db.execute(
                "SELECT verdict_id, recorded_at FROM monitoring_verdict_records WHERE verdict_id = ?",
                (verdict_id,),
            ).fetchone()
            if found is not None:
                return {"verdict_id": verdict_id, "recorded_at": found["recorded_at"], "replayed": True}
            self._db.execute(
                """
                INSERT INTO monitoring_verdict_records
                (verdict_id, batch_id, layer_id, scope, station_id, disposition,
                 review_required, release_evidence, preserved_disposition,
                 hold_reason_code, record_json, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    verdict_id,
                    str(record.get("batch_id", "")),
                    str(record.get("layer_id", "")),
                    str(record.get("scope", "fleet")),
                    record.get("station_id"),
                    str(record.get("disposition", "")),
                    1 if record.get("review_required") else 0,
                    1 if record.get("release_evidence") else 0,
                    record.get("preserved_disposition"),
                    record.get("hold_reason_code"),
                    json.dumps(record, ensure_ascii=False),
                    ts,
                ),
            )
            self._db.commit()
        return {"verdict_id": verdict_id, "recorded_at": ts, "replayed": False}

    def query_verdict_records(
        self,
        limit: int = 50,
        layer_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read back persisted verdict records (newest first)."""
        with self._guard:
            if layer_id is None:
                rows = self._db.execute(
                    """
                    SELECT verdict_id, batch_id, layer_id, scope, station_id, disposition,
                           review_required, release_evidence, preserved_disposition,
                           hold_reason_code, record_json, recorded_at
                    FROM monitoring_verdict_records
                    ORDER BY recorded_at DESC, verdict_id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = self._db.execute(
                    """
                    SELECT verdict_id, batch_id, layer_id, scope, station_id, disposition,
                           review_required, release_evidence, preserved_disposition,
                           hold_reason_code, record_json, recorded_at
                    FROM monitoring_verdict_records
                    WHERE layer_id = ?
                    ORDER BY recorded_at DESC, verdict_id DESC
                    LIMIT ?
                    """,
                    (layer_id, limit),
                ).fetchall()
            return [json.loads(r["record_json"]) for r in rows]

    def atomic_dump_json(self, destination: str | Path, content: dict[str, Any]) -> dict[str, Any]:
        dest = Path(destination)
        raw_text = json.dumps(content, ensure_ascii=False, indent=2)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix=".ab_export_", suffix=".tmp", dir=str(dest.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(raw_text)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_path, dest)
            except Exception:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
                raise
            return {"ok": True, "path": str(dest), "bytes": len(raw_text.encode("utf-8"))}
        except OSError as err:
            return {
                "ok": False,
                "path": str(dest),
                "reason_code": "EXPORT_PATH_NOT_WRITABLE",
                "error": f"{type(err).__name__}: {err}",
            }
