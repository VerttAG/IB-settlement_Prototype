"""Turn the booking export into the B2B settlement events the simulator sends on chain."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from model import BookingRecord, Operator, SettlementEventType

# Matches SettlementRegistry.EventType. Customer payments and refunds stay off chain.
CHAIN_EVENT_TYPE = {
    SettlementEventType.B2B_TRANSFER: 0,
    SettlementEventType.COMMISSION: 1,
    SettlementEventType.REVERSAL: 2,
}


@dataclass(frozen=True)
class EventToRecord:
    booking_id: str
    seq: int
    event_type: SettlementEventType
    seller: Operator  # reports the event
    payer: Operator
    amount_rappen: int
    refers_to_seq: int  # 0 = none

    @property
    def chain_event_type(self) -> int:
        return CHAIN_EVENT_TYPE[self.event_type]

    @property
    def label(self) -> str:
        payee = Operator.SBB if self.payer is Operator.VERTT else Operator.VERTT
        ref = f", refers to ev{self.refers_to_seq}" if self.refers_to_seq else ""
        return (f"{self.booking_id} ev{self.seq} {self.event_type.value} "
                f"{self.payer.value}->{payee.value} CHF {Decimal(self.amount_rappen) / 100:.2f}{ref}")


def _rappen(amount_chf: Decimal) -> int:
    rappen = amount_chf * 100
    if rappen != rappen.to_integral_value():
        raise ValueError(f"amount {amount_chf} has sub-Rappen precision")
    return int(rappen)


def settlement_events_of(record: BookingRecord) -> list[EventToRecord]:
    """B2B events of one booking, in seq order, with the reference the contract expects.

    A commission refers to the transfer it is charged on (the export leaves this empty, but
    each booking has exactly one transfer). A reversal refers to the event it undoes.
    """
    events = record.settlement_events
    seq_of = {e.event_id: e.seq for e in events}
    transfers = [e.seq for e in events if e.event_type is SettlementEventType.B2B_TRANSFER]
    seller = record.booking.seller

    out = []
    for e in events:
        if e.event_type not in CHAIN_EVENT_TYPE:
            continue
        if e.event_type is SettlementEventType.B2B_TRANSFER:
            ref = 0
        elif e.event_type is SettlementEventType.COMMISSION:
            if len(transfers) != 1:
                raise ValueError(f"{record.booking_id}: commission needs exactly one transfer, found {transfers}")
            ref = transfers[0]
        else:
            ref = seq_of[e.refers_to_event]
        out.append(EventToRecord(
            booking_id=record.booking_id,
            seq=e.seq,
            event_type=e.event_type,
            seller=seller,
            payer=Operator(e.payer.value),
            amount_rappen=_rappen(e.amount_chf),
            refers_to_seq=ref,
        ))
    return out


def net_rappen(events: list[EventToRecord]) -> int:
    """Net in Rappen as the contract computes it: > 0 means Vertt owes SBB."""
    return sum(e.amount_rappen if e.payer is Operator.VERTT else -e.amount_rappen for e in events)
