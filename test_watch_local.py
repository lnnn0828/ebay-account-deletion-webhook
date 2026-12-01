import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from watch_local import BrowseBudget, Watcher, create_local_app
from watch_matching import BrowsePaused, assess, demo_items, demo_target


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


if __name__ == "__main__":
    unittest.main()
