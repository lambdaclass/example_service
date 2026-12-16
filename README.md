# example_service

A small Flask service with a room booking API, showing how to integrate a service with [Tekton](https://github.com/lambdaclass/tekton).

The configuration file can be found [here](https://github.com/lambdaclass/example_service/blob/main/preview-config.nix)

## Running

```bash
pip install -r requirements.txt
python app.py
```

The server listens on `PORT` (default `8000`). Data is stored in SQLite; set `DATABASE_PATH` to choose the file (default `bookings.db`). The schema is created automatically and data survives restarts.

## API

All endpoints are JSON. Errors are `{"error": {"code": "...", "message": "..."}}`.
Times are RFC 3339 with an offset or `Z`, normalized to UTC (`YYYY-MM-DDTHH:MM:SSZ`).
Rooms: `atlas`, `borealis`, `cygnus`.

### Create a booking

```bash
curl -X POST http://localhost:8000/api/bookings \
  -H 'Content-Type: application/json' \
  -d '{"room": "atlas", "title": "Sprint planning", "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T11:00:00Z"}'
```

Returns `201` with the booking and a `Location` header. Times must be on a 15-minute boundary, `end` after `start`, at most 8 hours long. Overlapping bookings in the same room return `409` with `conflicting_id`; half-open `[start, end)` intervals mean back-to-back bookings are fine. Send an `Idempotency-Key` header to replay a request safely.

### List bookings

```bash
curl 'http://localhost:8000/api/bookings?room=atlas&from=2026-01-05T00:00:00Z&to=2026-01-06T00:00:00Z&limit=10'
```

Returns `{"bookings": [...], "next_cursor": ...}` sorted by `start`, then `id`. `from`/`to` select bookings overlapping `[from, to)`. Follow `next_cursor` with the same filters to page through all results.

### Delete a booking

```bash
curl -X DELETE http://localhost:8000/api/bookings/0f6c8c9c-8f4b-4a5e-9f9f-000000000000
```

Returns `204` with an empty body. Unknown ids return `404`.

### Check availability

```bash
curl 'http://localhost:8000/api/rooms/atlas/availability?date=2026-01-05&duration=60'
```

Returns the maximal free intervals within working hours (09:00-18:00 UTC) that are at least `duration` minutes long. `duration` defaults to `30` and must be a multiple of 15 between 15 and 480.

## Tests

```bash
pip install pytest
pytest
```
