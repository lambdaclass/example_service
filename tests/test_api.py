import json
import os
import tempfile
import threading

import pytest

from room_booking.api import create_app
from room_booking.storage import BookingStore


@pytest.fixture
def store(tmp_path):
    return BookingStore(os.path.join(str(tmp_path), "test.db"))


@pytest.fixture
def client(store):
    app = create_app(store)
    app.config["TESTING"] = True
    return app.test_client()


def booking_body(room="atlas", title="Standup", start="2026-01-05T10:00:00Z",
                 end="2026-01-05T10:30:00Z"):
    return {"room": room, "title": title, "start": start, "end": end}


def post(client, body, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    return client.post("/api/bookings", data=json.dumps(body), headers=headers)


def error_of(response):
    return response.get_json()["error"]


# --- page & conventions ------------------------------------------------------

def test_root_page_still_works(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Hello, World!" in response.data


def test_unknown_api_route_returns_json_404(client):
    response = client.get("/api/nope")
    assert response.status_code == 404
    assert error_of(response)["code"] == "not_found"
    assert response.is_json


def test_unknown_method_returns_json_405(client):
    response = client.put("/api/bookings")
    assert response.status_code == 405
    assert error_of(response)["code"] == "method_not_allowed"
    assert response.is_json


# --- POST /api/bookings ------------------------------------------------------

def test_create_success(client):
    response = post(client, booking_body())
    assert response.status_code == 201
    booking = response.get_json()
    assert set(booking) == {"id", "room", "title", "start", "end", "created_at"}
    assert isinstance(booking["id"], str)
    assert booking["room"] == "atlas"
    assert booking["title"] == "Standup"
    assert booking["start"] == "2026-01-05T10:00:00Z"
    assert response.headers["Location"] == "/api/bookings/%s" % booking["id"]


def test_title_is_trimmed_and_normalized(client):
    response = post(client, booking_body(
        title="  Sprint Planning  ",
        start="2026-01-05T10:00:00+02:00",
        end="2026-01-05T12:00:00+02:00",
    ))
    assert response.status_code == 201
    booking = response.get_json()
    assert booking["title"] == "Sprint Planning"
    assert booking["start"] == "2026-01-05T08:00:00Z"
    assert booking["end"] == "2026-01-05T10:00:00Z"


@pytest.mark.parametrize("body,code", [
    ({"room": "atlas"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": "2026-01-05T10:00:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "", "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T11:00:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x" * 101, "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T11:00:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": "2026-01-05 10:00:00", "end": "2026-01-05T11:00:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": "2026-01-05T10:00:00", "end": "2026-01-05T11:00:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T10:00:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": "2026-01-05T11:00:00Z", "end": "2026-01-05T10:00:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T18:00:30Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": "2026-01-05T10:00:30Z", "end": "2026-01-05T10:30:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": "2026-01-05T10:07:00Z", "end": "2026-01-05T10:37:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": 12345, "end": "2026-01-05T11:00:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": 7, "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T11:00:00Z"}, "invalid_request"),
    ({"room": "atlas", "title": "x", "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T19:00:00Z"}, "invalid_request"),
])
def test_create_invalid_requests(client, body, code):
    response = post(client, body)
    assert response.status_code == 400
    assert error_of(response)["code"] == code
    assert "message" in error_of(response)


def test_create_malformed_json(client):
    response = client.post("/api/bookings", data="not json",
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 400
    assert error_of(response)["code"] == "invalid_request"


def test_create_non_object_json(client):
    response = client.post("/api/bookings", data="[1, 2]",
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 400
    assert error_of(response)["code"] == "invalid_request"


def test_create_unknown_room(client):
    response = post(client, booking_body(room="venus"))
    assert response.status_code == 400
    assert error_of(response)["code"] == "unknown_room"


def test_create_empty_room_is_invalid_request(client):
    response = post(client, booking_body(room=""))
    assert response.status_code == 400
    assert error_of(response)["code"] == "invalid_request"


def test_conflict_returns_conflicting_id(client):
    first = post(client, booking_body()).get_json()
    response = post(client, booking_body(start="2026-01-05T10:15:00Z",
                                        end="2026-01-05T11:00:00Z"))
    assert response.status_code == 409
    error = error_of(response)
    assert error["code"] == "conflict"
    assert error["conflicting_id"] == first["id"]


def test_back_to_back_bookings_are_allowed(client):
    assert post(client, booking_body()).status_code == 201
    assert post(client, booking_body(start="2026-01-05T10:30:00Z",
                                    end="2026-01-05T11:00:00Z")).status_code == 201


def test_different_rooms_do_not_conflict(client):
    assert post(client, booking_body(room="atlas")).status_code == 201
    assert post(client, booking_body(room="borealis")).status_code == 201


def test_concurrent_overlapping_creates(client):
    results = []

    def make():
        response = post(client, booking_body())
        results.append(response.status_code)

    threads = [threading.Thread(target=make) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count(201) == 1
    assert results.count(409) == len(results) - 1


# --- idempotency -------------------------------------------------------------

def test_idempotent_retry(client):
    body = booking_body(title="Design review")
    first = post(client, body, key="key-1")
    assert first.status_code == 201
    second = post(client, body, key="key-1")
    assert second.status_code == 200
    assert second.get_json() == first.get_json()
    assert post(client, body).status_code == 409


def test_idempotency_mismatch(client):
    body = booking_body(title="Design review")
    assert post(client, body, key="key-2").status_code == 201
    response = post(client, booking_body(title="Other"), key="key-2")
    assert response.status_code == 422
    assert error_of(response)["code"] == "idempotency_mismatch"


def test_failed_request_does_not_consume_key(client):
    response = post(client, booking_body(room="venus"), key="key-3")
    assert response.status_code == 400
    assert post(client, booking_body(), key="key-3").status_code == 201


def test_conflicting_request_does_not_consume_key(client):
    # A conflicting request is not recorded, so its key stays free.
    assert post(client, booking_body()).status_code == 201
    response = post(client, booking_body(start="2026-01-05T10:15:00Z",
                                        end="2026-01-05T10:45:00Z"), key="key-4")
    assert response.status_code == 409
    assert post(client, booking_body(room="borealis", title="After"),
                key="key-4").status_code == 201


def test_idempotency_equivalent_bodies(client):
    first = post(client, booking_body(start="2026-01-05T12:00:00Z",
                                      end="2026-01-05T12:30:00Z"), key="key-5")
    assert first.status_code == 201
    second = post(client, booking_body(start="2026-01-05T12:00:00.000Z",
                                       end="2026-01-05T12:30:00Z"), key="key-5")
    assert second.status_code == 200
    assert second.get_json() == first.get_json()


# --- GET /api/bookings -------------------------------------------------------

def seed(client):
    return [
        post(client, booking_body(room="atlas", title="A",
                                  start="2026-01-05T10:00:00Z", end="2026-01-05T10:30:00Z")).get_json(),
        post(client, booking_body(room="atlas", title="B",
                                  start="2026-01-05T10:30:00Z", end="2026-01-05T11:00:00Z")).get_json(),
        post(client, booking_body(room="borealis", title="C",
                                  start="2026-01-05T12:00:00Z", end="2026-01-05T13:00:00Z")).get_json(),
    ]


def test_list_sorted_and_filtered(client):
    seeded = seed(client)
    response = client.get("/api/bookings")
    payload = response.get_json()
    assert [b["title"] for b in payload["bookings"]] == ["A", "B", "C"]
    assert payload["next_cursor"] is None

    response = client.get("/api/bookings?room=atlas")
    assert [b["room"] for b in response.get_json()["bookings"]] == ["atlas", "atlas"]

    response = client.get("/api/bookings?from=2026-01-05T10:30:00Z")
    assert [b["title"] for b in response.get_json()["bookings"]] == ["B", "C"]

    response = client.get("/api/bookings?to=2026-01-05T10:30:00Z")
    assert [b["title"] for b in response.get_json()["bookings"]] == ["A"]

    response = client.get("/api/bookings?from=2026-01-05T10:30:00Z&to=2026-01-05T12:30:00Z")
    assert [b["title"] for b in response.get_json()["bookings"]] == ["B", "C"]


def test_list_boundary_overlap_is_half_open(client):
    seed(client)
    response = client.get("/api/bookings?from=2026-01-05T10:30:00Z&to=2026-01-05T11:00:00Z")
    assert [b["title"] for b in response.get_json()["bookings"]] == ["B"]


def test_list_room_filter(client):
    seed(client)
    response = client.get("/api/bookings?room=borealis")
    assert [b["title"] for b in response.get_json()["bookings"]] == ["C"]


@pytest.mark.parametrize("query", [
    "room=venus",
    "limit=0",
    "limit=101",
    "limit=abc",
    "from=2026-01-05T10:00:00",
    "to=not-a-time",
    "cursor=nonsense",
    "cursor=zzzz",
])
def test_list_invalid_queries(client, query):
    seed(client)
    response = client.get("/api/bookings?" + query)
    assert response.status_code == 400
    code = error_of(response)["code"]
    assert code == ("unknown_room" if "room=venus" in query else "invalid_request")


def test_pagination_returns_every_booking_once(client):
    body = booking_body(room="atlas")
    for hour in range(0, 12, 1):
        start = "2026-01-05T%02d:00:00Z" % hour
        end = "2026-01-05T%02d:30:00Z" % hour
        assert post(client, booking_body(room="atlas", title="b%d" % hour,
                                        start=start, end=end)).status_code == 201

    collected = []
    cursor = None
    seen = 0
    while True:
        query = "room=atlas&limit=2" + (("&cursor=" + cursor) if cursor else "")
        payload = client.get("/api/bookings?" + query).get_json()
        assert len(payload["bookings"]) <= 2
        collected.extend(b["id"] for b in payload["bookings"])
        seen += 1
        cursor = payload["next_cursor"]
        if cursor is None:
            break
        assert seen < 20

    ids = [b["id"] for b in client.get("/api/bookings?room=atlas&limit=100").get_json()["bookings"]]
    assert len(collected) == len(ids) == 12
    assert collected == ids


def test_pagination_with_identical_starts(client):
    for index in range(5):
        start = "2026-01-05T%02d:00:00Z" % (index * 2)
        end = "2026-01-05T%02d:30:00Z" % (index * 2)
        assert post(client, booking_body(title="dup%d" % index, start=start, end=end)).status_code == 201

    collected = []
    cursor = None
    while True:
        query = "room=atlas&limit=2" + (("&cursor=" + cursor) if cursor else "")
        payload = client.get("/api/bookings?" + query).get_json()
        collected.extend(b["id"] for b in payload["bookings"])
        cursor = payload["next_cursor"]
        if cursor is None:
            break
    ids = [b["id"] for b in client.get("/api/bookings?room=atlas&limit=100").get_json()["bookings"]]
    assert sorted(collected) == sorted(ids)
    assert len(collected) == 5


def test_pagination_with_time_filter(client):
    seed(client)
    for hour in range(0, 12, 1):
        start = "2026-01-05T%02d:00:00Z" % hour
        end = "2026-01-05T%02d:30:00Z" % hour
        assert post(client, booking_body(room="borealis", title="p%d" % hour,
                                        start=start, end=end)).status_code == 201

    collected = []
    cursor = None
    query_base = "from=2026-01-05T10:00:00Z&to=2026-01-05T14:00:00Z&limit=1"
    while True:
        payload = client.get("/api/bookings?" + query_base +
                             (("&cursor=" + cursor) if cursor else "")).get_json()
        collected.extend(b["id"] for b in payload["bookings"])
        cursor = payload["next_cursor"]
        if cursor is None:
            break
    expected = [b["id"] for b in client.get(
        "/api/bookings?" + query_base.replace("&limit=1", "&limit=100")).get_json()["bookings"]]
    # A (10:00-10:30), p10 (10:00-10:30), B (10:30-11:00), p11 (11:00-11:30),
    # C (12:00-13:00). p12 and p13 end at/after 14:00 so they are excluded.
    assert len(expected) == 5
    assert collected == expected


# --- DELETE /api/bookings/<id> ------------------------------------------------

def test_delete_success(client):
    booking = post(client, booking_body()).get_json()
    response = client.delete("/api/bookings/%s" % booking["id"])
    assert response.status_code == 204
    assert response.data == b""
    assert client.delete("/api/bookings/%s" % booking["id"]).status_code == 404


def test_delete_unknown_id(client):
    response = client.delete("/api/bookings/does-not-exist")
    assert response.status_code == 404
    assert error_of(response)["code"] == "not_found"


def test_delete_twice(client):
    booking = post(client, booking_body()).get_json()
    assert client.delete("/api/bookings/%s" % booking["id"]).status_code == 204
    response = client.delete("/api/bookings/%s" % booking["id"])
    assert response.status_code == 404
    assert error_of(response)["code"] == "not_found"


def test_deleted_slot_becomes_bookable(client):
    booking = post(client, booking_body()).get_json()
    assert post(client, booking_body(start="2026-01-05T10:15:00Z",
                                     end="2026-01-05T10:45:00Z")).status_code == 409
    assert client.delete("/api/bookings/%s" % booking["id"]).status_code == 204
    assert post(client, booking_body(start="2026-01-05T10:15:00Z",
                                    end="2026-01-05T10:45:00Z")).status_code == 201


# --- availability ------------------------------------------------------------

def test_availability_full_day(client):
    response = client.get("/api/rooms/atlas/availability?date=2026-01-05")
    payload = response.get_json()
    assert response.status_code == 200
    assert payload == {
        "room": "atlas",
        "date": "2026-01-05",
        "free": [{"start": "2026-01-05T09:00:00Z", "end": "2026-01-05T18:00:00Z"}],
    }


def test_availability_blocks_bookings(client):
    post(client, booking_body(start="2026-01-05T10:00:00Z", end="2026-01-05T11:00:00Z"))
    payload = client.get("/api/rooms/atlas/availability?date=2026-01-05&duration=60").get_json()
    assert payload["free"] == [
        {"start": "2026-01-05T09:00:00Z", "end": "2026-01-05T10:00:00Z"},
        {"start": "2026-01-05T11:00:00Z", "end": "2026-01-05T18:00:00Z"},
    ]


def test_availability_out_of_hours_booking_blocks_coverage(client):
    # Ends before working hours: does not block anything.
    post(client, booking_body(start="2026-01-05T08:00:00Z", end="2026-01-05T09:00:00Z"))
    payload = client.get("/api/rooms/atlas/availability?date=2026-01-05").get_json()
    assert payload["free"] == [{"start": "2026-01-05T09:00:00Z", "end": "2026-01-05T18:00:00Z"}]

    # Starts before working hours and runs past noon: blocks the morning part.
    post(client, booking_body(room="borealis", start="2026-01-05T08:30:00Z",
                              end="2026-01-05T12:00:00Z"))
    payload = client.get("/api/rooms/borealis/availability?date=2026-01-05").get_json()
    assert payload["free"] == [{"start": "2026-01-05T12:00:00Z", "end": "2026-01-05T18:00:00Z"}]

    # Spans the whole working day: nothing free.
    post(client, booking_body(room="cygnus", start="2026-01-05T08:00:00Z",
                              end="2026-01-05T16:00:00Z"))
    post(client, booking_body(room="cygnus", start="2026-01-05T16:00:00Z",
                              end="2026-01-05T19:00:00Z"))
    payload = client.get("/api/rooms/cygnus/availability?date=2026-01-05").get_json()
    assert payload["free"] == []

    # Booking after the working day still blocks the covered part of it.
    post(client, booking_body(room="atlas", start="2026-01-06T13:00:00Z",
                              end="2026-01-06T15:00:00Z"))
    payload = client.get("/api/rooms/atlas/availability?date=2026-01-06").get_json()
    assert payload["free"] == [
        {"start": "2026-01-06T09:00:00Z", "end": "2026-01-06T13:00:00Z"},
        {"start": "2026-01-06T15:00:00Z", "end": "2026-01-06T18:00:00Z"},
    ]


def test_availability_respects_duration(client):
    post(client, booking_body(start="2026-01-05T10:00:00Z", end="2026-01-05T11:00:00Z"))
    response = client.get("/api/rooms/atlas/availability?date=2026-01-05&duration=60")
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["free"] == [
        {"start": "2026-01-05T09:00:00Z", "end": "2026-01-05T10:00:00Z"},
        {"start": "2026-01-05T11:00:00Z", "end": "2026-01-05T18:00:00Z"},
    ]

    payload = client.get("/api/rooms/atlas/availability?date=2026-01-05&duration=120").get_json()
    assert payload["free"] == [{"start": "2026-01-05T11:00:00Z", "end": "2026-01-05T18:00:00Z"}]


def test_availability_default_duration_is_30(client):
    payload = client.get("/api/rooms/atlas/availability?date=2026-01-05").get_json()
    assert payload["free"] == [{"start": "2026-01-05T09:00:00Z", "end": "2026-01-05T18:00:00Z"}]


@pytest.mark.parametrize("query", [
    "duration=0",
    "duration=10",
    "duration=15.5",
    "duration=495",
    "duration=abc",
    "date=2026-1-5",
    "date=2026-13-05",
    "date=not-a-date",
    "date=",
])
def test_availability_invalid_parameters(client, query):
    response = client.get("/api/rooms/atlas/availability?" + query)
    assert response.status_code == 400
    assert error_of(response)["code"] == "invalid_request"


def test_availability_missing_date(client):
    response = client.get("/api/rooms/atlas/availability")
    assert response.status_code == 400
    assert error_of(response)["code"] == "invalid_request"


def test_availability_unknown_room(client):
    response = client.get("/api/rooms/venus/availability?date=2026-01-05")
    assert response.status_code == 404
    assert error_of(response)["code"] == "unknown_room"


# --- persistence ---------------------------------------------------------------

def test_data_survives_restart(tmp_path):
    path = os.path.join(str(tmp_path), "persist.db")
    app1 = create_app(BookingStore(path))
    c1 = app1.test_client()
    booking = post(c1, booking_body()).get_json()

    app2 = create_app(BookingStore(path))
    c2 = app2.test_client()
    payload = c2.get("/api/bookings").get_json()
    assert [b["id"] for b in payload["bookings"]] == [booking["id"]]
    assert post(c2, booking_body(start="2026-01-05T11:00:00Z",
                               end="2026-01-05T11:30:00Z")).status_code == 201
    assert c2.delete("/api/bookings/%s" % booking["id"]).status_code == 204


def test_default_database_path_is_bookings_db(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    store = BookingStore()
    assert store.path == "bookings.db"
    store.init_schema()
    assert os.path.exists("bookings.db")
