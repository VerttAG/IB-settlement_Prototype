import unittest
from threading import Event
from unittest.mock import Mock
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from model import Operator, SettlementEventType, load_bookings
from simulator.__main__ import replay_booking
from simulator.chain import RideHold
from simulator.settlement import net_rappen, settlement_events_of
from simulator.timeline import steps_from_records

DATA = Path(__file__).resolve().parent.parent / "data" / "26 booking exports for InnoBooster.json"


class TestSettlementStream(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = load_bookings(DATA)
        cls.events = {r.booking_id: settlement_events_of(r) for r in cls.records}

    def test_only_b2b_events(self):
        all_events = [e for evs in self.events.values() for e in evs]
        self.assertEqual(len(all_events), 42)
        self.assertTrue(all(e.payer in (Operator.VERTT, Operator.SBB) for e in all_events))

    def test_net_matches_export_summary(self):
        """The contract's per-booking net, computed the same way, equals summary.settlement."""
        for rec in self.records:
            s = rec.summary.settlement
            expected = 0 if s.payer is None else int(s.amount_chf * 100) * (1 if s.payer is Operator.VERTT else -1)
            self.assertEqual(net_rappen(self.events[rec.booking_id]), expected, rec.booking_id)

    def test_commission_follows_contract_rule(self):
        """5 % of the transfer, rounded half up, only on bookings Vertt sold (SettlementRegistry.commissionOf)."""
        for evs in self.events.values():
            by_seq = {e.seq: e for e in evs}
            for e in evs:
                if e.event_type is SettlementEventType.COMMISSION:
                    transfer = by_seq[e.refers_to_seq]
                    self.assertIs(transfer.event_type, SettlementEventType.B2B_TRANSFER)
                    self.assertIs(e.seller, Operator.VERTT)
                    expected = (Decimal(transfer.amount_rappen) * Decimal("0.05")).quantize(0, ROUND_HALF_UP)
                    self.assertEqual(e.amount_rappen, int(expected))

    def test_reversals_undo_an_earlier_event(self):
        for evs in self.events.values():
            by_seq = {e.seq: e for e in evs}
            for e in evs:
                if e.event_type is SettlementEventType.REVERSAL:
                    ref = by_seq[e.refers_to_seq]
                    self.assertLess(ref.seq, e.seq)
                    self.assertEqual(ref.amount_rappen, e.amount_rappen)
                    self.assertIsNot(ref.payer, e.payer)

    def test_seller_pays_the_transfer(self):
        for evs in self.events.values():
            for e in evs:
                if e.event_type is SettlementEventType.B2B_TRANSFER:
                    self.assertIs(e.payer, e.seller)

    def test_timeline_has_every_booking_once(self):
        steps = steps_from_records(self.records)
        self.assertEqual(len(steps), 26)
        self.assertEqual(sum(len(s.rides) for s in steps), 45)
        self.assertEqual(sum(len(s.events) for s in steps), 42)

    def test_resume_after_incomplete_ride(self):
        step = steps_from_records(self.records)[0]
        settlement = Mock()
        co2 = Mock()
        signer = object()
        settlement.is_recorded.side_effect = [False, True, True]
        settlement.ride_hold.side_effect = [
            RideHold(0, 2517, False, False),
            RideHold(0, 2517, True, False),
            RideHold(0, 2517, True, True),
        ]
        settlement.confirm_journey_completion.side_effect = [RuntimeError("confirmation failed"), Mock()]
        with self.assertRaisesRegex(RuntimeError, "confirmation failed"):
            replay_booking(step, co2, settlement, signer, 0, Event())
        settlement.fund_ride.assert_called_once()
        co2.sign_journey.assert_called_once_with(step.booking_id, step.rides)

        replay_booking(step, co2, settlement, signer, 0, Event())
        replay_booking(step, co2, settlement, signer, 0, Event())
        settlement.record_booking.assert_called_once_with(step.events)
        settlement.fund_ride.assert_called_once()
        co2.record_ride.assert_not_called()
        self.assertEqual(settlement.confirm_journey_completion.call_count, 2)
        settlement.confirm_journey_completion.assert_called_with(signer, step.booking_id, 0, co2.sign_journey.return_value)

    def test_paid_journey_without_settlement_uses_platform_confirmation(self):
        step = next(s for s in steps_from_records(self.records) if s.rides and not s.events)
        settlement, co2, signer = Mock(), Mock(), object()
        replay_booking(step, co2, settlement, signer, 0, Event())
        settlement.fund_ride.assert_not_called()
        co2.record_ride.assert_not_called()
        settlement.confirm_journey_completion.assert_called_once_with(
            signer, step.booking_id, None, co2.sign_journey.return_value
        )

    def test_standalone_registry_keeps_direct_reporting(self):
        step = steps_from_records(self.records)[0]
        co2 = Mock()
        co2.is_recorded.return_value = False
        replay_booking(step, co2, None, None, 0, Event())
        self.assertEqual(co2.record_ride.call_count, len(step.rides))
        co2.sign_journey.assert_not_called()

    def test_cancelled_booking_records_reversals_without_funding(self):
        step = next(s for s in steps_from_records(self.records) if s.events and not s.rides)
        settlement = Mock()
        settlement.is_recorded.return_value = False
        settlement.ride_hold.return_value = RideHold(0, 0, False, False)
        replay_booking(step, Mock(), settlement, object(), 0, Event())
        settlement.record_booking.assert_called_once_with(step.events)
        settlement.fund_ride.assert_not_called()
        settlement.confirm_journey_completion.assert_not_called()


if __name__ == "__main__":
    unittest.main()
