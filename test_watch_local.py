import json
import re
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from watch_local import BrowseBudget, Watcher, create_local_app
from watch_matching import BrowsePaused, assess, close_image, demo_items, demo_target


class LocalWatchTests(unittest.TestCase):
    def setUp(self):
        # Keep the isolated test data in the system temporary directory for inspection.
        self.folder = Path(tempfile.mkdtemp(prefix="ebay-watch-test-"))
        self.browse = Mock()
        self.push = Mock()
        self.watcher = Watcher(self.folder, browse=self.browse, transport=self.push)
        self.client = create_local_app(self.watcher, developer=True).test_client()
        page = self.client.get("/").get_data(as_text=True)
        self.token = re.search(r'name="watch-token" content="([^"]+)"', page)[1]
        self.headers = {"X-Watch-Token": self.token}
        response = self.client.post("/api/subscribe", headers=self.headers, json={
            "endpoint": "https://fcm.googleapis.com/fcm/send/test",
            "keys": {"auth": "a" * 22, "p256dh": "b" * 87},
        })
        self.assertEqual(response.status_code, 200)

    def run_next_cycle(self, watch_id):
        with self.watcher.db() as db:
            db.execute("UPDATE watches SET next_at = ? WHERE id = ?",
                       ("2020-01-01T00:00:00+00:00", watch_id))
        self.watcher.tick()

    def test_demo_runs_without_browser_requests_and_only_alerts_on_the_correct_listing(self):
        response = self.client.post("/api/demo", json={}, headers=self.headers)
        watch_id = response.json["id"]
        for _ in range(4):
            self.run_next_cycle(watch_id)
        self.push.assert_called_once()
        payload = json.loads(self.push.call_args.kwargs["data"])
        self.assertEqual(payload["url"], "/demo/listing")
        self.assertEqual(payload["title"], "Demo match")
        self.assertEqual(self.client.post("/api/shown", json={"receipt": payload["receipt"]}).status_code, 204)
        status = self.client.get("/api/status?debug=1").json
        items = {row["item"]["id"]: row for row in status["results"]}
        self.assertEqual(items["demo-existing"]["item"]["decision"], "Existing")
        self.assertEqual(items["demo-right"]["item"]["decision"], "Match")
        self.assertEqual(items["demo-box"]["item"]["decision"], "Filtered out")
        self.assertEqual(items["demo-review"]["item"]["decision"], "Needs review")
        self.assertFalse(items["demo-right"]["item"]["baseline"])
        self.assertTrue(items["demo-box"]["item"]["baseline"])
        self.assertIsNotNone(items["demo-right"]["sent"])
        self.assertIsNotNone(items["demo-right"]["shown"])
        self.assertEqual(status["watches"][0]["step"], 4)
        self.assertFalse(status["watches"][0]["active"])

    def test_live_watch_skips_baseline_and_sends_a_direct_listing_url_only_once(self):
        def live(index, timestamp):
            return dict(demo_items()[index], url=f"https://www.ebay.com/itm/{index}", listed=timestamp)

        old = live(0, "2020-01-01T00:00:00+00:00")
        right = live(1, "2090-01-01T00:00:00+00:00")
        empty_box = live(2, right["listed"])
        unknown_shipping = live(3, right["listed"])
        self.browse.search.side_effect = [[old], [old, right, empty_box, unknown_shipping],
                                         [old, right, empty_box, unknown_shipping]]
        self.browse.enrich.side_effect = lambda target, item: item
        watch_id = self.watcher.create("Live", demo_target())
        self.run_next_cycle(watch_id)
        self.run_next_cycle(watch_id)
        self.push.assert_called_once()
        payload = json.loads(self.push.call_args.kwargs["data"])
        self.assertEqual(payload["url"], right["url"])
        self.assertEqual(self.browse.enrich.call_count, 2)
        results = self.watcher.status(developer=True)["results"]
        results = [row for row in results if row["item"]["decision"] != "Existing"]
        self.assertEqual({row["item"]["decision"] for row in results},
                         {"Match", "Filtered out", "Needs review"})

    def test_version_negation_and_unconfirmed_photo_require_review(self):
        target = demo_target()
        listing = dict(demo_items()[1], description="Haikyu Tooru Oikawa badge. Not Concert Glitter. Complete set.")
        self.assertEqual(assess(target, listing)[0], "Needs review")
        self.assertEqual(assess(dict(target, has_image=True), demo_items()[1])[0], "Needs review")

    def test_same_photo_matches_after_rotation_or_reflection(self):
        photo = Image.new("RGB", (120, 80), "white")
        draw = ImageDraw.Draw(photo)
        draw.rectangle((5, 10, 44, 74), fill="navy")
        draw.ellipse((63, 5, 112, 46), fill="red")

        def jpeg(picture):
            out = BytesIO()
            picture.save(out, format="JPEG", quality=84)
            return out.getvalue()

        original = jpeg(photo)
        url = "https://i.ebayimg.com/image.jpg"
        with patch("watch_matching.requests.get") as download:
            response = download.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [original]
            for operation in Image.Transpose:
                with self.subTest(operation=operation):
                    self.assertTrue(close_image(jpeg(photo.transpose(operation)), url))
            other = Image.new("RGB", photo.size, "black")
            ImageDraw.Draw(other).rectangle((15, 10, 105, 60), fill="yellow")
            self.assertFalse(close_image(jpeg(other), url))

    def test_foreign_origins_and_unsupported_push_hosts_are_rejected(self):
        response = self.client.post("/api/demo", headers={**self.headers, "Origin": "https://example.com"},
                                    json={})
        self.assertEqual(response.status_code, 403)
        response = self.client.post("/api/subscribe", headers=self.headers,
                                    json={"endpoint": "https://example.com/notify"})
        self.assertEqual(response.status_code, 400)

    def test_user_can_set_and_change_a_watch_interval_without_resetting_the_baseline(self):
        self.browse.search.return_value = [dict(demo_items()[0], listed="2020-01-01T00:00:00+00:00")]
        response = self.client.post("/api/watch", headers=self.headers, data={
            "keywords": "Oikawa badge", "budget": "35", "zip": "10001", "poll_seconds": "30",
        })
        self.assertEqual(response.status_code, 200)
        watch_id = response.json["id"]
        scheduled = self.watcher.status()["watches"][0]
        self.assertEqual(scheduled["target"]["poll_seconds"], 30)
        interval_url = f"/api/watch/{watch_id}/interval"
        self.assertEqual(self.client.post(interval_url, headers=self.headers, json={"poll_seconds": 1}).status_code, 400)
        self.assertEqual(self.client.post(interval_url, headers=self.headers, json={"poll_seconds": 300}).status_code, 204)
        updated = self.watcher.status()["watches"][0]
        self.assertEqual(updated["target"]["poll_seconds"], 300)
        self.assertEqual(updated["started"], scheduled["started"])
        self.assertGreater(updated["next_at"], scheduled["next_at"])
        self.browse.search.assert_called_once()
        self.run_next_cycle(watch_id)
        self.push.assert_not_called()

    def test_normal_page_and_status_hide_development_tools(self):
        self.watcher.create("Demo", demo_target())
        client = create_local_app(self.watcher).test_client()
        page = client.get("/").get_data(as_text=True)
        for label in ("Start close-tab demo", "Connect Production credentials", "Push accepted"):
            self.assertNotIn(label, page)
        self.assertIn("Check for new listings", page)
        self.assertEqual(client.get("/api/status?debug=1").json["watches"], [])
        self.assertEqual(client.get("/demo/listing").status_code, 404)

    def test_browse_budget_blocks_excess_requests_after_a_restart(self):
        BrowseBudget(self.watcher.db, limit=1).reserve()
        with self.assertRaises(BrowsePaused):
            BrowseBudget(self.watcher.db, limit=1).reserve()

    def test_shared_site_keeps_members_watches_notifications_and_admin_separate(self):
        host = "team.example.test"
        origin = f"https://{host}"
        app = create_local_app(self.watcher, shared_host=host, session_key=b"test-session-key")
        alice, bob = app.test_client(), app.test_client()
        self.assertEqual(alice.get("/api/status", base_url=origin).status_code, 401)
        self.assertEqual(alice.get("/", base_url=origin).location, "/sign-in")
        self.assertEqual(alice.get("/", base_url="https://other.example.test").status_code, 400)

        def sign_in(client, label):
            code = self.watcher.invite(label)
            page = client.get("/sign-in", base_url=origin).get_data(as_text=True)
            csrf = re.search(r'name="csrf" value="([^"]+)"', page)[1]
            response = client.post("/sign-in", base_url=origin, data={"csrf": csrf, "code": code})
            self.assertEqual(response.status_code, 302)
            cookie = response.headers["Set-Cookie"]
            self.assertIn("Secure", cookie)
            self.assertIn("HttpOnly", cookie)
            home = client.get("/", base_url=origin).get_data(as_text=True)
            return {"X-Watch-Token": re.search(r'name="watch-token" content="([^"]+)"', home)[1]}

        alice_headers = sign_in(alice, "Alice")
        bob_headers = sign_in(bob, "Bob")
        self.assertEqual(alice.get("/team", base_url=origin).status_code, 404)
        self.assertFalse(alice.get("/api/status", base_url=origin).json["subscribed"])
        alice.post("/api/subscribe", base_url=origin, headers=alice_headers, json={
            "endpoint": "https://fcm.googleapis.com/fcm/send/alice",
            "keys": {"auth": "a" * 22, "p256dh": "b" * 87},
        })
        self.assertFalse(bob.get("/api/status", base_url=origin).json["subscribed"])
        self.browse.search.return_value = []
        response = alice.post("/api/watch", base_url=origin, headers=alice_headers, data={
            "keywords": "Oikawa badge", "budget": "35", "zip": "10001", "poll_seconds": "30",
        })
        self.assertEqual(response.status_code, 200)
        watch_id = response.json["id"]
        self.assertEqual(bob.get("/api/status", base_url=origin).json["watches"], [])
        self.assertEqual(self.client.get("/api/status").json["watches"], [])
        self.assertEqual(bob.post(f"/api/watch/{watch_id}/stop", base_url=origin,
                                  headers=bob_headers, json={}).status_code, 404)
        self.assertTrue(alice.get("/api/status", base_url=origin).json["watches"][0]["active"])

    def test_public_site_opens_without_sign_in_and_isolates_browser_sessions(self):
        host = "public.example.test"
        origin = f"https://{host}"
        app = create_local_app(self.watcher, shared_host=host, session_key=b"test-session-key", public=True)
        first, second = app.test_client(), app.test_client()
        page = first.get("/", base_url=origin)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("Sign out", page.get_data(as_text=True))
        self.assertIn("Secure", page.headers["Set-Cookie"])
        csrf = re.search(r'name="watch-token" content="([^"]+)"', page.get_data(as_text=True))[1]
        self.assertEqual(first.get("/sign-in", base_url=origin).status_code, 404)
        self.assertEqual(first.get("/team", base_url=origin).status_code, 404)
        subscribed = first.post("/api/subscribe", base_url=origin, headers={"X-Watch-Token": csrf}, json={
            "endpoint": "https://fcm.googleapis.com/fcm/send/first",
            "keys": {"auth": "a" * 22, "p256dh": "b" * 87},
        })
        self.assertEqual(subscribed.status_code, 200)
        self.assertFalse(second.get("/api/status", base_url=origin).json["subscribed"])
        self.browse.search.return_value = []
        created = first.post("/api/watch", base_url=origin, headers={"X-Watch-Token": csrf}, data={
            "keywords": "Oikawa badge", "budget": "35", "zip": "10001",
        })
        self.assertEqual(created.status_code, 200)
        self.assertEqual(second.get("/api/status", base_url=origin).json["watches"], [])


if __name__ == "__main__":
    unittest.main()
