"""Run the shopping assistant and its polling worker on this computer."""

import argparse
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from getpass import getpass
from pathlib import Path
from threading import Event, Lock, Thread
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from flask import Flask, abort, g, jsonify, redirect, render_template, request, session, url_for
from PIL import Image
from pywebpush import WebPushException, webpush
from werkzeug.serving import make_server

from watch_matching import (Browse, BrowseError, BrowsePaused, amount, assess, close_image, demo_items,
                            demo_target, jpeg_image, now, published_after, words)

PORT = 8765
SHARE_PORT = 8766
LOCAL_OWNER = "local"
POLL_SECONDS = 120
POLL_OPTIONS = {30: "30 seconds", 60: "1 minute", 120: "2 minutes", 300: "5 minutes", 600: "10 minutes"}
DAILY_BROWSE_BUDGET = 4_500
DEMO_INTERVAL = 6
DEMO_DELAY = 15
MAX_DETAIL_LOOKUPS = 3
PUSH_HOSTS = ("fcm.googleapis.com", "notify.windows.com", "push.services.mozilla.com",
              "web.push.apple.com")
LOGGER = logging.getLogger(__name__)


def poll_seconds(value):
    try:
        interval = int(value)
    except (TypeError, ValueError):
        raise ValueError("Select a valid check interval.") from None
    if str(interval) != str(value) or interval not in POLL_OPTIONS:
        raise ValueError("Select a valid check interval.")
    return interval


class BrowseBudget:
    def __init__(self, open_db, limit=DAILY_BROWSE_BUDGET):
        self.open_db = open_db
        self.limit = limit
        self.lock = Lock()

    def reserve(self):
        current = datetime.now(timezone.utc)
        cutoff = (current - timedelta(days=1)).isoformat()
        with self.lock, self.open_db() as db:
            state = db.execute("SELECT paused_until FROM browse_pause WHERE id = 1").fetchone()
            if state and (paused_until := datetime.fromisoformat(state[0])) > current:
                raise BrowsePaused(paused_until)
            count, earliest = db.execute(
                "SELECT count(*), min(requested_at) FROM browse_requests WHERE requested_at > ?", (cutoff,),
            ).fetchone()
            if count >= self.limit:
                raise BrowsePaused(datetime.fromisoformat(earliest) + timedelta(days=1))
            db.execute("DELETE FROM browse_requests WHERE requested_at <= ?", (cutoff,))
            db.execute("INSERT INTO browse_requests VALUES (?)", (current.isoformat(),))

    def pause(self, until):
        with self.lock, self.open_db() as db:
            db.execute("""INSERT INTO browse_pause VALUES (1, ?)
                          ON CONFLICT(id) DO UPDATE SET paused_until = max(paused_until, excluded.paused_until)""",
                       (until.isoformat(),))


class Watcher:
    def __init__(self, folder, browse=None, transport=webpush):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.browse = browse if browse is not None else Browse(BrowseBudget(self.db))
        self.transport = transport
        self.write_lock = Lock()
        self.tick_lock = Lock()
        self.stopping = Event()
        self.private_key = folder / "vapid.pem"
        if not self.private_key.exists():
            key = ec.generate_private_key(ec.SECP256R1())
            self.private_key.write_bytes(key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ))
        public_key = serialization.load_pem_private_key(self.private_key.read_bytes(), None).public_key()
        self.public_key = base64.urlsafe_b64encode(public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
        )).decode("ascii").rstrip("=")
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS watches (
                    id INTEGER PRIMARY KEY, mode TEXT NOT NULL, target TEXT NOT NULL,
                    image BLOB, started TEXT NOT NULL, next_at TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1, step INTEGER NOT NULL DEFAULT 0, error TEXT,
                    owner_id TEXT NOT NULL DEFAULT 'local'
                );
                CREATE TABLE IF NOT EXISTS results (
                    watch_id INTEGER NOT NULL, item_id TEXT NOT NULL, item TEXT NOT NULL,
                    decision TEXT NOT NULL, reasons TEXT NOT NULL, total TEXT,
                    baseline INTEGER NOT NULL, detected TEXT NOT NULL, sent TEXT, shown TEXT,
                    push_status TEXT, receipt TEXT,
                    PRIMARY KEY (watch_id, item_id)
                );
                CREATE TABLE IF NOT EXISTS user_alerts (
                    owner_id TEXT NOT NULL, item_id TEXT NOT NULL, PRIMARY KEY (owner_id, item_id)
                );
                CREATE TABLE IF NOT EXISTS user_subscriptions (
                    owner_id TEXT PRIMARY KEY, endpoint TEXT UNIQUE NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS team_members (
                    id TEXT PRIMARY KEY, label TEXT NOT NULL, code_hash TEXT UNIQUE NOT NULL
                );
                CREATE TABLE IF NOT EXISTS browse_requests (requested_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS browse_requests_time ON browse_requests (requested_at);
                CREATE TABLE IF NOT EXISTS browse_pause (id INTEGER PRIMARY KEY CHECK (id = 1), paused_until TEXT NOT NULL);
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(watches)")}
            if "owner_id" not in columns:
                db.execute("BEGIN IMMEDIATE")
                db.execute("ALTER TABLE watches ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'local'")
                old_subscription = db.execute("SELECT data FROM subscription WHERE id = 1").fetchone()
                if old_subscription:
                    data = json.loads(old_subscription["data"])
                    db.execute("INSERT INTO user_subscriptions VALUES (?, ?, ?)",
                               (LOCAL_OWNER, data["endpoint"], old_subscription["data"]))
                db.execute("INSERT INTO user_alerts SELECT ?, item_id FROM live_alerts", (LOCAL_OWNER,))

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.folder / "watch.sqlite")
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def subscription(self, owner=LOCAL_OWNER):
        with self.db() as db:
            row = db.execute("SELECT data FROM user_subscriptions WHERE owner_id = ?", (owner,)).fetchone()
        return json.loads(row["data"]) if row else None

    def save_subscription(self, subscription, owner=LOCAL_OWNER):
        endpoint = subscription["endpoint"]
        with self.db() as db:
            db.execute("DELETE FROM user_subscriptions WHERE endpoint = ? AND owner_id != ?", (endpoint, owner))
            db.execute("""INSERT INTO user_subscriptions VALUES (?, ?, ?)
                          ON CONFLICT(owner_id) DO UPDATE SET endpoint = excluded.endpoint, data = excluded.data""",
                       (owner, endpoint, json.dumps(subscription)))

    def invite(self, label):
        code = secrets.token_urlsafe(24)
        with self.db() as db:
            db.execute("INSERT INTO team_members VALUES (?, ?, ?)",
                       (secrets.token_urlsafe(18), label, hashlib.sha256(code.encode()).hexdigest()))
        return code

    def classify(self, target, item, image):
        quick = assess(target, item)
        if not image or quick[0] == "Filtered out" or not item["details_checked"]:
            return quick
        image_match = bool(image) and close_image(image, item["image"])
        return assess(target, item, image_match=image_match)

    def preview(self, target, image):
        items = self.browse.search(target, image, count=8)
        output = []
        detailed = 0
        for item in items:
            reasons = assess(target, item)
            if detailed < MAX_DETAIL_LOOKUPS and reasons[0] != "Filtered out":
                detailed += 1
                item = self.browse.enrich(target, item)
            output.append(self.report(item, self.classify(target, item, image)))
        return output

    @staticmethod
    def report(item, assessment):
        decision, reasons, total, baseline = assessment
        fields = ("id", "title", "url", "image", "listed", "source", "truth", "price", "shipping")
        return {**{field: item.get(field) for field in fields}, "decision": decision,
                "reasons": reasons, "total": str(total) if total is not None else None,
                "baseline": baseline}

    def create(self, mode, target, image=None, owner=LOCAL_OWNER):
        if not self.subscription(owner):
            raise ValueError("Enable desktop notifications before starting a watch.")
        with self.write_lock:
            with self.db() as db:
                active = db.execute("SELECT count(*) FROM watches WHERE mode = ? AND active = 1 AND owner_id = ?",
                                    (mode, owner)).fetchone()[0]
            if active >= (2 if mode == "Live" else 1):
                raise ValueError(f"Stop an active {mode.lower()} watch before creating another.")
            started = now()
            if mode == "Live":
                existing = self.browse.search(target, image)
                first_at = datetime.now(timezone.utc) + timedelta(seconds=target.get("poll_seconds", POLL_SECONDS))
            else:
                existing = [dict(demo_items()[0], listed=started)]
                first_at = datetime.now(timezone.utc) + timedelta(seconds=DEMO_DELAY)
            with self.db() as db:
                cursor = db.execute(
                    """INSERT INTO watches (mode, target, image, started, next_at, owner_id)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (mode, json.dumps(target), image, started, first_at.isoformat(), owner),
                )
                watch_id = cursor.lastrowid
                for item in existing:
                    self.record(db, watch_id, item, ("Existing", ["Seen before monitoring began."],
                                                     None, assess(target, item)[3]), started)
        return watch_id

    def change_interval(self, watch_id, interval, owner=LOCAL_OWNER):
        with self.write_lock, self.db() as db:
            row = db.execute("""SELECT target FROM watches WHERE id = ? AND active = 1
                                AND mode = 'Live' AND owner_id = ?""", (watch_id, owner)).fetchone()
            if row is None:
                raise ValueError("This watch is no longer active.")
            target = json.loads(row["target"])
            target["poll_seconds"] = interval
            next_at = datetime.now(timezone.utc) + timedelta(seconds=interval)
            db.execute("UPDATE watches SET target = ?, next_at = ? WHERE id = ?",
                       (json.dumps(target), next_at.isoformat(), watch_id))

    def record(self, db, watch_id, item, assessment, detected):
        report = self.report(item, assessment)
        decision, reasons, total, baseline = assessment
        receipt = secrets.token_urlsafe(24) if decision == "Match" else None
        cursor = db.execute("""
            INSERT OR IGNORE INTO results
            (watch_id, item_id, item, decision, reasons, total, baseline, detected, receipt)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (watch_id, item["id"], json.dumps(report), decision, json.dumps(reasons),
                  str(total) if total is not None else None, baseline, detected, receipt))
        return receipt if cursor.rowcount else None

    def process(self, watch, item, assessment, detected):
        with self.db() as db:
            active = db.execute("SELECT active FROM watches WHERE id = ?", (watch["id"],)).fetchone()
            if not active["active"]:
                return
            receipt = self.record(db, watch["id"], item, assessment, detected)
            if not receipt:
                return
            if watch["mode"] == "Live":
                claim = db.execute("INSERT OR IGNORE INTO user_alerts VALUES (?, ?)",
                                   (watch["owner_id"], item["id"]))
                if claim.rowcount == 0:
                    db.execute("UPDATE results SET push_status = ? WHERE receipt = ?",
                               ("Already alerted by another watch", receipt))
                    return
            db.execute("UPDATE results SET push_status = ? WHERE receipt = ?", ("Sending", receipt))
        self.notify(watch["mode"], item, receipt, assessment[2], watch["owner_id"])

    def notify(self, mode, item, receipt, total, owner):
        subscription = self.subscription(owner)
        sent = None
        status = "Desktop notifications are disconnected"
        if subscription:
            try:
                title = "Demo match" if mode == "Demo" else "New eBay match"
                self.transport(
                    subscription_info=subscription,
                    data=json.dumps({"title": title, "body": f'{item["title"]} · ${total:.2f} shipped',
                                     "url": item["url"], "receipt": receipt, "tag": item["id"]}),
                    vapid_private_key=str(self.private_key),
                    vapid_claims={"sub": "mailto:local-watch@example.com"},
                    ttl=1800, timeout=8,
                )
                sent, status = now(), "Accepted by push service"
            except WebPushException as error:
                code = error.response.status_code if error.response is not None else None
                status = f"Push rejected (HTTP {code})" if code else "Push delivery failed"
                if code in (404, 410):
                    with self.db() as db:
                        db.execute("DELETE FROM user_subscriptions WHERE owner_id = ? AND data = ?",
                                   (owner, json.dumps(subscription)))
            except (requests.RequestException, ValueError):
                status = "Push delivery failed"
        with self.db() as db:
            db.execute("UPDATE results SET sent = ?, push_status = ? WHERE receipt = ?",
                       (sent, status, receipt))

    def scan(self, watch, target):
        items = self.browse.search(target, watch["image"])
        detected = now()
        detailed = 0
        deferred_error = None
        for item in items:
            with self.db() as db:
                seen = db.execute("SELECT 1 FROM results WHERE watch_id = ? AND item_id = ?",
                                  (watch["id"], item["id"])).fetchone()
            if seen:
                continue
            first_listed = published_after(item["listed"], watch["started"])
            quick = assess(target, item)
            if first_listed is False:
                self.process(watch, item, ("Existing", ["Listed before this watch started."],
                                           quick[2], quick[3]), detected)
                continue
            if quick[0] == "Filtered out":
                self.process(watch, item, quick, detected)
                continue
            if first_listed is None:
                result = ("Needs review", ["The listing publication time could not be confirmed."],
                          quick[2], quick[3])
            elif detailed < MAX_DETAIL_LOOKUPS:
                detailed += 1
                try:
                    item = self.browse.enrich(target, item)
                except BrowsePaused:
                    raise
                except BrowseError as error:
                    deferred_error = error
                    continue
                result = self.classify(target, item, watch["image"])
            else:
                continue
            self.process(watch, item, result, detected)
        if deferred_error:
            raise deferred_error

    def run_demo(self, watch, target):
        phase = watch["step"]
        item = dict(demo_items()[(1, 2, 1, 3)[phase]], listed=watch["next_at"])
        self.process(watch, item, assess(target, item), now())
        with self.db() as db:
            db.execute("UPDATE watches SET step = ?, active = CASE WHEN ? = 4 THEN 0 ELSE active END WHERE id = ?",
                       (phase + 1, phase + 1, watch["id"]))

    def tick(self):
        with self.tick_lock:
            with self.db() as db:
                watches = db.execute("SELECT * FROM watches WHERE active = 1 AND next_at <= ?", (now(),)).fetchall()
            for watch in watches:
                target = json.loads(watch["target"])
                error = None
                delay = DEMO_INTERVAL if watch["mode"] == "Demo" else target.get("poll_seconds", POLL_SECONDS)
                retry_at = None
                try:
                    if watch["mode"] == "Demo":
                        self.run_demo(watch, target)
                    else:
                        self.scan(watch, target)
                except BrowsePaused as issue:
                    error, retry_at = str(issue), issue.retry_at
                except BrowseError as issue:
                    error = str(issue)
                except Exception:
                    LOGGER.exception("Watch cycle failed.")
                    error = "The last check failed. The watch will try again."
                finally:
                    next_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
                    if retry_at:
                        next_at = max(retry_at, next_at)
                    with self.db() as db:
                        db.execute("UPDATE watches SET next_at = ?, error = ? WHERE id = ? AND next_at = ?",
                                   (next_at.isoformat(), error, watch["id"], watch["next_at"]))

    def run(self):
        while not self.stopping.wait(1):
            self.tick()

    def status(self, developer=False, owner=LOCAL_OWNER):
        with self.db() as db:
            watches = db.execute("""SELECT id, mode, target, active, started, next_at, step, error
                                    FROM watches WHERE owner_id = ? AND (mode = 'Live' OR ?)
                                    ORDER BY id DESC LIMIT 30""", (owner, developer)).fetchall()
            results = db.execute("""SELECT r.watch_id, r.item, r.detected, r.sent, r.shown, r.push_status, w.mode
                                     FROM results r JOIN watches w ON w.id = r.watch_id
                                     WHERE w.owner_id = ? AND ((w.mode = 'Live'
                                     AND r.decision IN ('Match', 'Needs review')) OR ?)
                                     ORDER BY r.detected DESC LIMIT 200""", (owner, developer)).fetchall()
        return {"connected": bool(self.browse.credentials), "subscribed": bool(self.subscription(owner)),
                "watches": [{**dict(row), "target": json.loads(row["target"])} for row in watches],
                "results": [{**dict(row), "item": json.loads(row["item"])} for row in results]}


def target_from_form(form, file):
    keywords = form.get("keywords", "").strip()
    version = form.get("version", "").strip()
    completeness = form.get("completeness", "").strip()
    postal = form.get("zip", "").strip()
    budget = amount(form.get("budget"))
    exclusions = [value.strip() for value in re.split(r"[,\n]", form.get("exclude", "")) if value.strip()]
    if not (words(keywords) or (file and file.filename)):
        raise ValueError("Enter keywords or select a reference image.")
    if budget is None or budget <= 0 or budget != budget.quantize(amount("0.01")):
        raise ValueError("Enter a positive USD budget with up to two decimal places.")
    if not re.fullmatch(r"\d{5}", postal):
        raise ValueError("Enter a five-digit US ZIP code for shipping estimates.")
    if max(map(len, (keywords, version, completeness, *exclusions))) > 100 or len(exclusions) > 20:
        raise ValueError("Use up to 100 characters per phrase and up to 20 exclusions.")
    image = None
    if file and file.filename:
        try:
            image = jpeg_image(file.read())
        except (OSError, ValueError, Image.DecompressionBombError):
            raise ValueError("Choose a readable JPEG, PNG, or WebP image.") from None
    return {"keywords": keywords, "budget": str(budget), "version": version,
            "completeness": completeness, "zip": postal, "exclude": exclusions,
            "has_image": image is not None,
            "poll_seconds": poll_seconds(form.get("poll_seconds", str(POLL_SECONDS)))}, image


def create_local_app(watcher, *, developer=False, shared_host=None, session_key=None, public=False):
    app = Flask(__name__, template_folder="watch_templates", static_folder="watch_static")
    app.config.update(MAX_CONTENT_LENGTH=6_000_000,
                      TRUSTED_HOSTS=[shared_host] if shared_host else ["localhost", "127.0.0.1"],
                      TEMPLATES_AUTO_RELOAD=not shared_host)
    local_csrf = secrets.token_urlsafe(32)
    if shared_host:
        if not session_key:
            raise ValueError("Shared mode requires a session key.")
        app.config.update(SECRET_KEY=session_key, SESSION_COOKIE_SECURE=True,
                          SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                          SESSION_COOKIE_NAME="__Host-listing_watch",
                          PERMANENT_SESSION_LIFETIME=timedelta(days=14))

    def csrf_token():
        if not shared_host:
            return local_csrf
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    @app.before_request
    def protect_requests():
        if request.routing_exception:
            return
        if public and request.endpoint in {"login", "logout"}:
            abort(404)
        g.owner = session.get("member") if shared_host else LOCAL_OWNER
        if public and request.endpoint not in {"static", "service_worker", "shown"}:
            if "visitor" not in session:
                session["visitor"] = "visitor-" + secrets.token_urlsafe(18)
                session.permanent = True
            g.owner = session["visitor"]
        if shared_host and not g.owner and request.endpoint not in {"login", "static", "service_worker", "shown"}:
            if request.path.startswith("/api/"):
                return jsonify(error="Sign in again to continue."), 401
            return redirect(url_for("login"))
        if request.method == "POST":
            origin = request.headers.get("Origin")
            expected = f"https://{shared_host}" if shared_host else request.host_url.rstrip("/")
            if origin and origin != expected:
                abort(403)
            if request.endpoint != "shown":
                provided = request.headers.get("X-Watch-Token", "") if request.is_json or request.path.startswith("/api/") else request.form.get("csrf", "")
                if not secrets.compare_digest(provided.encode(), csrf_token().encode()):
                    abort(403)

    @app.after_request
    def private_responses(response):
        if request.endpoint not in {"static", "service_worker"}:
            response.headers["Cache-Control"] = "no-store"
        if shared_host:
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify(error="Choose an image smaller than 6 MB."), 413

    @app.errorhandler(ValueError)
    @app.errorhandler(BrowseError)
    def expected_error(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(BrowsePaused)
    def paused(error):
        return jsonify(error=str(error)), 429

    @app.get("/")
    def home():
        return render_template("index.html", csrf=csrf_token(), intervals=POLL_OPTIONS,
                               default_interval=POLL_SECONDS, browse_budget=DAILY_BROWSE_BUDGET,
                               shared=bool(shared_host and not public))

    @app.route("/sign-in", methods=["GET", "POST"])
    def login():
        if not shared_host:
            abort(404)
        error = None
        if request.method == "POST":
            code = request.form.get("code", "").strip()
            if re.fullmatch(r"[A-Za-z0-9_-]{32}", code):
                digest = hashlib.sha256(code.encode()).hexdigest()
                with watcher.db() as db:
                    member = db.execute("SELECT id FROM team_members WHERE code_hash = ?", (digest,)).fetchone()
                if member:
                    session.clear()
                    session["member"] = member["id"]
                    session.permanent = True
                    return redirect(url_for("home"))
            error = "That access code is not valid."
        elif g.owner:
            return redirect(url_for("home"))
        return render_template("sign_in.html", csrf=csrf_token(), error=error), 400 if error else 200

    @app.post("/sign-out")
    def logout():
        if not shared_host:
            abort(404)
        with watcher.db() as db:
            db.execute("DELETE FROM user_subscriptions WHERE owner_id = ?", (g.owner,))
        session.clear()
        return redirect(url_for("login"))

    @app.route("/team", methods=["GET", "POST"])
    def manage_team():
        if shared_host:
            abort(404)
        code = None
        if request.method == "POST":
            label = request.form.get("label", "").strip()
            if not 1 <= len(label) <= 80:
                raise ValueError("Enter a teammate name of up to 80 characters.")
            code = watcher.invite(label)
        return render_template("team.html", csrf=csrf_token(), code=code)

    @app.get("/service-worker.js")
    def service_worker():
        response = app.send_static_file("worker.js")
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/demo/listing")
    def demo_listing():
        if not developer:
            abort(404)
        return render_template("demo_listing.html")

    @app.get("/api/status")
    def status():
        return jsonify(watcher.status(developer=developer and request.args.get("debug") == "1", owner=g.owner))

    @app.get("/api/push-key")
    def push_key():
        return jsonify(key=watcher.public_key)

    @app.post("/api/subscribe")
    def subscribe():
        data = request.get_json()
        endpoint = data.get("endpoint", "")
        url = urlsplit(endpoint)
        host = url.hostname or ""
        if (url.scheme != "https" or url.username or url.password or url.port not in (None, 443)
                or not any(host == domain or host.endswith(f".{domain}") for domain in PUSH_HOSTS)):
            raise ValueError("This browser's push provider is not supported. Try Edge, Chrome, or Firefox.")
        keys = data.get("keys") or {}
        if not all(re.fullmatch(r"[A-Za-z0-9_-]{16,100}", keys.get(key, ""))
                   for key in ("auth", "p256dh")):
            raise ValueError("The browser did not provide a valid push subscription.")
        watcher.save_subscription({"endpoint": endpoint, "keys": keys}, g.owner)
        return jsonify(subscribed=True)

    @app.post("/api/shown")
    def shown():
        receipt = request.get_json().get("receipt", "")
        if re.fullmatch(r"[A-Za-z0-9_-]{32}", receipt):
            with watcher.db() as db:
                db.execute("UPDATE results SET shown = COALESCE(shown, ?) WHERE receipt = ?", (now(), receipt))
        return "", 204

    @app.post("/api/preview")
    def preview():
        target, image = target_from_form(request.form, request.files.get("image"))
        return jsonify(items=watcher.preview(target, image))

    @app.post("/api/watch")
    def start_watch():
        target, image = target_from_form(request.form, request.files.get("image"))
        return jsonify(id=watcher.create("Live", target, image, owner=g.owner))

    @app.post("/api/demo")
    def start_demo():
        if not developer:
            abort(404)
        return jsonify(id=watcher.create("Demo", demo_target()), seconds=DEMO_DELAY)

    @app.post("/api/watch/<int:watch_id>/interval")
    def change_interval(watch_id):
        watcher.change_interval(watch_id, poll_seconds(request.get_json().get("poll_seconds")), g.owner)
        return "", 204

    @app.post("/api/watch/<int:watch_id>/stop")
    def stop_watch(watch_id):
        with watcher.db() as db:
            changed = db.execute("UPDATE watches SET active = 0 WHERE id = ? AND owner_id = ?",
                                 (watch_id, g.owner))
            if not changed.rowcount:
                abort(404)
        return "", 204

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connect", action="store_true", help="Enter eBay credentials in the terminal.")
    parser.add_argument("--developer", action="store_true", help="Enable local development endpoints.")
    parser.add_argument("--share-host", help="Serve a team sign-in at this HTTPS hostname.")
    parser.add_argument("--public", action="store_true", help="Allow visitors to open the shared site without signing in.")
    options = parser.parse_args()
    if options.public and not options.share_host:
        parser.error("--public requires --share-host.")
    watch = Watcher(Path(__file__).resolve().parent / ".watch-local")
    app_id = os.environ.pop("EBAY_CLIENT_ID", "")
    secret = os.environ.pop("EBAY_CLIENT_SECRET", "")
    if options.connect:
        app_id = getpass("eBay Production App ID: ").strip()
        secret = getpass("eBay Production Cert ID: ").strip()
    if app_id and secret:
        try:
            watch.browse.connect(app_id, secret)
        except BrowseError as error:
            parser.exit(1, f"{error}\n")
    del app_id, secret
    shared_server = None
    shared_thread = None
    if options.share_host:
        if not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", options.share_host):
            parser.error("Use a hostname without https:// or a path.")
        if not watch.browse.credentials:
            parser.error("Configure the eBay connection before starting team access.")
        key_file = watch.folder / "team-session.key"
        if not key_file.exists():
            with key_file.open("xb") as handle:
                handle.write(secrets.token_bytes(32))
        shared = create_local_app(watch, shared_host=options.share_host,
                                  session_key=key_file.read_bytes(), public=options.public)
        shared_server = make_server("127.0.0.1", SHARE_PORT, shared, threaded=True)
        shared_thread = Thread(target=shared_server.serve_forever, daemon=True, name="team-web")
        shared_thread.start()
    worker = Thread(target=watch.run, daemon=True, name="ebay-watch")
    worker.start()
    try:
        create_local_app(watch, developer=options.developer).run(
            host="127.0.0.1", port=PORT, threaded=True, use_reloader=False,
        )
    finally:
        watch.stopping.set()
        if shared_server:
            shared_server.shutdown()
            shared_server.server_close()
            shared_thread.join()


if __name__ == "__main__":
    main()
