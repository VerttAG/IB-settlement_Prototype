"""Compare booking allocations and period settlements in integer Rappen."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from explorer.chain_reader import PaymentRow, SettlementRow
from model import BookingRecord, Operator, SettlementEventType
from simulator.settlement import settlement_events_of


@dataclass(frozen=True)
class BookingCheck:
    booking_id: str
    status: str
    # Operator shares in (Vertt, SBB) order.
    expected: tuple[int, int] | None
    recorded: tuple[int, int] | None


def signed(payer: str, amount: int) -> int:
    """Positive means Vertt owes SBB."""
    return amount if payer == "Vertt" else -amount


def rappen(amount: Decimal) -> int:
    value = amount * 100
    if not value.is_finite() or value != value.to_integral_value():
        raise ValueError("Invalid CHF precision")
    return int(value)


def check_bookings(records: list[BookingRecord], events: list[SettlementRow],
                   settled: set[int]) -> list[BookingCheck]:
    by_id = {r.booking_id: r for r in records}
    if len(by_id) != len(records):
        raise ValueError("Duplicate booking ID in export")
    grouped = defaultdict(list)
    for event in events:
        grouped[event.booking_id].append(event)

    checks = []
    for booking_id, rows in grouped.items():
        record = by_id.get(booking_id)
        if record is None:
            checks.append(BookingCheck(booking_id, "Missing from export", None, None))
            continue

        # Customer money stays off chain. Only the B2B balance changes hands.
        fare = sum(e.amount_chf if e.event_type == SettlementEventType.B2C_PAYMENT else -e.amount_chf
                   for e in record.settlement_events
                   if e.event_type in (SettlementEventType.B2C_PAYMENT, SettlementEventType.REFUND))
        total = rappen(Decimal(fare))
        seller_share = total if record.booking.seller == Operator.VERTT else 0

        def shares(net: int) -> tuple[int, int]:
            vertt = seller_share - net
            return vertt, total - vertt

        summary = record.summary.settlement
        if summary.amount_chf and not summary.payer:
            raise ValueError("Missing settlement payer")
        expected = shares(signed(summary.payer, rappen(summary.amount_chf)) if summary.payer else 0)
        recorded = shares(sum(signed(e.payer, e.amount_rappen) for e in rows))
        reference = [(e.seq, e.event_type.value, e.payer.value, e.amount_rappen, e.refers_to_seq)
                     for e in settlement_events_of(record)]
        observed = sorted((e.seq, e.event_type, e.payer, e.amount_rappen, e.refers_to_seq) for e in rows)
        if (len(observed) < len(reference) and observed == reference[:len(observed)]
                and not any(e.period in settled for e in rows)):
            checks.append(BookingCheck(booking_id, "Pending", expected, None))
            continue
        if recorded != expected:
            status = "Split mismatch"
        elif observed != reference:
            status = "Event mismatch"
        else:
            status = "Matched"
        checks.append(BookingCheck(booking_id, status, expected, recorded))
    return checks


def payment_mismatches(events: list[SettlementRow], payments: list[PaymentRow],
                       decimals: int) -> list[tuple[PaymentRow, int]]:
    """Compare PeriodSettled amounts and direction with the period's recorded obligations."""
    nets = defaultdict(int)
    for event in events:
        nets[event.period] += signed(event.payer, event.amount_rappen)
    return [(p, nets[p.period]) for p in payments
            if signed(p.debtor, p.amount_rappen) != nets[p.period]
            or p.token_amount != abs(nets[p.period]) * 10 ** (decimals - 2)]
