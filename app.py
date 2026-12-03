import base64
import hashlib
import json
import logging
import os
import re
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from flask import Flask, jsonify, request

PATH = "/ebay/account-deletion"
TOPIC = "MARKETPLACE_ACCOUNT_DELETION"
API = "https://api.ebay.com"
IDENTIFIERS = ("userId", "username", "eiasToken")
DIGESTS = {"SHA1": hashes.SHA1, "SHA256": hashes.SHA256}


def application_token(client_id, client_secret):
    response = requests.post(
        f"{API}/identity/v1/oauth2/token",
        auth=(client_id, client_secret),
        data={
            "grant_type": "client_credentials",
            "scope": f"{API}/oauth/api_scope",
        },
        timeout=5,
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise requests.HTTPError(f"eBay OAuth returned HTTP {response.status_code}")
    data = response.json()
    return data["access_token"], int(data["expires_in"])


class KeyServiceUnavailable(Exception):
    pass


class EbayKeys:
    def __init__(self, client_id, client_secret):
        self.credentials = (client_id, client_secret)
        self.token = ""
        self.token_until = 0
        self.keys = {}
        self.lock = Lock()

    def get(self, key_id):
        with self.lock:
            now = monotonic()
            self.keys = {kid: entry for kid, entry in self.keys.items() if entry[0] > now}
            if key_id in self.keys:
                return self.keys[key_id][1]
            try:
                if now >= self.token_until:
                    self.token, lifetime = application_token(*self.credentials)
                    self.token_until = now + max(0, lifetime - 60)
                response = requests.get(
                    f"{API}/commerce/notification/v1/public_key/{key_id}",
                    headers={"Authorization": f"Bearer {self.token}"},
                    timeout=5,
                    allow_redirects=False,
                )
                if response.status_code == 404:
                    return None
                if response.status_code == 401:
                    self.token_until = 0
                if response.status_code != 200:
                    raise KeyServiceUnavailable
                data = response.json()
                pem = data["key"].strip()
                # eBay may return PEM with the delimiters and key on one line.
                pem = pem.replace("-----BEGIN PUBLIC KEY-----", "-----BEGIN PUBLIC KEY-----\n")
                pem = pem.replace("-----END PUBLIC KEY-----", "\n-----END PUBLIC KEY-----")
                key = serialization.load_pem_public_key(pem.encode("ascii"))
                if not isinstance(key, ec.EllipticCurvePublicKey):
                    raise KeyServiceUnavailable
                digest = data.get("digest")
                if digest is not None and not isinstance(digest, str):
                    raise KeyServiceUnavailable
                entry = (key, digest)
                if len(self.keys) >= 64:
                    self.keys.pop(next(iter(self.keys)))
                self.keys[key_id] = (now + 3600, entry)
                return entry
            except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
                raise KeyServiceUnavailable from None


def valid_signature(body, header, get_key):
    if len(header) > 4096:
        return False
    try:
        data = json.loads(base64.b64decode(header, validate=True))
        algorithm, kid, signature, digest = (
            data[field] for field in ("alg", "kid", "signature", "digest")
        )
        if not all(isinstance(value, str) for value in (algorithm, kid, signature, digest)):
            return False
        digest = digest.upper().replace("-", "")
        if algorithm.lower() not in {"ecdsa", "ecc"} or digest not in DIGESTS:
            return False
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", kid):
            return False
        signature = base64.b64decode(signature, validate=True)
        if not signature:
            return False
    except (ValueError, TypeError, KeyError):
        return False
    entry = get_key(kid)
    if entry is None:
        return False
    key, key_digest = entry
    if key_digest and key_digest.upper().replace("-", "") != digest:
        return False
    try:
        key.verify(signature, body, ec.ECDSA(DIGESTS[digest]()))
    except InvalidSignature:
        return False
    return True


class MockRecordStore:
    def __init__(self, records=()):
        self.records = list(records)
        self.lock = Lock()

    def delete_for_account(self, identifiers):
        with self.lock:
            self.records[:] = [
                record for record in self.records
                if not any(record.get(name) == value for name, value in identifiers.items())
            ]


def create_app(config=None, *, get_key=None, store=None):
    app = Flask(__name__)
    app.logger.setLevel(logging.INFO)
    render_url = os.environ.get("RENDER_EXTERNAL_URL", "")
    app.config.from_mapping(
        MAX_CONTENT_LENGTH=64 * 1024,
        EBAY_ENDPOINT_URL=os.environ.get(
            "EBAY_ENDPOINT_URL", f"{render_url.rstrip('/')}{PATH}" if render_url else ""
        ),
        EBAY_VERIFICATION_TOKEN=os.environ.get("EBAY_VERIFICATION_TOKEN", ""),
        EBAY_CLIENT_ID=os.environ.get("EBAY_CLIENT_ID", ""),
        EBAY_CLIENT_SECRET=os.environ.get("EBAY_CLIENT_SECRET", ""),
    )
    app.config.update(config or {})
    endpoint = app.config["EBAY_ENDPOINT_URL"]
    token = app.config["EBAY_VERIFICATION_TOKEN"]
    url = urlsplit(endpoint)
    if (
        url.scheme != "https" or not url.hostname or url.username or url.password
        or url.path != PATH or "?" in endpoint or "#" in endpoint
    ):
        raise ValueError(f"Set EBAY_ENDPOINT_URL to the public HTTPS URL ending in {PATH}.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,80}", token):
        raise ValueError("Set EBAY_VERIFICATION_TOKEN to 32–80 permitted characters.")
    if get_key is None:
        credentials = (app.config["EBAY_CLIENT_ID"], app.config["EBAY_CLIENT_SECRET"])
        if all(credentials):
            get_key = EbayKeys(*credentials).get
        else:
            def get_key(_key_id):
                raise KeyServiceUnavailable
    if store is None:
        watch_database = os.environ.get("WATCH_ACCOUNT_DELETION_DATABASE_URL")
        if watch_database:
            from watch_favorites import FavoritesDeletionStore

            store = FavoritesDeletionStore(watch_database)
        else:
            store = MockRecordStore()

    @app.get("/health")
    def health():
        return jsonify(status="ok")

    @app.get(PATH)
    def challenge():
        codes = request.args.getlist("challenge_code")
        if len(codes) != 1 or not codes[0]:
            return jsonify(error="A challenge code is required."), 400
        digest = hashlib.sha256((codes[0] + token + endpoint).encode("utf-8")).hexdigest()
        return jsonify(challengeResponse=digest)

    @app.post(PATH)
    def notification():
        body = request.get_data()
        try:
            if not valid_signature(body, request.headers.get("X-EBAY-SIGNATURE", ""), get_key):
                return jsonify(error="Signature verification failed."), 412
        except KeyServiceUnavailable:
            app.logger.warning("eBay public key lookup is unavailable.")
            return jsonify(error="Signature verification is temporarily unavailable."), 503

        try:
            payload = json.loads(body)
            if payload["metadata"]["topic"] != TOPIC:
                return jsonify(error="Unsupported notification topic."), 400
            data = payload["notification"]["data"]
            identifiers = {
                name: data[name] for name in IDENTIFIERS
                if isinstance(data.get(name), str) and data[name].strip()
            }
        except (ValueError, TypeError, KeyError, AttributeError):
            return jsonify(error="Invalid notification payload."), 400
        if not identifiers:
            return jsonify(error="An account identifier is required."), 400

        store.delete_for_account(identifiers)
        app.logger.info("Verified account deletion notification processed.")
        return "", 204

    return app
