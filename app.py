from flask import Flask, request, render_template, jsonify
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.sql import text
from tempfile import NamedTemporaryFile
import logging
import os
import re
import secrets
import socket
import sys
from dateutil.parser import parse
from config import Config
from functions.share_paths import to_local


from models.models import db, ReceivingLog
from functions.utils import (
    extract_useful_number,
    get_part_name_from_db,
    extract_product_details_from_word,
    validate_sn_part_matches_via_api
)
from routes.Index_Routes import index_bp
from routes.Api_Routes import api_bp
from routes.Work_Order_Routes import work_orders_bp
from routes.Borrow_Log_Routes import borrow_log_bp
from routes.Inventory_Count_Routes import inventory_count_bp
from routes.Receiving_Routes import receiving_bp
from routes.Outgoing_Map_Routes import outgoing_map_bp

def create_app(test_config=None):
    """Application factory — makes testing & deployment easier."""
    app = Flask(__name__,
                template_folder="templates",
                static_folder="static")
    app.config.from_object(Config)
    app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
    # Own cookie name: browsers share cookies across ports, and the MRP (:5002) / MES (:5001)
    # apps on this host also use "session". Sharing it made them overwrite each other's login,
    # so open Receiving pages failed to save (HTTP 400) until reloaded.
    app.config['SESSION_COOKIE_NAME'] = 'nta_warehouse_session'
    if test_config:
        app.config.update(test_config)

    # initialize SQLAlchemy
    db.init_app(app)

    # register modular routes
    app.register_blueprint(index_bp)
    app.register_blueprint(api_bp, url_prefix="/api")
    app.register_blueprint(work_orders_bp)
    app.register_blueprint(borrow_log_bp)
    app.register_blueprint(inventory_count_bp)
    app.register_blueprint(receiving_bp)
    app.register_blueprint(outgoing_map_bp)
    # Signed preview forms can exceed Flask's default 500 KB field limit.
    app.config['MAX_FORM_MEMORY_SIZE'] = 10 * 1024 * 1024

    @app.get('/health')
    def health():
        """Can THIS process open the file shares? (Shown by scripts/restart_app.ps1.)"""
        mounts = app.config.get('SHARE_MOUNTS') or {}
        shares = {share: share_reachable(to_local(share, mounts), mounts)
                  for share in app.config.get('REQUIRED_SHARES', [])}
        response = jsonify(ok=all(shares.values()), pid=os.getpid(), shares=shares)
        response.headers['Cache-Control'] = 'no-store'
        return response

    return app


def share_reachable(path, mounts=None):
    if mounts and path in mounts.values() and not os.path.ismount(path):
        return False  # an empty unmounted directory is not the share
    try:
        os.listdir(path)
        return True
    except OSError:
        return False


def already_running(host, port):
    """True if another copy is serving the port. Windows lets two servers share a port
    (SO_REUSEADDR), which silently splits requests between them, so check first."""
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def serve(app, port=5000):
    host = os.environ.get('RECEIVING_CHECK_HOST', '192.168.60.215')
    if already_running(host, port):
        message = (f'Another copy of the app is already serving port {port}; not starting a second one. '
                   'To restart it: on the server desktop (Remote Desktop), double-click '
                   '"Restart Receiving App.cmd" in the project folder.')
        logging.error(message)
        print(message, file=sys.stderr)
        sys.exit(1)
    mounts = app.config.get('SHARE_MOUNTS') or {}
    for share in app.config.get('REQUIRED_SHARES', []):
        if not share_reachable(to_local(share, mounts), mounts):
            logging.warning('Cannot open %s from this Windows sign-in; work-order PDFs will fail. '
                            'Start it from the server desktop: double-click "Restart Receiving App.cmd".', share)
    start_climate_recorder(app)
    # Never create or migrate tables on startup; schema changes require approval.
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)


def start_climate_recorder(app):
    """Record a Hub 2 reading every SWITCHBOT_POLL_SECONDS (only in the serving process)."""
    token, secret = app.config.get('SWITCHBOT_TOKEN'), app.config.get('SWITCHBOT_SECRET')
    if not isinstance(token, str) or not isinstance(secret, str) or not token or not secret:
        logging.info('SwitchBot token/secret not set; Hub 2 humidity is not recorded.')
        return None
    try:  # the humidity panel must never stop the app from starting
        from functions.switchbot import Humidifier, KeepOn, Recorder, keep_on_options
        from routes.Api_Routes import humidifier_state
        with app.app_context():
            engine = db.engine
        keeper = None
        if app.config.get('HUMIDIFIER_KEEP_ON', True):
            # Same Humidifier object as /api/humidifier: shared cache and command rate limit.
            humidifier = app.extensions.setdefault('humidifier', Humidifier(
                token, secret, app.config.get('SWITCHBOT_HUMIDIFIER_ID', '')))
            options = keep_on_options(app.config)
            # Same ControlState as the homepage switches (weekend mode, manual on/off).
            state = humidifier_state(app)
            keeper = KeepOn(humidifier, options['target'], backup_days=options['backup_days'],
                            on_below=options['on_below'], off_at=options['off_at'], state=state)
            logging.info('Humidifier keep-on is enabled (target %s). Weekend mode %s, days %s: ON below %s %%, '
                         'OFF at %s %%.', keeper.target, 'on' if state.weekend_mode else 'off',
                         keeper.backup_days, keeper.on_below, keeper.off_at)
        recorder = Recorder(engine, token, secret, app.config.get('SWITCHBOT_POLL_SECONDS', 300),
                            app.config.get('SWITCHBOT_DEVICE_ID', ''), keeper=keeper).start()
        app.extensions['climate_recorder'] = recorder  # used by the homepage Refresh button
        return recorder
    except Exception:
        logging.exception('Hub 2 recorder not started')
        return None


def main():
    logging.basicConfig(level=Config.LOG_LEVEL)
    serve(create_app())


if __name__ == '__main__':
    main()


