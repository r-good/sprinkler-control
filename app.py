"""
Application entry point and factory.

create_app() wires together Flask, ZoneManager, Scheduler, and the database
session. Call it with real objects for production, or test doubles for tests.
"""
from datetime import datetime, timezone

from flask import Flask

import database
import config


def create_app(zone_manager=None, scheduler=None, db_url=None, session=None):
    """
    Application factory.

    Parameters
    ----------
    zone_manager : ZoneManager | None
        If None, one is created using a DB session (for production use).
    scheduler : Scheduler | None
        If None, one is created (for production use).
    db_url : str | None
        Override the database URL (used in tests for in-memory SQLite).
    session : sqlalchemy.orm.Session | None
        Explicit session to use. Passed through to zone_manager and routes.
        If None, `database.get_session()` is used at request time.
    """
    app = Flask(__name__, static_folder="static", static_url_path="")
    app.config["START_TIME"] = datetime.now(timezone.utc)

    # Wire up dependencies
    if db_url:
        database.init_db(db_url)

    # Allow callers to inject a pre-built session (used in tests so all
    # components share the same in-memory SQLite connection).
    if session is not None:
        app.config["SESSION"] = session
    else:
        app.config["SESSION"] = database.get_session()

    app.config["ZONE_MANAGER"] = zone_manager
    app.config["SCHEDULER"]    = scheduler

    # Serve the single-page app shell
    import os
    from flask import send_from_directory

    @app.route("/")
    def index():
        return send_from_directory(
            os.path.join(app.root_path, "static"), "index.html"
        )

    # Register blueprints
    from routes.zones     import zones_bp
    from routes.schedules import schedules_bp

    app.register_blueprint(zones_bp)
    app.register_blueprint(schedules_bp)

    return app


if __name__ == "__main__":
    # Production startup
    database.init_db()

    from zone_manager import ZoneManager
    from scheduler    import Scheduler

    sess = database.get_session()
    zm   = ZoneManager(session=sess)
    sched = Scheduler(session=sess, zone_manager=zm)

    zm.startup_cleanup()

    sched.start()
    sched.load_schedules()

    application = create_app(zone_manager=zm, scheduler=sched, session=sess)
    application.run(host=config.HOST, port=config.PORT, debug=config.DEBUG)
