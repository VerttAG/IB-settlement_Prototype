"""The simulator's timeline: one step per booking, oldest first."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from model import BookingRecord, BookingStatus, load_bookings

from .rides import RideToRecord, rides_of
from .settlement import EventToRecord, settlement_events_of


@dataclass(frozen=True)
class BookingStep:
    """What the booking app sends on chain for one booking."""

    booking_id: str
    status: BookingStatus
    events: list[EventToRecord]  # B2B settlement events (incl. reversals if cancelled)
    rides: list[RideToRecord]  # CO2 of the completed rides (paid bookings only)

    @property
    def label(self) -> str:
        return f"{self.booking_id} ({self.status.value}, {len(self.events)} settlement events, {len(self.rides)} rides)"


def steps_from_records(records: list[BookingRecord]) -> list[BookingStep]:
    return [
        BookingStep(r.booking_id, r.booking.status, settlement_events_of(r), rides_of(r))
        for r in sorted(records, key=lambda r: r.booking.booked_at)
    ]


def load_steps(path: str | Path) -> list[BookingStep]:
    return steps_from_records(load_bookings(path))
