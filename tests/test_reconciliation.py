import unittest
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

from explorer.chain_reader import PaymentRow, SettlementRow
from explorer.reconciliation import check_bookings, payment_mismatches
from model import load_bookings
from simulator.__main__ import DEFAULT_DATA
from simulator.settlement import settlement_events_of

NOW = datetime.now(timezone.utc)


def rows(record):
    return [SettlementRow(e.booking_id, e.seq, e.event_type.value, e.payer.value,
                          "SBB" if e.payer.value == "Vertt" else "Vertt",
                          e.amount_rappen, e.refers_to_seq, 1, "", "", 1, NOW)
            for e in settlement_events_of(record)]


class TestReconciliation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = load_bookings(DEFAULT_DATA)

    def test_export_with_commissions_and_reversals(self):
        events = [e for record in self.records for e in rows(record)]
        checks = check_bookings(self.records, events, {1})
        self.assertEqual(len(checks), len({e.booking_id for e in events}))
        self.assertEqual({c.status for c in checks}, {"Matched"})
        self.assertEqual(checks[0].recorded, (2523, 2517))
        self.assertIn((0, 0), [c.recorded for c in checks])

    def test_wrong_split_same_total(self):
        # SBB sells a CHF 100 booking and owes CHF 70 to Vertt.
        r = self.records[1]
        sale, transfer = r.settlement_events
        r = replace(r, summary=replace(r.summary, settlement=replace(r.summary.settlement, amount_chf=Decimal(70))),
                    settlement_events=[replace(sale, amount_chf=Decimal(100)), replace(transfer, amount_chf=Decimal(70))])
        event, = rows(r)
        check, = check_bookings([r], [replace(event, amount_rappen=6000)], set())
        self.assertEqual(check.status, "Split mismatch")
        self.assertEqual(check.expected, (7000, 3000))
        self.assertEqual(check.recorded, (6000, 4000))

    def test_demo_dataset_triggers_warning_before_and_after_settlement(self):
        record, = load_bookings(DEFAULT_DATA.with_name("demo-split-mismatch.json"))
        for settled in (set(), {1}):
            check, = check_bookings([record], rows(record), settled)
            self.assertEqual(check.booking_id, "DEMO-SPLIT-001")
            self.assertEqual(check.status, "Split mismatch")
            self.assertEqual(check.expected, (7000, 3000))
            self.assertEqual(check.recorded, (6000, 4000))

    def test_partial_replay_and_unknown_id(self):
        first = rows(self.records[0])[:1]
        self.assertEqual(check_bookings(self.records, [], set()), [])
        self.assertEqual(check_bookings(self.records, first, set())[0].status, "Pending")
        self.assertEqual(check_bookings(self.records, first, {1})[0].status, "Split mismatch")
        self.assertEqual(check_bookings([], first, set())[0].status, "Missing from export")

    def test_period_payment_direction_amount_and_token_units(self):
        events = rows(self.records[0]) + rows(self.records[1])
        payment = PaymentRow(1, "Vertt", "SBB", 1017, 10170000, "", "", 2, NOW)
        self.assertFalse(payment_mismatches(events, [payment], 6))
        for bad in (replace(payment, debtor="SBB", creditor="Vertt"),
                    replace(payment, amount_rappen=1016), replace(payment, token_amount=10170001)):
            self.assertEqual(payment_mismatches(events, [bad], 6), [(bad, 1017)])
