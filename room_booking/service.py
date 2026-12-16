"""Domain logic for room bookings."""

import base64
import binascii
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone

from .storage import BookingStore

ROOMS = ("atlas", "borealis", "cygnus")
DAY_START = 9 * 60  # 09:00 UTC, in minutes
DAY_END = 18 * 60   # 18:00 UTC, in minutes
MAX_DURATION_MINUTES = 8 * 60
CURSOR_PREFIX = "v1:"
_IDEM_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class ApiError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def iso_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value):
    if not isinstance(value, str):
        raise ValueError("not a string")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("not an RFC 3339 datetime")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("missing UTC offset")
    return dt.astimezone(timezone.utc)


def encode_cursor(start, booking_id):
    raw = json.dumps([start, booking_id], separators=(",", ":"))
    return CURSOR_PREFIX + base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(value):
    if not isinstance(value, str) or not value.startswith(CURSOR_PREFIX):
        raise ValueError("bad cursor")
    try:
        raw = base64.urlsafe_b64decode(value[len(CURSOR_PREFIX):].encode())
        data = json.loads(raw)
    except (binascii.Error, ValueError, TypeError):
        raise ValueError("bad cursor")
    if (
        not isinstance(data, list)
        or len(data) != 2
        or not isinstance(data[0], str)
        or not isinstance(data[1], str)
    ):
        raise ValueError("bad cursor")
    parse_iso(data[0])
    return data[0], data[1]


def _bounded_int(value, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, str) or not value.strip():
        raise ValueError("not an integer")
    try:
        number = int(value)
    except ValueError:
        raise ValueError("not an integer")
    if not minimum <= number <= maximum:
        raise ValueError("out of range")
    return number


class BookingService:
    def __init__(self, store=None):
        self.store = store or BookingStore()

    # --- POST /api/bookings ------------------------------------------------

    def create_booking(self, data, idem_key=None):
        if not isinstance(data, dict):
            raise ApiError(400, "invalid_request", "Request body must be a JSON object.")

        room = data.get("room")
        if room not in ROOMS:
            if isinstance(room, str) and room and room != "":
                raise ApiError(400, "unknown_room", "Unknown room '%s'." % room)
            raise ApiError(400, "invalid_request", "Missing or unknown room.")

        title = data.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ApiError(400, "invalid_request", "Title must be a non-empty string.")
        title = title.strip()
        if len(title) > 100:
            raise ApiError(400, "invalid_request", "Title must be 1 to 100 characters.")

        try:
            start = parse_iso(data.get("start"))
            end = parse_iso(data.get("end"))
        except ValueError:
            raise ApiError(400, "invalid_request", "Times must be RFC 3339 strings with an offset.")

        if (
            start.second or start.microsecond
            or end.second or end.microsecond
            or start.minute % 15
            or end.minute % 15
        ):
            raise ApiError(400, "invalid_request", "Times must be on a 15-minute boundary.")
        if end <= start:
            raise ApiError(400, "invalid_request", "End must be after start.")
        if end - start > timedelta(minutes=MAX_DURATION_MINUTES):
            raise ApiError(400, "invalid_request", "Duration must be at most 8 hours.")

        if not self._valid_idem_key(idem_key):
            raise ApiError(400, "invalid_request", "Invalid Idempotency-Key header.")

        # Validate body equivalence before touching storage.
        body_hash = self._body_hash(data)

        with self.store.transaction(exclusive=True):
            if idem_key is not None:
                existing, existing_hash = self.store.get_by_key(room, idem_key)
                if existing is not None:
                    if existing_hash == body_hash:
                        return 200, existing
                    raise ApiError(
                        422, "idempotency_mismatch",
                        "Idempotency-Key was already used with a different request body.",
                    )
            conflicts = self.store.overlaps(room, start, end)
            if conflicts:
                raise ApiError(
                    409, "conflict",
                    "The room is already booked for part of this time.",
                    conflicting_id=conflicts[0]["id"],
                )
            booking = {
                "id": str(uuid.uuid4()),
                "room": room,
                "title": title,
                "start": iso_utc(start),
                "end": iso_utc(end),
                "created_at": iso_utc(datetime.now(timezone.utc)),
            }
            self.store.insert(booking, idem_key, body_hash)
            return 201, booking

    @staticmethod
    def _valid_idem_key(key):
        return key is None or bool(_IDEM_RE.match(key))

    @staticmethod
    def _body_hash(data):
        room = data.get("room")
        title = data.get("title")
        title = title.strip() if isinstance(title, str) else title
        try:
            start = iso_utc(parse_iso(data.get("start")))
        except ValueError:
            start = data.get("start")
        try:
            end = iso_utc(parse_iso(data.get("end")))
        except ValueError:
            end = data.get("end")
        payload = json.dumps([room, title, start, end], separators=(",", ":"), sort_keys=True)
        return payload

    # --- GET /api/bookings ------------------------------------------------

    def list_bookings(self, args):
        room = args.get("room")
        if room is not None and room not in ROOMS:
            raise ApiError(400, "unknown_room", "Unknown room '%s'." % room)

        start = self._optional_time(args, "from")
        end = self._optional_time(args, "to")
        if start is not None and end is not None and end < start:
            raise ApiError(400, "invalid_request", "'to' must not be before 'from'.")

        try:
            limit = _bounded_int(args.get("limit"), 1, 100) if "limit" in args else 20
        except ValueError:
            raise ApiError(400, "invalid_request", "'limit' must be an integer from 1 to 100.")

        cursor = None
        if "cursor" in args:
            try:
                cursor = decode_cursor(args.get("cursor"))
            except ValueError:
                raise ApiError(400, "invalid_request", "Invalid cursor.")

        rows = self.store.list_bookings(
            room=room, start=start, end=end, limit=limit, cursor=cursor
        )
        next_cursor = None
        if len(rows) > limit:
            rows = rows[:limit]
            next_cursor = encode_cursor(rows[-1]["start"], rows[-1]["id"])
        return {"bookings": rows, "next_cursor": next_cursor}

    @staticmethod
    def _optional_time(args, name):
        if name not in args:
            return None
        try:
            return parse_iso(args.get(name))
        except ValueError:
            raise ApiError(400, "invalid_request", "'%s' must be an RFC 3339 time with an offset." % name)

    # --- DELETE /api/bookings/<id> -------------------------------------------

    def delete_booking(self, booking_id):
        if not self.store.delete(booking_id):
            raise ApiError(404, "not_found", "Booking not found.")

    # --- GET /api/rooms/<room>/availability --------------------------------

    def availability(self, room, date_arg, duration_arg):
        if room not in ROOMS:
            raise ApiError(404, "unknown_room", "Unknown room '%s'." % room)
        if not isinstance(date_arg, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_arg):
            raise ApiError(400, "invalid_request", "'date' must be in YYYY-MM-DD format.")
        try:
            day = datetime.strptime(date_arg, "%Y-%m-%d").date()
        except ValueError:
            raise ApiError(400, "invalid_request", "'date' must be a valid calendar date.")

        try:
            duration = _bounded_int(duration_arg, 15, 480) if duration_arg else 30
        except ValueError:
            raise ApiError(400, "invalid_request", "'duration' must be a multiple of 15 minutes from 15 to 480.")
        if duration % 15:
            raise ApiError(400, "invalid_request", "'duration' must be a multiple of 15 minutes.")

        day_start = datetime(day.year, day.month, day.day, 9, 0, tzinfo=timezone.utc)
        day_end = datetime(day.year, day.month, day.day, 18, 0, tzinfo=timezone.utc)
        duration_td = timedelta(minutes=duration)

        overlapping = self.store.overlaps(room, day_start, day_end)
        free = []
        cursor = day_start
        for booking in overlapping:
            b_start = parse_iso(booking["start"])
            b_end = parse_iso(booking["end"])
            if b_start > cursor:
                free.append((cursor, b_start))
            cursor = max(cursor, b_end)
        if cursor < day_end:
            free.append((cursor, day_end))

        intervals = []
        for start, end in free:
            minutes = (end - start).total_seconds() / 60
            if minutes >= duration:
                intervals.append({"start": iso_utc(start), "end": iso_utc(end)})
        return {"room": room, "date": date_arg, "free": intervals}
