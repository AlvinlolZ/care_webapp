"""Exercise the booking routes and templates without a running server or MySQL."""
import asyncio
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from starlette.datastructures import FormData
from starlette.requests import Request

from app import routes_customer as customer


class RoomSelectionTests(unittest.TestCase):
    def setUp(self):
        self.request = Request({"type": "http", "headers": [], "session": {}})
        self.user = {"PASSENGER_ID": 1}
        self.rooms = [
            dict(ROOM_NO=n, TYPE_ID=n % 2, TYPE_NAME="Suite" if n % 2 else "Inside",
                 IS_FREE=True, BEDS=2, PRICE=100)
            for n in range(1029, 1038)
        ]
        self.room_ids = [1036, 1033, 1029, 1030, 1035, 1031, 1032, 1034]
        start = datetime.now() + timedelta(days=30)
        for name in ("queries", "db"):
            mock = patch.object(customer, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.queries.trip.return_value = dict(TRIP_ID=1, START_TIME=start, NIGHTS=7,
                                              END_TIME=start + timedelta(days=7), MIN_PRICE=100)
        self.queries.trip_rooms.return_value = self.rooms
        self.queries.rate_grid.return_value = [
            dict(TYPE_ID=i, TYPE_NAME=name, BATHS=1, PRICES={})
            for i, name in enumerate(["Inside", "Suite"])
        ]
        self.queries.trip_stops.return_value = []
        self.queries.packages.return_value = []
        self.db.query_one.return_value = {"BIRTH_DATE": date(1990, 1, 1)}

    def test_mixed_types_survive_refresh_and_review_with_one_guest_per_room(self):
        for size in (6, 7, 8):
            with self.subTest(size=size):
                ids = self.room_ids[:size]
                raw = ",".join(map(str, ids))
                sailing = customer.sailing(self.request, 1, self.user, adults="8", rooms=raw)
                self.assertIn(f'data-rooms="{raw}"', sailing.body.decode())
                self.assertTrue(sailing.context["ready"])
                review = customer.review_page(self.request, 1, self.user, adults="8", rooms=raw)
                self.assertEqual(review.status_code, 200)
                self.assertIn(f'name="rooms" value="{raw}"', review.body.decode())
                self.assertEqual(set(review.context["assign"]), set(ids))
                self.assertEqual(len(review.context["assign"]), 8)

    def test_invalid_selection_does_not_turn_into_a_smaller_booking(self):
        # Enough beds remain even if one room is taken or a malformed ID is ignored.
        self.rooms[0]["IS_FREE"] = False
        for raw in ("1030,1029", "1030,1031,1032", "1030,invalid", "1030,1030"):
            with self.subTest(raw=raw):
                review = customer.review_page(self.request, 1, self.user, adults="2", rooms=raw)
                self.assertEqual(review.status_code, 303)
                self.assertTrue(review.headers["location"].startswith("/sailing/1?"))
                form = FormData({"rooms": raw, "adults": "2"})
                with patch.object(customer, "checked_form", return_value=form):
                    response = asyncio.run(customer.review_submit(self.request, 1, self.user))
                self.assertEqual(response.status_code, 400)
                self.assertIn("Back to rooms", response.body.decode())
                self.db.run_with_retry.assert_not_called()
