# example_service

A small Flask app that serves a landing page and a room booking API. It is wired
for [Tekton](https://github.com/lambdaclass/tekton) previews via
[preview-config.nix](https://github.com/lambdaclass/example_service/blob/main/preview-config.nix).

Run it with:

```bash
pip install -r requirements.txt
python app.py
```

The server listens on `PORT` (default 8000). Bookings are stored in SQLite at
`$DATABASE_PATH` (default `bookings.db`); the schema is created automatically on
startup.

## Conventions

- All `/api/` responses are JSON, including errors:
  `{"error": {"code": "<code>", "message": "<text>"}}`.
- Times are RFC 3339 strings and must include a UTC offset or `Z`; they are
  stored and returned in UTC as `YYYY-MM-DDTHH:MM:SSZ`.
- Valid rooms: `atlas`, `borealis`, `cygnus`.
- A booking: `{"id", "room", "title", "start", "end", "created_at"}`; `id` is a string.

## Endpoints

### POST /api/bookings

Create a booking. `title` is trimmed (1–100 chars). `start`/`end` must be on a
15-minute boundary, `end` after `start`, duration at most 8 hours. Overlapping
bookings in the same room are rejected (intervals are half-open `[start, end)`,
so back-to-back bookings are fine).

```bash
curl -X POST http://localhost:8000/api/bookings \
  -H 'Content-Type: application/json' \
  -d '{"room": "atlas", "title": "Design review", "start": "2025-01-10T10:00:00Z", "end": "2025-01-10T11:00:00Z"}'
```

Returns `201` with the booking and a `Location` header. Optional
`Idempotency-Key` header: repeating a request with the same key and equivalent
body returns the original booking with `200`; a different body with the same key
returns `422 idempotency_mismatch`. Failed requests do not consume the key.

### GET /api/bookings

List bookings overlapping `[from, to)`, sorted by `start` then `id`.
Query params: `room`, `from`, `to`, `limit` (1–100, default 20), `cursor`
(opaque pagination token from `next_cursor`).

```bash
curl "http://localhost:8000/api/bookings?room=atlas&from=2025-01-10T09:00:00Z&to=2025-01-10T18:00:00Z&limit=10"
```

Follow `next_cursor` (with the same filters) until it is `null` to page through
all matches.

### DELETE /api/bookings/&lt;id&gt;

Delete a booking; the slot becomes bookable again. Returns `204` with an empty
body, or `404 not_found` for unknown/already-deleted ids.

```bash
curl -X DELETE http://localhost:8000/api/bookings/8f2c1a3e-1111-4222-8333-444455556666
```

### GET /api/rooms/&lt;room&gt;/availability

Maximal free intervals of at least `duration` minutes within working hours
(09:00–18:00 UTC). Query: `date` (`YYYY-MM-DD`, required), `duration` (minutes,
default 30, a multiple of 15 between 15 and 480). Bookings crossing the working
hours still block the part they cover.

```bash
curl "http://localhost:8000/api/rooms/atlas/availability?date=2025-01-10&duration=60"
```

## Tests

```bash
python -m unittest discover -s tests -v
```
