import unittest
from pathlib import Path

from model import BookingStatus, load_bookings
from simulator.rides import rides_from_records

DATA = Path(__file__).resolve().parent.parent / "data" / "26 booking exports for InnoBooster.json"


class TestRideStream(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = load_bookings(DATA)
        cls.rides = rides_from_records(cls.records)

    def test_only_paid_bookings(self):
        cancelled = {r.booking_id for r in self.records if r.booking.status is BookingStatus.CANCELLED}
        self.assertTrue(cancelled)
        self.assertFalse(cancelled & {ride.booking_id for ride in self.rides})

    def test_every_leg_of_paid_bookings_once(self):
        expected = sum(len(r.legs) for r in self.records if r.booking.status is BookingStatus.PAID)
        self.assertEqual(len(self.rides), expected)
        self.assertEqual(len({(r.booking_id, r.leg_seq) for r in self.rides}), expected)

    def test_ordered_by_booking_time_then_leg(self):
        keys = [(r.booked_at, r.booking_id, r.leg_seq) for r in self.rides]
        self.assertEqual(keys, sorted(keys))

    def test_co2_sums_match_export_summary(self):
        for rec in self.records:
            if rec.booking.status is BookingStatus.PAID:
                grams = sum(r.co2_grams for r in self.rides if r.booking_id == rec.booking_id)
                self.assertEqual(grams, int(rec.summary.co2.total_kg * 1000), rec.booking_id)


if __name__ == "__main__":
    unittest.main()
