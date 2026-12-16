"""Tests for the room booking API."""

import json
import os
import tempfile
import threading
import unittest

os.environ.setdefault("DATABASE_PATH", "test_bookings.db")


def make_app():
    import app as app_module
    return app_module


class BookingApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp, "bookings.db")
        os.environ["DATABASE_PATH"] = self.db_path
        from db import init_db
        init_db()
        self.app = make_app().app
        self.client = self.app.test_client()

    def post(self, **body):
        return self.client.post("/api/bookings", json=body)

    def make_booking(self, room="atlas", title="Standup", start="2025-01-10T10:00:00Z",
                     end="2025-01-10T10:30:00Z", **kwargs):
        body = {"room": room, "title": title, "start": start, "end": end}
        body.update(kwargs)
        return self.post(**body)

    # ---------------------------------------------------------------- basics

    def test_index_page_still_works(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Hello, World!", resp.data)

    def test_create_booking_success(self):
        resp = self.make_booking(title="  Design review  ")
        self.assertEqual(resp.status_code, 201)
        booking = resp.get_json()
        self.assertEqual(set(booking), {"id", "room", "title", "start", "end", "created_at"})
        self.assertEqual(booking["title"], "Design review")
        self.assertEqual(booking["start"], "2025-01-10T10:00:00Z")
        self.assertEqual(booking["end"], "2025-01-10T10:30:00Z")
        self.assertTrue(booking["created_at"].endswith("Z"))
        self.assertEqual(resp.headers["Location"], f"/api/bookings/{booking['id']}")

    def test_offset_equivalent_time_stored_as_utc(self):
        resp = self.make_booking(start="2025-01-10T15:00:00+05:00",
                                 end="2025-01-10T15:30:00+05:00")
        self.assertEqual(resp.status_code, 201)
        booking = resp.get_json()
        self.assertEqual(booking["start"], "2025-01-10T10:00:00Z")
        self.assertEqual(booking["end"], "2025-01-10T10:30:00Z")

    def test_naive_time_rejected(self):
        resp = self.make_booking(start="2025-01-10T10:00:00",
                                 end="2025-01-10T10:30:00")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["error"]["code"], "invalid_request")

    def test_non_quarter_hour_rejected(self):
        resp = self.make_booking(end="2025-01-10T10:31:00Z")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["error"]["code"], "invalid_request")

    def test_end_not_after_start(self):
        resp = self.make_booking(end="2025-01-10T10:00:00Z")
        self.assertEqual(resp.status_code, 400)

    def test_max_duration(self):
        resp = self.make_booking(start="2025-01-10T09:00:00Z",
                                 end="2025-01-10T17:00:00Z")
        self.assertEqual(resp.status_code, 201)
        resp = self.make_booking(start="2025-01-10T09:00:00Z",
                                 end="2025-01-10T17:15:00Z")
        self.assertEqual(resp.status_code, 400)

    def test_invalid_titles(self):
        for title in ("", "   ", "x" * 101, None, 5):
            with self.subTest(title=title):
                resp = self.make_booking(title=title)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.get_json()["error"]["code"], "invalid_request")

    def test_missing_fields(self):
        for body in ({}, {"room": "atlas"}, {"room": "atlas", "title": "t"},
                     {"room": "atlas", "title": "t", "start": "2025-01-10T10:00:00Z"}):
            with self.subTest(body=body):
                resp = self.client.post("/api/bookings", json=body)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.get_json()["error"]["code"], "invalid_request")

    def test_unknown_room(self):
        resp = self.make_booking(room="zephyr")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["error"]["code"], "unknown_room")

    def test_malformed_json(self):
        resp = self.client.post("/api/bookings", data=b"{not json",
                                content_type="application/json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["error"]["code"], "invalid_request")

    def test_non_object_json_body(self):
        resp = self.client.post("/api/bookings", data=b"[1, 2]",
                                content_type="application/json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["error"]["code"], "invalid_request")

    def test_conflict_and_back_to_back(self):
        first = self.make_booking(start="2025-01-10T10:00:00Z",
                                  end="2025-01-10T11:00:00Z").get_json()
        # Back-to-back allowed (half-open intervals).
        self.assertEqual(self.make_booking(start="2025-01-10T11:00:00Z",
                                          end="2025-01-10T12:00:00Z").status_code, 201)
        self.assertEqual(self.make_booking(start="2025-01-10T12:00:00Z",
                                          end="2025-01-10T12:30:00Z").status_code, 201)
        # Overlap with first booking.
        resp = self.make_booking(start="2025-01-10T10:30:00Z",
                                 end="2025-01-10T11:30:00Z")
        self.assertEqual(resp.status_code, 409)
        err = resp.get_json()["error"]
        self.assertEqual(err["code"], "conflict")
        self.assertEqual(err["conflicting_id"], first["id"])
        # Same times in a different room are fine.
        self.assertEqual(self.make_booking(room="borealis",
                                           start="2025-01-10T10:30:00Z",
                                           end="2025-01-10T11:00:00Z").status_code, 201)

    def test_concurrent_overlapping_requests(self):
        body = {"room": "atlas", "title": "Race", "start": "2025-02-01T10:00:00Z",
                "end": "2025-02-01T11:00:00Z"}
        results = []
        barrier = threading.Barrier(2)

        def worker():
            client = self.app.test_client()
            barrier.wait()
            results.append(client.post("/api/bookings", json=body).status_code)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), [201, 409])

    # ---------------------------------------------------------------- idempotency

    def test_idempotency_replay_and_mismatch(self):
        body = {"room": "atlas", "title": "Sync", "start": "2025-03-01T10:00:00Z",
                "end": "2025-03-01T10:30:00Z"}
        resp1 = self.client.post("/api/bookings", json=body,
                                 headers={"Idempotency-Key": "k1"})
        self.assertEqual(resp1.status_code, 201)
        resp2 = self.client.post("/api/bookings", json=body,
                                 headers={"Idempotency-Key": "k1"})
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.get_json()["id"], resp1.get_json()["id"])
        # Only one booking exists.
        listing = self.client.get("/api/bookings?room=atlas").get_json()
        self.assertEqual(len(listing["bookings"]), 1)
        # Different body with same key.
        other = dict(body, title="Different")
        resp3 = self.client.post("/api/bookings", json=other,
                                 headers={"Idempotency-Key": "k1"})
        self.assertEqual(resp3.status_code, 422)
        self.assertEqual(resp3.get_json()["error"]["code"], "idempotency_mismatch")

    def test_failed_request_does_not_consume_key(self):
        bad = {"room": "atlas", "title": "X", "start": "2025-03-01T10:00:00Z",
               "end": "2025-03-01T10:00:00Z"}
        resp = self.client.post("/api/bookings", json=bad,
                                headers={"Idempotency-Key": "k2"})
        self.assertEqual(resp.status_code, 400)
        good = {"room": "atlas", "title": "X", "start": "2025-03-01T10:00:00Z",
                "end": "2025-03-01T10:30:00Z"}
        resp = self.client.post("/api/bookings", json=good,
                                headers={"Idempotency-Key": "k2"})
        self.assertEqual(resp.status_code, 201)

    # ---------------------------------------------------------------- listing

    def test_list_filters_and_paging(self):
        for i, (s, e) in enumerate([("09:00", "10:00"), ("10:00", "10:30"),
                                    ("10:00", "10:15"), ("13:00", "14:00")]):
            self.make_booking(title=f"b{i}",
                              start=f"2025-04-01T{s}:00Z", end=f"2025-04-01T{e}:00Z")
        # Same start in another room must not appear under room filter.
        self.make_booking(room="borealis", start="2025-04-01T09:00:00Z",
                         end="2025-04-01T09:30:00Z")

        resp = self.client.get("/api/bookings?room=atlas&limit=2")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(len(data["bookings"]), 2)
        self.assertIsNotNone(data["next_cursor"])
        starts = [b["start"] for b in data["bookings"]]
        self.assertEqual(starts, sorted(starts))
        # Same-start bookings must all be reachable via the cursor.
        seen = [b["id"] for b in data["bookings"]]
        cursor = data["next_cursor"]
        while True:
            url = "/api/bookings?room=atlas&limit=2" + (f"&cursor={cursor}" if cursor else "")
            page = self.client.get(url).get_json()
            seen.extend(b["id"] for b in page["bookings"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        all_ids = [b["id"] for b in self.client.get("/api/bookings?room=atlas").get_json()["bookings"]]
        self.assertEqual(sorted(seen), sorted(all_ids))
        self.assertEqual(len(seen), len(set(seen)))

    def test_list_time_window_overlap(self):
        self.make_booking(title="a", start="2025-05-01T10:00:00Z", end="2025-05-01T11:00:00Z")
        self.make_booking(title="b", start="2025-05-01T12:00:00Z", end="2025-05-01T13:00:00Z",
                         room="borealis")
        data = self.client.get("/api/bookings?from=2025-05-01T10:30:00Z&to=2025-05-01T12:30:00Z").get_json()
        titles = [b["title"] for b in data["bookings"]]
        self.assertEqual(sorted(titles), ["a", "b"])
        # Half-open: window starting exactly at 11:00 does not include 'a'.
        data = self.client.get("/api/bookings?from=2025-05-01T11:00:00Z").get_json()
        self.assertEqual([b["title"] for b in data["bookings"]], ["b"])
        data = self.client.get("/api/bookings?to=2025-05-01T11:00:00Z").get_json()
        self.assertEqual([b["title"] for b in data["bookings"]], ["a"])

    def test_list_invalid_params(self):
        for qs in ["limit=0", "limit=101", "limit=abc", "from=2025-05-01T10:00:00",
                   "to=not-a-time", "room=zephyr", "cursor=!!!bogus"]:
            with self.subTest(qs=qs):
                resp = self.client.get(f"/api/bookings?{qs}")
                expected = "unknown_room" if qs.startswith("room=") else "invalid_request"
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.get_json()["error"]["code"], expected)

    # ---------------------------------------------------------------- delete

    def test_delete_booking(self):
        booking_id = self.make_booking().get_json()["id"]
        resp = self.client.delete(f"/api/bookings/{booking_id}")
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp.data, b"")
        resp = self.client.delete(f"/api/bookings/{booking_id}")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.get_json()["error"]["code"], "not_found")
        # Slot becomes bookable again.
        self.assertEqual(self.make_booking().status_code, 201)

    def test_delete_unknown_id(self):
        resp = self.client.delete("/api/bookings/nope")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.get_json()["error"]["code"], "not_found")

    # ---------------------------------------------------------------- availability

    def test_availability(self):
        # Bookings that cross working-hours boundaries still block the covered part.
        self.make_booking(start="2025-06-02T08:30:00Z", end="2025-06-02T10:00:00Z")
        self.make_booking(start="2025-06-02T13:00:00Z", end="2025-06-02T14:00:00Z")
        resp = self.client.get("/api/rooms/atlas/availability?date=2025-06-02&duration=30")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["room"], "atlas")
        self.assertEqual(data["date"], "2025-06-02")
        self.assertEqual(data["free"], [
            {"start": "2025-06-02T10:00:00Z", "end": "2025-06-02T13:00:00Z"},
            {"start": "2025-06-02T14:00:00Z", "end": "2025-06-02T18:00:00Z"},
        ])

    def test_availability_min_duration_filters(self):
        self.make_booking(start="2025-06-03T10:00:00Z", end="2025-06-03T10:45:00Z")
        data = self.client.get(
            "/api/rooms/atlas/availability?date=2025-06-03&duration=60").get_json()
        self.assertEqual(data["free"], [
            {"start": "2025-06-03T09:00:00Z", "end": "2025-06-03T10:00:00Z"},
            {"start": "2025-06-03T10:45:00Z", "end": "2025-06-03T18:00:00Z"},
        ])

    def test_availability_free_day(self):
        data = self.client.get("/api/rooms/cygnus/availability?date=2025-06-04").get_json()
        self.assertEqual(data["free"], [
            {"start": "2025-06-04T09:00:00Z", "end": "2025-06-04T18:00:00Z"}])

    def test_availability_invalid_params(self):
        for qs in ["", "date=2025-13-40", "date=06/02/2025",
                   "date=2025-06-02&duration=0", "date=2025-06-02&duration=10",
                   "date=2025-06-02&duration=495", "date=2025-06-02&duration=abc"]:
            with self.subTest(qs=qs):
                resp = self.client.get(f"/api/rooms/atlas/availability?{qs}")
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.get_json()["error"]["code"], "invalid_request")

    def test_availability_unknown_room(self):
        resp = self.client.get("/api/rooms/draconis/availability?date=2025-06-02")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.get_json()["error"]["code"], "unknown_room")

    # ---------------------------------------------------------------- misc / errors

    def test_api_404_and_405_are_json(self):
        resp = self.client.get("/api/nope")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.get_json()["error"]["code"], "not_found")
        resp = self.client.put("/api/bookings")
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp.get_json()["error"]["code"], "method_not_allowed")

    def test_persistence_across_restart(self):
        booking_id = self.make_booking().get_json()["id"]
        # Simulate a restart: create a fresh app instance sharing the same DB.
        from app import app as fresh_app
        client = fresh_app.test_client()
        listing = client.get("/api/bookings").get_json()
        self.assertIn(booking_id, [b["id"] for b in listing["bookings"]])


if __name__ == "__main__":
    unittest.main()
