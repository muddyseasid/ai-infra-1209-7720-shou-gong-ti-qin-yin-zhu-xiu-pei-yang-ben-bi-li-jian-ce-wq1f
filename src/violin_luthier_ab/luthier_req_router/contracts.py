"""Data contracts for violin soundpost repair ticket intake and routing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

ACOUSTIC_FEATURES: tuple[str, ...] = (
    "wood_age_yrs",
    "top_plate_arch_mm",
    "humidity_pct",
    "string_tension_kg",
)

SUPPORTED_INSTRUMENTS: frozenset[str] = frozenset(
    {
        "violin",
        "viola",
        "baroque_violin",
    }
)


@dataclass(frozen=True)
class AcousticTicket:
    """Validated violin repair ticket ready for OOD check and orthogonal bucketing."""

    ticket_id: str
    client_id: str
    salt_entity_key: str
    instrument_type: str
    symptom_code: str
    acoustic_vector: tuple[float, ...]
    wolf_tone_priority: bool
    diagnostic_tags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "client_id": self.client_id,
            "salt_entity_key": self.salt_entity_key,
            "instrument_type": self.instrument_type,
            "symptom_code": self.symptom_code,
            "acoustic_vector": list(self.acoustic_vector),
            "wolf_tone_priority": self.wolf_tone_priority,
            "diagnostic_tags": list(self.diagnostic_tags),
        }


@dataclass(frozen=True)
class InvalidTicketRecord:
    """Quarantined repair ticket rejected during input validation."""

    ticket_id: str
    reason_code: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "reason_code": self.reason_code,
            "message": self.message,
        }


@dataclass(frozen=True)
class TicketRoutingBatch:
    """Output batch of validated acoustic tickets and rejected records."""

    dispatch_batch_id: str
    dispatch_epoch: int
    valid_tickets: tuple[AcousticTicket, ...]
    invalid_tickets: tuple[InvalidTicketRecord, ...] = field(default_factory=tuple)
    status_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "dispatch_batch_id": self.dispatch_batch_id,
            "dispatch_epoch": self.dispatch_epoch,
            "status_code": self.status_code,
            "valid_count": len(self.valid_tickets),
            "invalid_count": len(self.invalid_tickets),
            "valid_tickets": [t.to_dict() for t in self.valid_tickets],
            "invalid_tickets": [r.to_dict() for r in self.invalid_tickets],
        }
