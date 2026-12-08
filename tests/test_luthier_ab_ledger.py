"""Unit tests for luthier_ab_ledger persistence, hash check, and readonly fallback."""

import json
import tempfile
import unittest
from pathlib import Path

from violin_luthier_ab.luthier_ab_ledger import (
    build_ledger_overview,
    export_ab_ledger_bundle,
    record_dispatch_outcome,
)
from violin_luthier_ab.luthier_store import LuthierRegistryStore, RegistryHashMismatchError
from violin_luthier_ab.soundpost_ortho_matrix.contracts import (
    LayerBucketDecision,
    OrthoMatrixOutcome,
)
from violin_luthier_ab.violin_exp_registry import ensure_initial_edition, trip_layer_circuit_breaker


def _seed_spec():
    return {
        "registry_id": "workshop-soundpost-ab",
        "layers": [
            {
                "layer_id": "l1",
                "layer_salt": "salt-l1",
                "mutex_domain": "dispatch_core",
                "priority": 100,
                "effective_start": 100,
                "effective_end": 5000,
                "active": True,
                "tripped": False,
                "fallback_arm": "ctrl",
                "arms": [{"arm_id": "ctrl", "weight": 0.5}, {"arm_id": "treat", "weight": 0.5}],
            }
        ],
    }


def _outcome(config_hash: str, revision: int, batch_id: str = "b1") -> OrthoMatrixOutcome:
    return OrthoMatrixOutcome(
        batch_id=batch_id,
        config_hash=config_hash,
        revision=revision,
        decisions=(
            LayerBucketDecision("T-1", "l1", "dispatch_core", "treat", 5120, False, "ASSIGNED_ORTHOGONAL"),
        ),
        status_code="OK",
    )


class TestLuthierAbLedger(unittest.TestCase):
    def test_record_and_idempotent_replay(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = LuthierRegistryStore(Path(tmpdir) / "ab.sqlite")
            try:
                ed = ensure_initial_edition(store, _seed_spec())
                out = _outcome(ed.config_hash, ed.revision)
                r1 = record_dispatch_outcome(store, out)
                r2 = record_dispatch_outcome(store, out)
                self.assertFalse(r1.replayed)
                self.assertTrue(r2.replayed)
                self.assertEqual(r1.receipt_id, r2.receipt_id)
                self.assertFalse(r1.read_only_fallback)
            finally:
                store.close()

    def test_rejects_stale_config_hash_after_breaker_trip(self):
        store = LuthierRegistryStore(":memory:")
        try:
            ed1 = ensure_initial_edition(store, _seed_spec())
            stale_outcome = _outcome(ed1.config_hash, ed1.revision)
            trip_layer_circuit_breaker(store, "workshop-soundpost-ab", "l1", "SRM_CHI2_BREACH", 0.05, 0.2, 24.0)

            with self.assertRaises(RegistryHashMismatchError):
                record_dispatch_outcome(store, stale_outcome)
        finally:
            store.close()

    def test_non_writable_path_falls_back_to_memory_store(self):
        # Regular file acts as parent blocker so mkdir/open fails reliably even under root in Docker.
        with tempfile.TemporaryDirectory() as tmpdir:
            blocker_file = Path(tmpdir) / "blocker_file"
            blocker_file.write_text("file-blocking-directory", encoding="utf-8")

            store = LuthierRegistryStore(blocker_file / "nested.sqlite")
            try:
                self.assertTrue(store.read_only_fallback)
                self.assertIn("STORE_READONLY_FALLBACK", store.fallback_diagnostic or "")

                ed = ensure_initial_edition(store, _seed_spec())
                rec = record_dispatch_outcome(store, _outcome(ed.config_hash, ed.revision))
                self.assertTrue(rec.read_only_fallback)

                exp = export_ab_ledger_bundle(store, blocker_file / "bundle.json")
                self.assertFalse(exp.ok)
                self.assertEqual(exp.reason_code, "EXPORT_PATH_NOT_WRITABLE")
            finally:
                store.close()

    def test_atomic_export_bundle_contains_trips_and_receipts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            store = LuthierRegistryStore(Path(tmpdir) / "ab.sqlite")
            try:
                ed1 = ensure_initial_edition(store, _seed_spec())
                record_dispatch_outcome(store, _outcome(ed1.config_hash, ed1.revision, batch_id="b1"))
                rec2 = trip_layer_circuit_breaker(
                    store, "workshop-soundpost-ab", "l1", "CRITICAL_REWORK_RATE_BREACH", 0.22, 4.1, 0.5
                )
                record_dispatch_outcome(store, _outcome(rec2.edition.config_hash, rec2.edition.revision, batch_id="b2"))

                bundle_path = Path(tmpdir) / "exports" / "ab_bundle.json"
                exp = export_ab_ledger_bundle(store, bundle_path)
                self.assertTrue(exp.ok)
                self.assertEqual(exp.exported_receipts, 2)
                self.assertEqual(exp.exported_trips, 1)

                data = json.loads(bundle_path.read_text(encoding="utf-8"))
                self.assertEqual(len(data["breaker_trips"]), 1)
                self.assertEqual(len(data["receipts"]), 2)
            finally:
                store.close()

    def test_build_ledger_overview_aggregates_rejected_counts(self):
        store = LuthierRegistryStore(":memory:")
        try:
            ed = ensure_initial_edition(store, _seed_spec())
            record_dispatch_outcome(
                store,
                _outcome(ed.config_hash, ed.revision),
                rejected_tickets=[{"ticket_id": "T-OOD-1", "reason_code": "OOD_TICKET_REJECTED"}],
            )
            ov = build_ledger_overview(store)
            self.assertEqual(ov.total_receipts, 1)
            self.assertEqual(ov.total_assignments, 1)
            self.assertEqual(ov.total_rejected_ood, 1)
        finally:
            store.close()

    def test_empty_ledger_overview_defaults(self):
        store = LuthierRegistryStore(":memory:")
        try:
            ov = build_ledger_overview(store)
            self.assertEqual(ov.total_receipts, 0)
            self.assertEqual(ov.total_breaker_trips, 0)
            self.assertEqual(ov.active_hashes_seen, ())
        finally:
            store.close()
