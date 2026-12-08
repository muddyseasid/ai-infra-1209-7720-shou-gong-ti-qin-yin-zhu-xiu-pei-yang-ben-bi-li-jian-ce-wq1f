"""Validation and acoustic telemetry parsing for violin soundpost repair tickets."""

from __future__ import annotations

import math
from typing import Any

from violin_luthier_ab.luthier_req_router.contracts import (
    ACOUSTIC_FEATURES,
    SUPPORTED_INSTRUMENTS,
    AcousticTicket,
    InvalidTicketRecord,
    TicketRoutingBatch,
)


def _parse_finite_float(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


def _validate_single_ticket(
    raw: dict[str, Any],
    seen_ticket_ids: set[str],
) -> tuple[AcousticTicket | None, InvalidTicketRecord | None]:
    ticket_id = str(raw.get("ticket_id", "")).strip()
    if not ticket_id:
        return None, InvalidTicketRecord("", "MISSING_TICKET_ID", "ticket_id is required")
    if ticket_id in seen_ticket_ids:
        return None, InvalidTicketRecord(ticket_id, "DUPLICATE_TICKET_ID", f"duplicate ticket {ticket_id}")
    seen_ticket_ids.add(ticket_id)

    client_id = str(raw.get("client_id", "")).strip()
    if not client_id:
        return None, InvalidTicketRecord(ticket_id, "INVALID_TICKET_PARAM", "client_id is empty")

    instrument_type = str(raw.get("instrument_type", "violin")).strip().lower()
    symptom_code = str(raw.get("symptom_code", "general_soundpost_check")).strip().lower()

    parsed: dict[str, float] = {}
    for key in ACOUSTIC_FEATURES:
        val = _parse_finite_float(raw.get(key))
        if val is None:
            return None, InvalidTicketRecord(
                ticket_id,
                "INVALID_TICKET_PARAM",
                f"acoustic field '{key}' is invalid or non-finite: {raw.get(key)!r}",
            )
        parsed[key] = val

    if parsed["wood_age_yrs"] <= 0.0 or parsed["top_plate_arch_mm"] <= 0.0 or parsed["string_tension_kg"] <= 0.0:
        return None, InvalidTicketRecord(
            ticket_id,
            "INVALID_TICKET_PARAM",
            "wood_age_yrs, top_plate_arch_mm, and string_tension_kg must be positive",
        )
    if not (0.0 <= parsed["humidity_pct"] <= 100.0):
        return None, InvalidTicketRecord(
            ticket_id,
            "INVALID_TICKET_PARAM",
            "humidity_pct must lie in [0, 100]",
        )

    tags: list[str] = []
    if instrument_type not in SUPPORTED_INSTRUMENTS:
        tags.append("UNSUPPORTED_INSTRUMENT_PROFILE")
    if parsed["humidity_pct"] < 30.0 or parsed["humidity_pct"] > 75.0:
        tags.append("EXTREME_HUMIDITY_BAND")
    if parsed["string_tension_kg"] > 30.0:
        tags.append("HIGH_STRING_TENSION")

    wolf_priority = "wolf" in symptom_code
    salt_key = f"{client_id}:{instrument_type}"
    ticket = AcousticTicket(
        ticket_id=ticket_id,
        client_id=client_id,
        salt_entity_key=salt_key,
        instrument_type=instrument_type,
        symptom_code=symptom_code,
        acoustic_vector=(
            parsed["wood_age_yrs"],
            parsed["top_plate_arch_mm"],
            parsed["humidity_pct"],
            parsed["string_tension_kg"],
        ),
        wolf_tone_priority=wolf_priority,
        diagnostic_tags=tuple(tags),
    )
    return ticket, None


def prepare_repair_tickets(payload: dict[str, Any]) -> TicketRoutingBatch:
    """Parse and validate a batch of soundpost repair tickets."""
    batch_id = str(payload.get("dispatch_batch_id", "batch-default")).strip()
    dispatch_epoch = int(payload.get("dispatch_epoch", 0))
    raw_tickets = payload.get("tickets") or []

    seen: set[str] = set()
    valid: list[AcousticTicket] = []
    invalid: list[InvalidTicketRecord] = []

    for item in raw_tickets:
        if not isinstance(item, dict):
            invalid.append(InvalidTicketRecord("*", "MALFORMED_TICKET", "ticket record must be a mapping"))
            continue
        ticket, err = _validate_single_ticket(item, seen)
        if err is not None:
            invalid.append(err)
        elif ticket is not None:
            valid.append(ticket)

    status = "OK" if valid else "EMPTY_TICKET_BATCH"
    return TicketRoutingBatch(
        dispatch_batch_id=batch_id,
        dispatch_epoch=dispatch_epoch,
        valid_tickets=tuple(valid),
        invalid_tickets=tuple(invalid),
        status_code=status,
    )
