"""Room booking API endpoints."""

import base64
import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

from db import _write_lock, get_connection

ROOMS = ("atlas", "borealis", "cygnus")

MAX_DURATION = timedelta(hours=8)
WORK_START_HOUR = 9
WORK_END_HOUR = 18
DEFAULT_LIMIT = 20
MAX_LIMIT = 100

bp = Blueprint("bookings", __name__, url_prefix="/api")


class ApiError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.payload = {"code": code, "message": message}
        self.payload.update(extra)


# ---------------------------------------------------------------- time helpers

def parse_time(value, allow_fraction=False, on_boundary=True):
    """Parse an RFC 3339 timestamp; require a UTC offset (or Z)."""
    if not isinstance(value, str):
        raise ValueError("not a string")
    text = value
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("not RFC 3339")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("missing offset")
    if dt.microsecond != 0:
        raise ValueError("sub-second precision")
    dt = dt.astimezone(timezone.utc)
    if on_boundary and (dt.second != 0 or dt.minute % 15 != 0):
        raise ValueError("not on a 15-minute boundary")
    return dt


def format_time(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def serialize_booking(row):
    return {
        "id": row["id"],
        "room": row["room"],
        "title": row["title"],
        "start": row["start"],
        "end": row["end"],
        "created_at": row["created_at"],
    }


def error(status, code, message, **extra):
    payload = {"error": {"code": code, "message": message, **extra}}
    return jsonify(payload), status


# ---------------------------------------------------------------- POST /bookings

@bp.route("/bookings", methods=["POST"])
def create_booking():
    try:
        body = json.loads(request.data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "invalid_request", "Request body must be valid JSON")
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_request", "Request body must be a JSON object")

    room = body.get("room")
    title = body.get("title")
    raw_start = body.get("start")
    raw_end = body.get("end")

    if not isinstance(room, str) or room not in ROOMS:
        if isinstance(room, str) and room:
            raise ApiError(400, "unknown_room", f"Unknown room: {room}")
        raise ApiError(400, "invalid_request", "Field 'room' is required")

    if not isinstance(title, str):
        raise ApiError(400, "invalid_request", "Field 'title' must be a string")
    title = title.strip()
    if not (1 <= len(title) <= 100):
        raise ApiError(400, "invalid_request", "Field 'title' must be 1 to 100 characters")

    try:
        start = parse_time(raw_start)
        end = parse_time(raw_end)
    except ValueError:
        raise ApiError(400, "invalid_request",
                       "Fields 'start' and 'end' must be RFC 3339 times with an offset "
                       "on a 15-minute boundary")
    if end <= start:
        raise ApiError(400, "invalid_request", "Field 'end' must be after 'start'")
    if end - start > MAX_DURATION:
        raise ApiError(400, "invalid_request", "Booking duration must be at most 8 hours")

    start_s, end_s = format_time(start), format_time(end)
    idem_key = request.headers.get("Idempotency-Key")
    body_hash = hashlib.sha256(
        json.dumps(body, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()

    with _write_lock:
        conn = get_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")

            if idem_key is not None:
                row = conn.execute(
                    "SELECT body_hash, booking_id FROM idempotency_keys WHERE key = ?",
                    (idem_key,),
                ).fetchone()
                if row is not None:
                    if row["body_hash"] != body_hash:
                        conn.rollback()
                        raise ApiError(422, "idempotency_mismatch",
                                       "Idempotency-Key was already used with a "
                                       "different request body")
                    booking = conn.execute(
                        "SELECT * FROM bookings WHERE id = ?", (row["booking_id"],)
                    ).fetchone()
                    if booking is None:
                        conn.rollback()
                        raise ApiError(500, "internal_error",
                                       "Stored booking is missing")
                    conn.rollback()
                    return jsonify(serialize_booking(booking)), 200

            conflict = conn.execute(
                "SELECT id FROM bookings WHERE room = ? AND start < ? AND end > ? "
                "LIMIT 1",
                (room, end_s, start_s),
            ).fetchone()
            if conflict is not None:
                conn.rollback()
                raise ApiError(409, "conflict",
                               "The booking overlaps an existing booking",
                               conflicting_id=conflict["id"])

            booking_id = str(uuid.uuid4())
            created_at = format_time(datetime.now(timezone.utc).replace(microsecond=0))
            conn.execute(
                "INSERT INTO bookings (id, room, title, start, end, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (booking_id, room, title, start_s, end_s, created_at),
            )
            if idem_key is not None:
                conn.execute(
                    "INSERT INTO idempotency_keys (key, body_hash, booking_id) "
                    "VALUES (?, ?, ?)",
                    (idem_key, body_hash, booking_id),
                )
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    booking = {
        "id": booking_id,
        "room": room,
        "title": title,
        "start": start_s,
        "end": end_s,
        "created_at": created_at,
    }
    return jsonify(booking), 201, {"Location": f"/api/bookings/{booking_id}"}


# ---------------------------------------------------------------- GET /bookings

def _encode_cursor(start, booking_id):
    payload = json.dumps({"s": start, "i": booking_id}).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(cursor):
    try:
        padding = "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(cursor + padding))
        start, booking_id = payload["s"], payload["i"]
        if not isinstance(start, str) or not isinstance(booking_id, str):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ApiError(400, "invalid_request", "Invalid cursor")
    return start, booking_id


@bp.route("/bookings", methods=["GET"])
def list_bookings():
    room = request.args.get("room")
    if room is not None and room not in ROOMS:
        raise ApiError(400, "unknown_room", f"Unknown room: {room}")

    frm = None
    if request.args.get("from") is not None:
        try:
            frm = format_time(parse_time(request.args["from"], on_boundary=False))
        except ValueError:
            raise ApiError(400, "invalid_request", "Invalid value for 'from'")

    to = None
    if request.args.get("to") is not None:
        try:
            to = format_time(parse_time(request.args["to"], on_boundary=False))
        except ValueError:
            raise ApiError(400, "invalid_request", "Invalid value for 'to'")

    limit_raw = request.args.get("limit", str(DEFAULT_LIMIT))
    try:
        limit = int(limit_raw)
        if not (1 <= limit <= MAX_LIMIT):
            raise ValueError
    except ValueError:
        raise ApiError(400, "invalid_request", "Parameter 'limit' must be an integer from 1 to 100")

    cursor = request.args.get("cursor")
    cursor_start, cursor_id = _decode_cursor(cursor) if cursor else (None, None)

    sql = ["SELECT * FROM bookings"]
    params = []
    where = []
    if room is not None:
        where.append("room = ?")
        params.append(room)
    if frm is not None:
        where.append("end > ?")
        params.append(frm)
    if to is not None:
        where.append("start < ?")
        params.append(to)
    if cursor is not None:
        if frm is not None:
            where.append("(start > ? OR (start = ? AND id > ?))")
            params.extend([frm, frm, cursor_id])
        else:
            where.append("(start > ? OR (start = ? AND id > ?))")
            params.extend([cursor_start, cursor_start, cursor_id])
    if where:
        sql.append("WHERE " + " AND ".join(where))
    sql.append("ORDER BY start, id LIMIT ?")
    params.append(limit + 1)

    conn = get_connection()
    try:
        rows = conn.execute(" ".join(sql), params).fetchall()
    finally:
        conn.close()

    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more and rows:
        next_cursor = _encode_cursor(rows[-1]["start"], rows[-1]["id"])
    return jsonify({"bookings": [serialize_booking(r) for r in rows],
                    "next_cursor": next_cursor})


# ---------------------------------------------------------------- DELETE /bookings/<id>

@bp.route("/bookings/<booking_id>", methods=["DELETE"])
def delete_booking(booking_id):
    with _write_lock:
        conn = get_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))
            deleted = cur.rowcount > 0
            conn.commit()
        finally:
            conn.close()
    if not deleted:
        raise ApiError(404, "not_found", "Booking not found")
    return "", 204


# ---------------------------------------------------------------- Availability

@bp.route("/rooms/<room>/availability", methods=["GET"])
def availability(room):
    if room not in ROOMS:
        raise ApiError(404, "unknown_room", f"Unknown room: {room}")

    date_raw = request.args.get("date")
    if not date_raw:
        raise ApiError(400, "invalid_request", "Query parameter 'date' is required")
    try:
        day = datetime.strptime(date_raw, "%Y-%m-%d").date()
    except ValueError:
        raise ApiError(400, "invalid_request", "Parameter 'date' must be YYYY-MM-DD")

    duration_raw = request.args.get("duration", "30")
    try:
        duration = int(duration_raw)
        if duration < 15 or duration > 480 or duration % 15 != 0:
            raise ValueError
    except ValueError:
        raise ApiError(400, "invalid_request",
                       "Parameter 'duration' must be a multiple of 15 from 15 to 480 minutes")

    day_start = datetime(day.year, day.month, day.day, WORK_START_HOUR,
                        tzinfo=timezone.utc)
    day_end = day_start + timedelta(hours=WORK_END_HOUR - WORK_START_HOUR)

    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT start, end FROM bookings WHERE room = ? AND start < ? AND end > ? "
            "ORDER BY start",
            (room, format_time(day_end), format_time(day_start)),
        ).fetchall()
    finally:
        conn.close()

    intervals = []
    for row in rows:
        s = parse_time(row["start"], on_boundary=False)
        e = parse_time(row["end"], on_boundary=False)
        s = max(s, day_start)
        e = min(e, day_end)
        if s < e:
            intervals.append((s, e))

    free = []
    cursor = day_start
    for s, e in intervals:
        if s > cursor:
            free.append((cursor, s))
        cursor = max(cursor, e)
    if cursor < day_end:
        free.append((cursor, day_end))

    min_duration = timedelta(minutes=duration)
    return jsonify({
        "room": room,
        "date": date_raw,
        "free": [{"start": format_time(s), "end": format_time(e)}
                 for s, e in free if e - s >= min_duration],
    })


# ---------------------------------------------------------------- Error handlers

def register_error_handlers(app):
    @app.errorhandler(ApiError)
    def handle_api_error(err):
        return jsonify({"error": err.payload}), err.status

    @app.errorhandler(404)
    def handle_404(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": "not_found", "message": "Not found"}}), 404
        return err

    @app.errorhandler(405)
    def handle_405(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": "method_not_allowed",
                                     "message": "Method not allowed"}}), 405
        return err

    @app.errorhandler(Exception)
    def handle_unexpected(err):
        if isinstance(err, ApiError):
            return jsonify({"error": err.payload}), err.status
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": "internal_error",
                                     "message": "Internal server error"}}), 500
        raise err
