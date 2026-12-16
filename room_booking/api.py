"""HTTP endpoints for the room booking API."""

import os

from flask import Flask, jsonify, request

from .service import ApiError, BookingService


def _error(status, code, message, **extra):
    body = {"error": {"code": code, "message": message}}
    body["error"].update(extra)
    return jsonify(body), status


def _json_body():
    data = request.get_json(silent=True)
    if data is None:
        raise ApiError(400, "invalid_request", "Malformed JSON body.")
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_request", "Request body must be a JSON object.")
    return data


def create_app(store=None):
    app = Flask(__name__)
    service = BookingService(store)

    @app.route("/")
    def hello():
        branch = os.environ.get("PREVIEW_BRANCH", "unknown")
        host = os.environ.get("PREVIEW_HOST", "localhost")
        return (
            "<html><body>"
            "<h1>Hello, World!</h1>"
            f"<p>Branch: <code>{branch}</code></p>"
            f"<p>Host: <code>{host}</code></p>"
            "</body></html>"
        )

    @app.route("/api/bookings", methods=["POST"])
    def create_booking():
        idem_key = request.headers.get("Idempotency-Key")
        data = _json_body()
        status, booking = service.create_booking(data, idem_key)
        response = jsonify(booking)
        response.status_code = status
        if status == 201:
            response.headers["Location"] = "/api/bookings/%s" % booking["id"]
        return response

    @app.route("/api/bookings", methods=["GET"])
    def list_bookings():
        result = service.list_bookings(request.args.to_dict(flat=True))
        return jsonify(result)

    @app.route("/api/bookings/<booking_id>", methods=["DELETE"])
    def delete_booking(booking_id):
        service.delete_booking(booking_id)
        return "", 204

    @app.route("/api/rooms/<room>/availability", methods=["GET"])
    def availability(room):
        result = service.availability(
            room, request.args.get("date"), request.args.get("duration")
        )
        return jsonify(result)

    @app.errorhandler(ApiError)
    def handle_api_error(error):
        return _error(error.status, error.code, error.message, **error.extra)

    @app.errorhandler(404)
    def handle_404(error):
        if request.path.startswith("/api/"):
            return _error(404, "not_found", "Resource not found.")
        return error

    @app.errorhandler(405)
    def handle_405(error):
        if request.path.startswith("/api/"):
            return _error(405, "method_not_allowed", "Method not allowed.")
        return error

    return app


app = create_app()
