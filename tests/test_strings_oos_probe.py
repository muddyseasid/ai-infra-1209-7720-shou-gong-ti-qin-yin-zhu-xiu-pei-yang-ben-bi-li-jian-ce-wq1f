"""Unit tests for strings_oos_probe shifted Softmax, ECE calibration, and OOD gating."""

import math
import unittest

from violin_luthier_ab.luthier_req_router import AcousticTicket
from violin_luthier_ab.strings_oos_probe import (
    evaluate_binary_ece,
    fit_temperature_scaling,
    probe_ticket_ood,
    screen_ticket_batch,
    stable_logsumexp,
    stable_softmax,
)


def _seed_cfg():
    return {
        "welford_eps": 1e-8,
        "temperature": 1.3,
        "ood_energy_threshold": -1.15,
        "max_acoustic_distance_sq": 16.0,
        "luthier_centroids": {
            "master_baroque": [0.2, 0.3, -0.1, 0.1],
            "symphonic_spruce": [0.6, -0.2, 0.4, 0.2],
            "wolf_tone_surgeon": [-0.3, 0.5, 0.2, -0.4],
        },
        "acoustic_norm_ref": {
            "wood_age_yrs": {"mean": 32.0, "std": 18.0},
            "top_plate_arch_mm": {"mean": 15.6, "std": 1.4},
            "humidity_pct": {"mean": 48.0, "std": 7.5},
            "string_tension_kg": {"mean": 23.5, "std": 2.8},
        },
    }


class TestStringsOosProbe(unittest.TestCase):
    def test_shifted_softmax_and_logsumexp_extreme_logits(self):
        # Naive exp(500) overflows to inf -> NaN; max-shifted version stays accurate.
        probs = stable_softmax([500.0, 499.0, -500.0], temperature=1.0)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=12)
        self.assertAlmostEqual(probs[0], math.e / (math.e + 1.0), places=12)

        lse = stable_logsumexp([-600.0, -600.0], temperature=1.0)
        self.assertAlmostEqual(lse, -600.0 + math.log(2.0), places=12)

    def test_temperature_calibration_and_ood_rejection(self):
        logits = [-3.2, -2.5, -1.7, -0.9, -0.3, 0.4, 1.1, 2.0, 2.8, 3.6] * 3
        labels = [0, 0, 1, 0, 1, 0, 1, 1, 0, 1] * 3
        cal = fit_temperature_scaling(logits, labels)
        self.assertLess(cal.calibrated_ece, cal.raw_ece)
        self.assertLess(cal.calibrated_nll, cal.raw_nll)

        cfg = _seed_cfg()
        normal_ticket = AcousticTicket(
            "T-IN", "c1", "c1:violin", "violin", "wolf_tone", (35.0, 15.6, 48.0, 23.5), True
        )
        ood_ticket = AcousticTicket(
            "T-OOD", "c2", "c2:violin", "violin", "crack", (1.0, 26.0, 92.0, 39.0), False
        )
        v_in = probe_ticket_ood(normal_ticket, cfg)
        v_ood = probe_ticket_ood(ood_ticket, cfg)
        self.assertFalse(v_in.is_ood)
        self.assertEqual(v_in.reason_code, "IN_DISTRIBUTION")
        self.assertTrue(v_ood.is_ood)
        self.assertEqual(v_ood.reason_code, "OOD_TICKET_REJECTED")

    def test_unsupported_instrument_triggers_ood_rejection(self):
        cfg = _seed_cfg()
        cello = AcousticTicket(
            "T-CELLO", "c3", "c3:electric_cello", "electric_cello", "buzz", (32.0, 15.6, 48.0, 23.5), False
        )
        verdict = probe_ticket_ood(cello, cfg)
        self.assertTrue(verdict.is_ood)
        self.assertEqual(verdict.reason_code, "OOD_TICKET_REJECTED")

    def test_screen_ticket_batch_separates_ood_from_in_dist(self):
        cfg = _seed_cfg()
        in_t = AcousticTicket("T-OK", "c1", "c1:violin", "violin", "wolf", (40.0, 15.5, 47.0, 23.2), True)
        ood_t = AcousticTicket("T-BAD", "c2", "c2:cello", "electric_cello", "buzz", (2.0, 25.0, 88.0, 38.0), False)
        kept, screening = screen_ticket_batch([in_t, ood_t], cfg)
        self.assertEqual([t.ticket_id for t in kept], ["T-OK"])
        self.assertEqual(screening.in_distribution_ids, ("T-OK",))
        self.assertEqual(len(screening.ood_rejected), 1)
        self.assertEqual(screening.status_code, "OK")

    def test_empty_ticket_batch_returns_explicit_status(self):
        kept, screening = screen_ticket_batch([], _seed_cfg())
        self.assertEqual(kept, ())
        self.assertEqual(screening.status_code, "EMPTY_TICKET_BATCH")

    def test_ece_empty_and_perfect_calibration(self):
        self.assertEqual(evaluate_binary_ece([], []), 0.0)
        self.assertAlmostEqual(evaluate_binary_ece([1.0, 0.0], [1, 0]), 0.0, places=12)
