"""Unit tests for luthier_req_router ticket validation and acoustic parsing."""

import unittest

from violin_luthier_ab.luthier_req_router import ACOUSTIC_FEATURES, prepare_repair_tickets


def _ticket(tid: str = "T-01", **overrides):
    base = {
        "ticket_id": tid,
        "client_id": "player-01",
        "instrument_type": "violin",
        "symptom_code": "wolf_tone_g_string",
        "wood_age_yrs": 40.0,
        "top_plate_arch_mm": 15.6,
        "humidity_pct": 48.0,
        "string_tension_kg": 23.5,
    }
    base.update(overrides)
    return base


class TestLuthierReqRouter(unittest.TestCase):
    def test_valid_ticket_extracts_acoustic_vector_and_salt_key(self):
        batch = prepare_repair_tickets(
            {"dispatch_batch_id": "b1", "dispatch_epoch": 1000, "tickets": [_ticket()]}
        )
        self.assertEqual(batch.status_code, "OK")
        self.assertEqual(len(batch.valid_tickets), 1)
        t = batch.valid_tickets[0]
        self.assertEqual(len(t.acoustic_vector), len(ACOUSTIC_FEATURES))
        self.assertEqual(t.salt_entity_key, "player-01:violin")
        self.assertTrue(t.wolf_tone_priority)

    def test_quarantines_duplicate_and_missing_client_tickets(self):
        batch = prepare_repair_tickets(
            {
                "dispatch_batch_id": "b2",
                "dispatch_epoch": 1000,
                "tickets": [
                    _ticket("T-01"),
                    _ticket("T-01"),
                    _ticket("T-02", client_id=""),
                ],
            }
        )
        self.assertEqual(len(batch.valid_tickets), 1)
        self.assertEqual([r.reason_code for r in batch.invalid_tickets], ["DUPLICATE_TICKET_ID", "INVALID_TICKET_PARAM"])

    def test_quarantines_nan_and_out_of_range_humidity(self):
        batch = prepare_repair_tickets(
            {
                "dispatch_batch_id": "b3",
                "dispatch_epoch": 1000,
                "tickets": [
                    _ticket("T-NAN", top_plate_arch_mm="NaN"),
                    _ticket("T-HUM", humidity_pct=120.0),
                    _ticket("T-NEG", wood_age_yrs=-3.0),
                ],
            }
        )
        self.assertEqual(batch.status_code, "EMPTY_TICKET_BATCH")
        self.assertEqual(len(batch.invalid_tickets), 3)
        self.assertTrue(all(r.reason_code == "INVALID_TICKET_PARAM" for r in batch.invalid_tickets))

    def test_flags_unsupported_instrument_and_extreme_humidity(self):
        batch = prepare_repair_tickets(
            {
                "dispatch_batch_id": "b4",
                "dispatch_epoch": 1000,
                "tickets": [_ticket("T-CELLO", instrument_type="electric_cello", humidity_pct=85.0, string_tension_kg=35.0)],
            }
        )
        tags = batch.valid_tickets[0].diagnostic_tags
        self.assertIn("UNSUPPORTED_INSTRUMENT_PROFILE", tags)
        self.assertIn("EXTREME_HUMIDITY_BAND", tags)
        self.assertIn("HIGH_STRING_TENSION", tags)

    def test_rejects_boolean_and_non_dict_entries(self):
        batch = prepare_repair_tickets(
            {
                "dispatch_batch_id": "b5",
                "dispatch_epoch": 1000,
                "tickets": ["not-a-dict", _ticket("T-BOOL", string_tension_kg=True)],
            }
        )
        self.assertEqual(batch.status_code, "EMPTY_TICKET_BATCH")
        self.assertEqual([r.reason_code for r in batch.invalid_tickets], ["MALFORMED_TICKET", "INVALID_TICKET_PARAM"])

    def test_empty_ticket_list_returns_explicit_empty_code(self):
        batch = prepare_repair_tickets({"dispatch_batch_id": "b6", "dispatch_epoch": 1000, "tickets": []})
        self.assertEqual(batch.status_code, "EMPTY_TICKET_BATCH")
        self.assertEqual(len(batch.valid_tickets), 0)
