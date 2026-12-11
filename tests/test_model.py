import json
import unittest
from decimal import Decimal
from pathlib import Path

from model import BookingStatus, SettlementEventType, load_bookings

DATA = Path(__file__).resolve().parent.parent / "data" / "26 booking exports for InnoBooster.json"


class TestModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = json.loads(DATA.read_text(encoding="utf-8"))
        cls.records = load_bookings(DATA)

    def test_loads_all_records(self):
        self.assertEqual(len(self.records), 26)

    def test_round_trip_matches_source(self):
        self.assertEqual([r.to_dict() for r in self.records], self.raw)

    def test_refunds_and_reversals_refer_to_existing_events(self):
        for r in self.records:
            ids = {e.event_id for e in r.settlement_events}
            for e in r.settlement_events:
                if e.event_type in (SettlementEventType.REFUND, SettlementEventType.REVERSAL):
                    self.assertIn(e.refers_to_event, ids, e.event_id)

    def test_cancelled_bookings_net_to_zero(self):
        for r in self.records:
            if r.booking.status is BookingStatus.CANCELLED:
                self.assertEqual(r.summary.settlement.amount_chf, Decimal(0), r.booking_id)


if __name__ == "__main__":
    unittest.main()
