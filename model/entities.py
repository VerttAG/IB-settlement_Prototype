"""Domain model for one booking record of the Vertt x SBB export (schema v2).

A record has four parts:
  summary            CO2 per operator and the net amount between Vertt and SBB
  booking            the customer-facing booking
  legs               the journey segments, in order
  settlement_events  every money movement, append-only

Money and CO2 values are ``Decimal`` so sums stay exact (JSON floats such as
50.4 are parsed through ``str`` to avoid binary rounding).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from .enums import (
    BookingStatus,
    BookingSystem,
    LegType,
    LoginMethod,
    Operator,
    Party,
    PaymentMethod,
    SettlementEventType,
    Travelcard,
)

SUPPORTED_SCHEMA_VERSION = "2"


def _dec(value: Any) -> Decimal:
    return Decimal(str(value))


def _num(value: Decimal) -> int | float:
    """Decimal back to a JSON number (int when it has no fraction)."""
    return int(value) if value == value.to_integral_value() else float(value)


# --------------------------------------------------------------------------- summary


@dataclass(frozen=True)
class Co2Summary:
    vertt_kg: Decimal
    sbb_kg: Decimal
    total_kg: Decimal

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Co2Summary:
        return cls(vertt_kg=_dec(d["vertt"]), sbb_kg=_dec(d["sbb"]), total_kg=_dec(d["total"]))

    def to_dict(self) -> dict[str, Any]:
        return {"vertt": _num(self.vertt_kg), "sbb": _num(self.sbb_kg), "total": _num(self.total_kg)}


@dataclass(frozen=True)
class NetSettlement:
    """Net amount one operator owes the other for this booking.

    ``payer`` and ``payee`` are None when nothing is owed (cancelled bookings,
    or journeys sold and run by a single operator).
    """

    payer: Operator | None
    payee: Operator | None
    amount_chf: Decimal

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> NetSettlement:
        return cls(
            payer=Operator(d["payer"]) if d["payer"] is not None else None,
            payee=Operator(d["payee"]) if d["payee"] is not None else None,
            amount_chf=_dec(d["amount_chf"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "payer": self.payer.value if self.payer else None,
            "payee": self.payee.value if self.payee else None,
            "amount_chf": _num(self.amount_chf),
        }


@dataclass(frozen=True)
class Summary:
    co2: Co2Summary
    settlement: NetSettlement

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Summary:
        return cls(co2=Co2Summary.from_dict(d["co2_kg"]), settlement=NetSettlement.from_dict(d["settlement"]))

    def to_dict(self) -> dict[str, Any]:
        return {"co2_kg": self.co2.to_dict(), "settlement": self.settlement.to_dict()}


# --------------------------------------------------------------------------- booking


@dataclass(frozen=True)
class Booking:
    booking_id: str
    system: BookingSystem
    status: BookingStatus
    customer: str  # pseudonymous id
    login_method: LoginMethod
    travelcard: Travelcard
    promo_percent: int
    promo_chf: Decimal
    payment_method: PaymentMethod
    booked_at: datetime
    total_chf: Decimal

    @property
    def seller(self) -> Operator:
        return Operator.VERTT if self.system is BookingSystem.VERTT else Operator.SBB

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Booking:
        return cls(
            booking_id=d["booking_id"],
            system=BookingSystem(d["system"]),
            status=BookingStatus(d["status"]),
            customer=d["customer"],
            login_method=LoginMethod(d["login_method"]),
            travelcard=Travelcard(d["travelcard"]),
            promo_percent=int(d["promo_percent"]),
            promo_chf=_dec(d["promo_chf"]),
            payment_method=PaymentMethod(d["payment_method"]),
            booked_at=datetime.fromisoformat(d["booked_at"]),
            total_chf=_dec(d["total_chf"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "booking_id": self.booking_id,
            "system": self.system.value,
            "status": self.status.value,
            "customer": self.customer,
            "login_method": self.login_method.value,
            "travelcard": self.travelcard.value,
            "promo_percent": self.promo_percent,
            "promo_chf": _num(self.promo_chf),
            "payment_method": self.payment_method.value,
            "booked_at": self.booked_at.isoformat(),
            "total_chf": _num(self.total_chf),
        }


# --------------------------------------------------------------------------- legs


@dataclass(frozen=True)
class Leg:
    seq: int
    operator: Operator
    type: LegType
    amount_chf: Decimal
    co2_kg: Decimal
    # Only present on legs a promo can apply to (Vertt rides).
    amount_before_promo_chf: Decimal | None = None

    @property
    def co2_grams(self) -> int:
        """CO2 in whole grams, the unit stored on chain by Co2Registry."""
        grams = self.co2_kg * 1000
        if grams != grams.to_integral_value():
            raise ValueError(f"co2_kg {self.co2_kg} has sub-gram precision")
        return int(grams)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Leg:
        before = d.get("amount_before_promo_chf")
        return cls(
            seq=int(d["seq"]),
            operator=Operator(d["operator"]),
            type=LegType(d["type"]),
            amount_chf=_dec(d["amount_chf"]),
            co2_kg=_dec(d["co2_kg"]),
            amount_before_promo_chf=_dec(before) if before is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"operator": self.operator.value, "type": self.type.value}
        if self.amount_before_promo_chf is not None:
            out["amount_before_promo_chf"] = _num(self.amount_before_promo_chf)
        out |= {"amount_chf": _num(self.amount_chf), "co2_kg": _num(self.co2_kg), "seq": self.seq}
        return out


# --------------------------------------------------------------------------- settlement events


@dataclass(frozen=True)
class SettlementEvent:
    event_id: str
    booking_id: str
    seq: int
    timestamp: datetime
    event_type: SettlementEventType
    payer: Party
    payee: Party
    amount_chf: Decimal
    reason: str
    # Set on refund / reversal events: the event_id being undone.
    refers_to_event: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SettlementEvent:
        return cls(
            event_id=d["event_id"],
            booking_id=d["booking_id"],
            seq=int(d["seq"]),
            timestamp=datetime.fromisoformat(d["timestamp"]),
            event_type=SettlementEventType(d["event_type"]),
            payer=Party(d["payer"]),
            payee=Party(d["payee"]),
            amount_chf=_dec(d["amount_chf"]),
            reason=d["reason"],
            refers_to_event=d.get("refers_to_event"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "booking_id": self.booking_id,
            "seq": self.seq,
            "timestamp": self.timestamp.isoformat(),
            "event_type": self.event_type.value,
            "payer": self.payer.value,
            "payee": self.payee.value,
            "amount_chf": _num(self.amount_chf),
            "reason": self.reason,
            "refers_to_event": self.refers_to_event,
        }


# --------------------------------------------------------------------------- record


@dataclass(frozen=True)
class BookingRecord:
    """One exported booking: the top-level JSON object."""

    schema_version: str
    summary: Summary
    booking: Booking
    legs: list[Leg] = field(default_factory=list)
    settlement_events: list[SettlementEvent] = field(default_factory=list)

    @property
    def booking_id(self) -> str:
        return self.booking.booking_id

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> BookingRecord:
        version = str(d["schema_version"])
        if version != SUPPORTED_SCHEMA_VERSION:
            raise ValueError(f"Unsupported schema_version {version!r}, expected {SUPPORTED_SCHEMA_VERSION!r}")
        return cls(
            schema_version=version,
            summary=Summary.from_dict(d["summary"]),
            booking=Booking.from_dict(d["booking"]),
            legs=sorted((Leg.from_dict(x) for x in d["legs"]), key=lambda leg: leg.seq),
            settlement_events=sorted(
                (SettlementEvent.from_dict(x) for x in d["settlement_events"]), key=lambda e: e.seq
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "summary": self.summary.to_dict(),
            "booking": self.booking.to_dict(),
            "legs": [leg.to_dict() for leg in self.legs],
            "settlement_events": [e.to_dict() for e in self.settlement_events],
        }
