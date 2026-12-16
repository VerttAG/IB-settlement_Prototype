"""Turn the booking export into the stream of rides the simulator sends on chain."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from model import BookingRecord, BookingStatus, LegType, Operator, load_bookings

# Matches Co2Registry.LegType
CHAIN_LEG_TYPE = {LegType.TRAIN: 0, LegType.VERTT_RIDE: 1}


@dataclass(frozen=True)
class RideToRecord:
    booking_id: str
    leg_seq: int
    operator: Operator
    leg_type: LegType
    co2_grams: int
    booked_at: int  # unix seconds

    @property
    def label(self) -> str:
        return f"{self.booking_id} leg {self.leg_seq} ({self.operator.value} {self.leg_type.value}, {self.co2_grams} g)"


def rides_of(record: BookingRecord) -> list[RideToRecord]:
    """Rides of one booking, legs in order; none if the booking is not paid (stand-in for 'completed')."""
    if record.booking.status is not BookingStatus.PAID:
        return []
    return [
        RideToRecord(
            booking_id=record.booking_id,
            leg_seq=leg.seq,
            operator=leg.operator,
            leg_type=leg.type,
            co2_grams=leg.co2_grams,
            booked_at=int(record.booking.booked_at.timestamp()),
        )
        for leg in record.legs
    ]


def rides_from_records(records: list[BookingRecord]) -> list[RideToRecord]:
    """Rides of paid bookings, oldest booking first, legs in order."""
    return [ride for r in sorted(records, key=lambda r: r.booking.booked_at) for ride in rides_of(r)]


def load_rides(path: str | Path) -> list[RideToRecord]:
    return rides_from_records(load_bookings(path))
