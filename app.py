import os

from flask import Flask

from bookings import bp as bookings_bp, register_error_handlers
from db import init_db

app = Flask(__name__)
app.register_blueprint(bookings_bp)
register_error_handlers(app)

init_db()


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


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port)
