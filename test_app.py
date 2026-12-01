import base64
import hashlib
import json
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app import API, PATH, TOPIC, EbayKeys, KeyServiceUnavailable, MockRecordStore, create_app


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.get_key = Mock(return_value=(self.key.public_key(), "SHA256"))
        self.target = {"userId": "mock-user-1", "listingId": "mock-listing-1"}
        self.other = {"userId": "mock-user-2", "listingId": "mock-listing-1"}
        self.store = MockRecordStore([self.target, self.other])
        self.endpoint = f"https://webhook.example.invalid{PATH}"
        self.token = "test_" * 8
        app = create_app(
            {"EBAY_ENDPOINT_URL": self.endpoint, "EBAY_VERIFICATION_TOKEN": self.token},
            get_key=self.get_key,
            store=self.store,
        )
        self.client = app.test_client()
        self.body = json.dumps(
            {"metadata": {"topic": TOPIC}, "notification": {"data": {"userId": "mock-user-1"}}},
            indent=2,
        ).encode()

    def sign(self, body, digest="SHA256"):
        algorithm = {"SHA1": hashes.SHA1, "SHA256": hashes.SHA256}[digest]()
        signature = self.key.sign(body, ec.ECDSA(algorithm))
        envelope = {
            "alg": "ecdsa", "kid": "mock-key", "digest": digest,
            "signature": base64.b64encode(signature).decode(),
        }
        return {"X-EBAY-SIGNATURE": base64.b64encode(json.dumps(envelope).encode()).decode()}

    def test_challenge_uses_registered_url_and_returns_json(self):
        response = self.client.get(PATH, query_string={"challenge_code": "example + code"})
        expected = hashlib.sha256(f"example + code{self.token}{self.endpoint}".encode()).hexdigest()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/json")
        self.assertEqual(response.json, {"challengeResponse": expected})

    def test_missing_challenge_is_rejected(self):
        self.assertEqual(self.client.get(PATH).status_code, 400)

    def test_signed_notification_deletes_only_matching_records_and_accepts_retries(self):
        headers = self.sign(self.body)
        for _ in range(2):
            self.assertEqual(self.client.post(PATH, data=self.body, headers=headers).status_code, 204)
            self.assertEqual(self.store.records, [self.other])

    def test_sha1_signature_is_accepted_for_a_sha1_key(self):
        self.get_key.return_value = (self.key.public_key(), "SHA1")
        response = self.client.post(PATH, data=self.body, headers=self.sign(self.body, "SHA1"))
        self.assertEqual(response.status_code, 204)

    def test_missing_and_malformed_signatures_do_not_fetch_keys(self):
        for headers in ({}, {"X-EBAY-SIGNATURE": "invalid!"}):
            self.assertEqual(self.client.post(PATH, data=self.body, headers=headers).status_code, 412)
        self.get_key.assert_not_called()
        self.assertEqual(self.store.records, [self.target, self.other])

    def test_tampered_bytes_are_rejected(self):
        response = self.client.post(PATH, data=self.body + b" ", headers=self.sign(self.body))
        self.assertEqual(response.status_code, 412)
        self.assertEqual(self.store.records, [self.target, self.other])

    def test_unknown_key_is_rejected(self):
        self.get_key.return_value = None
        response = self.client.post(PATH, data=self.body, headers=self.sign(self.body))
        self.assertEqual(response.status_code, 412)

    def test_key_service_failure_returns_retryable_error(self):
        self.get_key.side_effect = KeyServiceUnavailable
        response = self.client.post(PATH, data=self.body, headers=self.sign(self.body))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.store.records, [self.target, self.other])

    def test_signed_payload_requires_account_identifier_and_correct_topic(self):
        for body in (self.body.replace(b"userId", b"unknown"), self.body.replace(TOPIC.encode(), b"OTHER")):
            self.assertEqual(self.client.post(PATH, data=body, headers=self.sign(body)).status_code, 400)
        self.assertEqual(self.store.records, [self.target, self.other])

    def test_health_check_is_available(self):
        self.assertEqual(self.client.get("/health").json, {"status": "ok"})

    def test_challenge_works_before_production_credentials_are_available(self):
        client = create_app({
            "EBAY_ENDPOINT_URL": self.endpoint,
            "EBAY_VERIFICATION_TOKEN": self.token,
            "EBAY_CLIENT_ID": "",
            "EBAY_CLIENT_SECRET": "",
        }, store=self.store).test_client()
        self.assertEqual(client.get(f"{PATH}?challenge_code=setup").status_code, 200)
        self.assertEqual(client.post(PATH, data=self.body, headers=self.sign(self.body)).status_code, 503)
        self.assertEqual(self.store.records, [self.target, self.other])

    @patch("app.requests.get")
    @patch("app.requests.post")
    def test_ebay_key_lookup_uses_oauth_and_reuses_cached_key(self, post, get):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"access_token": "fake-bearer", "expires_in": 7200}
        get.return_value.status_code = 200
        get.return_value.json.return_value = {
            "key": self.key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            ).decode().replace("\n", ""),
            "digest": "SHA256",
        }
        keys = EbayKeys("fake-id", "fake-secret")
        first = keys.get("mock-key")
        self.assertEqual(first[0].public_numbers(), self.key.public_key().public_numbers())
        self.assertIs(keys.get("mock-key"), first)
        post.assert_called_once()
        get.assert_called_once_with(
            f"{API}/commerce/notification/v1/public_key/mock-key",
            headers={"Authorization": "Bearer fake-bearer"}, timeout=5, allow_redirects=False,
        )
