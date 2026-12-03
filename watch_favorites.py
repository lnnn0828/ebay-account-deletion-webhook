"""Save confirmed matches to an authorized buyer's eBay Watchlist."""

import hashlib
import re
from urllib.parse import urlencode
from xml.etree import ElementTree

import requests
from cryptography.fernet import Fernet, InvalidToken


API = "https://api.ebay.com"
NS = "{urn:ebay:apis:eBLBaseComponents}"


class FavoritesError(RuntimeError):
    pass


def account_key(identifier):
    return hashlib.sha256(identifier.encode()).hexdigest()


class Favorites:
    def __init__(self, database, app_id, secret, redirect_name, encryption_key):
        self.database = database
        self.credentials = (app_id, secret)
        self.redirect_name = redirect_name
        self.cipher = Fernet(encryption_key)
        with database() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS ebay_favorites (
                owner_id TEXT PRIMARY KEY, account_key TEXT NOT NULL, refresh_token BYTEA)""")
            db.execute("CREATE INDEX IF NOT EXISTS ebay_favorites_account ON ebay_favorites (account_key)")

    def consent_url(self, state):
        query = urlencode({"client_id": self.credentials[0], "redirect_uri": self.redirect_name,
                           "response_type": "code", "scope": f"{API}/oauth/api_scope", "state": state})
        return f"https://auth.ebay.com/oauth2/authorize?{query}"

    def exchange(self, **data):
        try:
            response = requests.post(f"{API}/identity/v1/oauth2/token", auth=self.credentials,
                                     data=data, timeout=5, allow_redirects=False)
            if response.status_code == 200:
                return response.json()
        except (requests.RequestException, ValueError):
            pass
        raise FavoritesError("eBay could not authorize Watchlist access.")

    def trading(self, call, access_token, fields):
        root = ElementTree.Element(f"{call}Request", xmlns=NS[1:-1])
        for name, value in fields.items():
            ElementTree.SubElement(root, name).text = value
        body = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True,
                                    short_empty_elements=False)
        try:
            response = requests.post(f"{API}/ws/api.dll", data=body, headers={
                "Content-Type": "text/xml",
                "X-EBAY-API-CALL-NAME": call,
                "X-EBAY-API-IAF-TOKEN": access_token,
                "X-EBAY-API-SITEID": "0",
                "X-EBAY-API-COMPATIBILITY-LEVEL": "1489",
            }, timeout=5, allow_redirects=False)
            if response.status_code == 200:
                result = ElementTree.fromstring(response.content)
                if result.findtext(f"{NS}Ack") in {"Success", "Warning"}:
                    return result
                codes = [error.findtext(f"{NS}ErrorCode", "") for error in result.findall(f"{NS}Errors")]
                safe_codes = [code for code in codes if re.fullmatch(r"[0-9]{1,12}", code)]
                if safe_codes:
                    raise FavoritesError(f"eBay rejected {call} (error {', '.join(safe_codes[:3])}).")
            else:
                raise FavoritesError(f"eBay returned HTTP {response.status_code} for {call}.")
        except (requests.RequestException, ElementTree.ParseError):
            pass
        raise FavoritesError("eBay could not complete the Watchlist request.")

    def connect(self, owner, code):
        tokens = self.exchange(grant_type="authorization_code", code=code, redirect_uri=self.redirect_name)
        if not tokens.get("access_token") or not tokens.get("refresh_token"):
            raise FavoritesError("eBay did not return Watchlist credentials.")
        profile = self.trading("GetUser", tokens["access_token"], {"DetailLevel": "ReturnSummary"})
        identifier = profile.findtext(f"{NS}User/{NS}EIASToken")
        if not identifier:
            raise FavoritesError("eBay did not return an account identifier.")
        encrypted = self.cipher.encrypt(tokens["refresh_token"].encode())
        with self.database() as db:
            linked = db.execute("""INSERT INTO ebay_favorites VALUES (?, ?, ?)
                ON CONFLICT(owner_id) DO UPDATE SET account_key = excluded.account_key,
                refresh_token = excluded.refresh_token
                WHERE ebay_favorites.account_key = excluded.account_key""", (owner, account_key(identifier), encrypted))
            if linked.rowcount == 0:
                raise FavoritesError("Use the previously connected eBay account or start a new browser session.")

    def connected(self, owner):
        with self.database() as db:
            return db.execute("SELECT 1 FROM ebay_favorites WHERE owner_id = ? AND refresh_token IS NOT NULL",
                              (owner,)).fetchone() is not None

    def disconnect(self, owner):
        with self.database() as db:
            db.execute("UPDATE ebay_favorites SET refresh_token = NULL WHERE owner_id = ?", (owner,))

    def save(self, owner, listing_id):
        match = re.fullmatch(r"v1\|([0-9]{1,19})\|[0-9]+", listing_id)
        if not match:
            return
        with self.database() as db:
            row = db.execute("SELECT refresh_token FROM ebay_favorites WHERE owner_id = ?", (owner,)).fetchone()
        if not row or row["refresh_token"] is None:
            return
        try:
            refresh = self.cipher.decrypt(bytes(row["refresh_token"])).decode()
        except InvalidToken:
            raise FavoritesError("Reconnect your eBay account to save matches.") from None
        tokens = self.exchange(grant_type="refresh_token", refresh_token=refresh)
        if not tokens.get("access_token"):
            raise FavoritesError("eBay did not return a Watchlist access token.")
        self.trading("AddToWatchList", tokens["access_token"], {"ItemID": match[1]})


class FavoritesDeletionStore:
    def __init__(self, database_url):
        self.database_url = database_url

    def delete_for_account(self, identifiers):
        identifier = identifiers.get("eiasToken")
        if not identifier:
            return
        import psycopg

        with psycopg.connect(self.database_url, connect_timeout=5) as db:
            if db.execute("SELECT to_regclass('ebay_favorites')").fetchone()[0] is None:
                return
            owners = db.execute("DELETE FROM ebay_favorites WHERE account_key = %s RETURNING owner_id",
                                (account_key(identifier),)).fetchall()
            for (owner,) in owners:
                db.execute("DELETE FROM results WHERE watch_id IN (SELECT id FROM watches WHERE owner_id = %s)", (owner,))
                db.execute("DELETE FROM watches WHERE owner_id = %s", (owner,))
                db.execute("DELETE FROM user_alerts WHERE owner_id = %s", (owner,))
                db.execute("DELETE FROM user_subscriptions WHERE owner_id = %s", (owner,))
