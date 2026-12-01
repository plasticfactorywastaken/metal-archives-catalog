from datetime import date
import io
import http.client
import json
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from catalog_mirror.store import Store
from catalog_mirror import upcoming


def document(body, modified="2026-12-01T13:30:42"):
    return {"id": 24, "link": upcoming.SOURCE_URL, "modified_gmt": modified, "content": {"rendered": body}}


def entry(band="Synthetic Band", title="Synthetic Album", label="Synthetic Label", qualifier=""):
    return f"{band} – <em>{title}</em> {qualifier} ({label})<br>"


def calendar(*entries, day="December 4, 2026"):
    return document(f"<p><strong>{day}</strong></p><p>" + "".join(entries or [entry()]) + "</p><p>Archive navigation</p>")


class UpcomingTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.settings = {"upcoming_feed_min_records": 1}

    def tearDown(self):
        self.store.close()

    def sync(self, value=None, **kwargs):
        value = value or calendar()
        with patch.object(upcoming.CalendarClient, "fetch", return_value=(value, "a" * 64)):
            return upcoming.run_upcoming_sync(self.store, self.settings, today=date(2026, 12, 1), **kwargs)

    def test_parse_metadata_only_ep_single_and_real_date_schema(self):
        value = calendar(entry(qualifier="EP"), entry(title="Excluded Song", qualifier="Single"), entry(band="Other Band", title="A Title (Edition)", label="Label (Europe)"))
        rows, diagnostics = upcoming.parse_calendar(value)
        self.assertEqual(len(rows), 2)
        self.assertEqual(diagnostics["singles_excluded"], 1)
        self.assertEqual(rows[0]["release_type"], "EP")
        self.assertEqual(rows[0]["name"], "Synthetic Album")
        self.assertEqual(rows[1]["label_name"], "Label (Europe)")
        self.assertNotIn("release_type", rows[1])
        self.assertEqual(rows[0]["expected_release_date"], "2026-12-04")
        self.assertTrue(rows[0]["entity_id"].startswith("hmq:"))
        self.assertEqual(rows[0]["source_system"], upcoming.SOURCE)
        self.assertNotIn("band_id", rows[0])
        self.assertNotIn("ma_release_id", rows[0])

    def test_id_stable_across_date_label_case_whitespace_and_unicode(self):
        first = upcoming.stable_calendar_id("Synthétic  Band", "  Album Title ")
        self.assertEqual(first, upcoming.stable_calendar_id("SYNTHÉTIC BAND", "album title"))
        first_rows, _ = upcoming.parse_calendar(calendar())
        next_rows, _ = upcoming.parse_calendar(calendar(entry(label="New Label"), day="January 8, 2027"))
        self.assertEqual(first_rows[0]["entity_id"], next_rows[0]["entity_id"])

    def test_unverified_provenance_source_checked_and_idempotent_repeat(self):
        first = self.sync()
        entity_id = upcoming.stable_calendar_id("Synthetic Band", "Synthetic Album")
        value = self.store.get("upcoming", entity_id)
        self.assertEqual(first["upcoming_feed_status"], "success")
        self.assertEqual(first["upcoming_feed_inserted"], 1)
        self.assertIsNone(value["last_checked"])
        self.assertEqual(value["verification_status"], "pending")
        self.assertTrue(value["source_checked_at"])
        self.assertNotEqual(value.get("ma_url"), upcoming.SOURCE_URL)
        before = len(list(self.store.iter_changes()))
        second = self.sync()
        self.assertEqual(second["upcoming_feed_unchanged"], 1)
        self.assertEqual(len(list(self.store.iter_changes())), before)
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM review_queue WHERE reason='verification_pending'").fetchone()[0], 0)
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM review_queue WHERE reason='independent_calendar_unverified'").fetchone()[0], 1)

    def test_reschedule_updates_one_row_and_preserves_manual_override(self):
        self.sync()
        entity_id = upcoming.stable_calendar_id("Synthetic Band", "Synthetic Album")
        self.store.set_override("upcoming", entity_id, "ecommerce_primary_class", "Manual class")
        result = self.sync(calendar(entry(label="Different Label"), day="January 8, 2027"))
        value = self.store.get("upcoming", entity_id)
        self.assertEqual(result["upcoming_feed_updated"], 1)
        self.assertEqual(self.store.summary()["entity_counts"], {"upcoming": 1})
        self.assertEqual(value["expected_release_date"], "2027-01-08")
        self.assertEqual(value["label_name"], "Different Label")
        self.assertEqual(value["ecommerce_primary_class"], "Manual class")

    def test_expiry_does_not_assert_release_and_today_stays_upcoming(self):
        old = calendar(entry(), day="November 30, 2026")
        result = self.sync(old)
        value = self.store.get("upcoming", upcoming.stable_calendar_id("Synthetic Band", "Synthetic Album"))
        self.assertFalse(value["is_upcoming"])
        self.assertEqual(value["lifecycle_status"], "date_passed_unconfirmed")
        self.assertEqual(value["active_status"], "active")
        self.assertEqual(value["source_system"], upcoming.SOURCE)
        self.assertEqual(result["upcoming_feed_expired"], 1)
        self.sync(calendar(day="December 1, 2026"))
        self.assertTrue(self.store.get("upcoming", value["entity_id"])["is_upcoming"])
        self.assertFalse(any(change["change_type"] == "upcoming_released" for change in self.store.iter_changes()))

    def test_healthy_absence_withdraws_without_removing_and_reappearance_returns(self):
        self.sync(calendar(entry(), entry(band="Second Band", title="Second Album")))
        entity_id = upcoming.stable_calendar_id("Synthetic Band", "Synthetic Album")
        result = self.sync(calendar(entry(band="Second Band", title="Second Album")))
        value = self.store.get("upcoming", entity_id)
        self.assertEqual(result["upcoming_feed_withdrawn"], 1)
        self.assertEqual(value["listing_status"], "withdrawn_from_calendar")
        self.assertEqual(value["lifecycle_status"], "withdrawn_from_calendar")
        self.assertFalse(value["is_upcoming"])
        self.assertEqual(value["active_status"], "active")
        self.assertEqual(value["source_system"], upcoming.SOURCE)
        self.assertEqual(value["source_url"], upcoming.SOURCE_URL)
        self.sync(calendar(entry(), entry(band="Second Band", title="Second Album")))
        self.assertTrue(self.store.get("upcoming", entity_id)["is_upcoming"])
        self.assertEqual(self.store.get("upcoming", entity_id)["listing_status"], "listed")

    def test_shrink_and_malformed_snapshot_do_not_withdraw(self):
        self.sync(calendar(*(entry(band=f"Synthetic Band {n}", title=f"Synthetic Album {n}") for n in range(4))))
        result = self.sync(calendar(entry(band="Synthetic Band 0", title="Synthetic Album 0")))
        self.assertEqual(result["upcoming_feed_status"], "partial")
        self.assertEqual(result["upcoming_feed_withdrawn"], 0)
        self.assertEqual(self.store.get_checkpoint(upcoming.CHECKPOINT)["trusted_record_count"], 4)
        result = self.sync(calendar(entry(), "Broken Band – <em>Missing label</em><br>"))
        self.assertEqual(result["upcoming_feed_status"], "partial")
        self.assertEqual(result["upcoming_feed_withdrawn"], 0)

    def test_failed_source_retains_records_and_last_success(self):
        self.sync()
        entity_id = upcoming.stable_calendar_id("Synthetic Band", "Synthetic Album")
        before = self.store.get("upcoming", entity_id)
        checked = self.store.get_checkpoint(upcoming.CHECKPOINT)["last_success_at"]
        with patch.object(upcoming.CalendarClient, "fetch", side_effect=upcoming.UpcomingBlocked("HTTP403")):
            result = upcoming.run_upcoming_sync(self.store, self.settings)
        self.assertEqual(result["upcoming_feed_failures"], 1)
        self.assertEqual(result["upcoming_feed_status"], "blocked")
        self.assertEqual(self.store.get("upcoming", entity_id), before)
        self.assertEqual(self.store.get_checkpoint(upcoming.CHECKPOINT)["last_success_at"], checked)

    def test_shared_run_does_not_start_finish_or_overwrite_run_metrics(self):
        run_id = self.store.start_run("weekly")
        self.store.update_run(run_id, api_status="blocked")
        result = self.sync(run_id=run_id)
        self.assertEqual(result["run_id"], run_id)
        runs = self.store.runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["status"], "running")
        self.assertEqual(runs[0]["api_status"], "blocked")
        self.assertIsNone(runs[0]["finished_at"])

    def test_ambiguous_identity_and_invalid_date_section(self):
        value = document("<p>December 4, 2026</p><p>" + entry() + "</p><p>January 8, 2027</p><p>" + entry() + entry(band="Other Band") + "</p>")
        rows, diagnostics = upcoming.parse_calendar(value)
        self.assertEqual(len(rows), 1)
        self.assertEqual(diagnostics["ambiguous_entries"], 1)
        value = document("<p>December 4, 2026</p>" + entry() + "<p>February 30, 2027</p>" + entry(band="Must Not Be Misdated"))
        rows, diagnostics = upcoming.parse_calendar(value)
        self.assertEqual(len(rows), 1)
        self.assertEqual(diagnostics["malformed_entries"], 1)

    def test_disabled_and_saved_retry_after_never_fetch(self):
        with patch.object(upcoming.CalendarClient, "fetch", side_effect=AssertionError("No request expected")):
            result = upcoming.run_upcoming_sync(self.store, {"upcoming_feed_enabled": False})
            self.assertEqual(result["upcoming_feed_status"], "disabled")
            self.store.set_checkpoint(upcoming.COOLDOWN_CHECKPOINT, {"until": 9999999999})
            result = upcoming.run_upcoming_sync(self.store, self.settings)
            self.assertEqual(result["upcoming_feed_status"], "blocked")


class CalendarTransportTests(unittest.TestCase):
    def fixture(self, robots=b"User-agent: *\nDisallow:\n", api=None):
        state = {"clock": 0, "calls": [], "sleeps": []}
        api = api if api is not None else json.dumps(calendar()).encode()
        class Response(io.BytesIO):
            status = 200
            def __init__(self, body, url, kind):
                super().__init__(body)
                self.url = url
                self.headers = {"Content-Type": kind, "Content-Length": str(len(body))}
            def geturl(self): return self.url
        class Opener:
            def open(self, request, **kwargs):
                state["calls"].append(request.full_url)
                if request.full_url == upcoming.ROBOTS_URL:
                    if isinstance(robots, Exception): raise robots
                    return Response(robots, request.full_url, "text/plain")
                if isinstance(api, Exception): raise api
                return Response(api, request.full_url, "application/json")
        def sleep(seconds):
            state["sleeps"].append(seconds)
            state["clock"] += seconds
        client = upcoming.CalendarClient(opener=Opener(), clock=lambda: state["clock"], sleep=sleep)
        return client, state

    def test_robots_first_eight_second_spacing_and_fixed_urls(self):
        client, state = self.fixture()
        result, digest = client.fetch()
        self.assertEqual(result["id"], 24)
        self.assertEqual(len(digest), 64)
        self.assertEqual(state["calls"], [upcoming.ROBOTS_URL, upcoming.API_URL])
        self.assertEqual(state["sleeps"], [8.0])
        with self.assertRaises(upcoming.UpcomingBlocked):
            client._request("https://evil.test/", 100, "json")

    def test_robots_disallow_or_http403_stops_without_second_request(self):
        denied = urllib.error.HTTPError(upcoming.ROBOTS_URL, 403, "Forbidden", {}, None)
        for robots in (b"User-agent: *\nDisallow: /wp-json/\n", denied):
            client, state = self.fixture(robots=robots)
            with self.assertRaises(upcoming.UpcomingBlocked): client.fetch()
            self.assertEqual(len(state["calls"]), 1)

    def test_crawl_delay_redirect_retry_after_and_size_cap(self):
        client, state = self.fixture(robots=b"User-agent: *\nDisallow:\nCrawl-delay: 12\n")
        client.fetch()
        self.assertEqual(state["sleeps"], [12.0])
        with self.assertRaises(upcoming.UpcomingBlocked):
            upcoming._NoRedirect().redirect_request(urllib.request.Request(upcoming.API_URL), None, 302, "Found", {}, upcoming.API_URL)
        error = urllib.error.HTTPError(upcoming.API_URL, 429, "Busy", {"Retry-After": "60"}, None)
        client, state = self.fixture(api=error)
        with self.assertRaises(upcoming.UpcomingBlocked) as raised: client.fetch()
        self.assertEqual(raised.exception.retry_after, "60")
        self.assertEqual(len(state["calls"]), 2)
        client, state = self.fixture(api=b"x" * (upcoming.MAX_BYTES + 1))
        with self.assertRaises(upcoming.UpcomingError): client.fetch()

    def test_malformed_robots_and_incomplete_response_fail_closed(self):
        for robots in (b"Upstream error", b"<html>User-agent: *</html>"):
            client, state = self.fixture(robots=robots)
            with self.assertRaises(upcoming.UpcomingError): client.fetch()
            self.assertEqual(len(state["calls"]), 1)
        client, state = self.fixture(api=http.client.IncompleteRead(b"partial", 100))
        with self.assertRaises(upcoming.UpcomingError): client.fetch()
        self.assertEqual(len(state["calls"]), 2)
        for value in ("NaN", "Infinity", "-Infinity"):
            self.assertIsNone(upcoming._retry_deadline(value))


if __name__ == "__main__":
    unittest.main()
