"""
Application entry point and factory.
"""
from datetime import datetime, timezone

from flask import Flask

import database
import config


def create_app(zone_manager=None, scheduler=None, program_runner=None,
               db_url=None, session=None):
    app = Flask(__name__, static_folder="static", static_url_path="")
    app.config["START_TIME"] = datetime.now(timezone.utc)

    if db_url:
        database.init_db(db_url)

    if session is not None:
        app.config["SESSION"] = session
    else:
        app.config["SESSION"] = database.get_session()

    app.config["ZONE_MANAGER"]    = zone_manager
    app.config["SCHEDULER"]       = scheduler
    app.config["PROGRAM_RUNNER"]  = program_runner

    # Serve the single-page app shell
    import os
    from flask import send_from_directory

    @app.route("/")
    def index():
        return send_from_directory(
            os.path.join(app.root_path, "static"), "index.html"
        )

    from routes.zones    import zones_bp
    from routes.programs import programs_bp

    app.register_blueprint(zones_bp)
    app.register_blueprint(programs_bp)

    return app


if __name__ == "__main__":
    database.init_db()

    from zone_manager   import ZoneManager
    from scheduler      import Scheduler
    from program_runner import ProgramRunner

    sess  = database.get_session()
    zm    = ZoneManager(session=sess)
    sched = Scheduler(session=sess, zone_manager=zm)
    runner = ProgramRunner(session=sess, zone_manager=zm, scheduler=sched)

    # Inject runner into scheduler so cron jobs can call start()
    sched._program_runner = runner

    zm.startup_cleanup()
    sched.start()
    sched.load_programs()

    application = create_app(
        zone_manager=zm, scheduler=sched,
        program_runner=runner, session=sess
    )
    application.run(host=config.HOST, port=config.PORT, debug=config.DEBUG)
