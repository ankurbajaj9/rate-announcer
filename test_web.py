"""
Unit tests for the web UI module (src/web.py).

Covers:
- _build_price_rows(): current-slot detection, level/threshold classification
- _next_announcement(): job filtering, countdown label formatting
"""

import unittest
import os
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pandas as pd

from src.web import _build_price_rows, _next_announcement, set_scheduler


class TestBuildPriceRows(unittest.TestCase):
    """Tests for _build_price_rows()."""

    def _make_series(self, values, start="2026-04-24 00:00", freq="15min", tz="Europe/Stockholm"):
        idx = pd.date_range(start, periods=len(values), freq=freq, tz=tz)
        return pd.Series(values, index=idx)

    def test_returns_empty_list_for_empty_series(self):
        self.assertEqual(_build_price_rows(pd.Series([], dtype=float)), [])

    def test_row_count_matches_series_length(self):
        prices = self._make_series([0.5, 0.6, 0.7, 0.8])
        rows = _build_price_rows(prices)
        self.assertEqual(len(rows), 4)

    def test_high_level_above_threshold(self):
        """Prices at or above 75 % of the daily max are classified as 'high'."""
        # daily max = 1.0, threshold = 0.75 → only 1.0 is high
        prices = self._make_series([0.3, 0.5, 1.0])
        rows = _build_price_rows(prices)
        self.assertEqual(rows[2]["level"], "high")

    def test_low_level_in_bottom_third(self):
        """Prices in the bottom 33 % of the range are classified as 'low'."""
        # range = 1.0 - 0.1 = 0.9, low boundary = 0.1 + 0.9*0.33 ≈ 0.397
        prices = self._make_series([0.1, 0.5, 1.0])
        rows = _build_price_rows(prices)
        self.assertEqual(rows[0]["level"], "low")

    def test_mid_level_in_middle(self):
        """Prices in the middle band are classified as 'mid'."""
        prices = self._make_series([0.1, 0.5, 1.0])
        rows = _build_price_rows(prices)
        self.assertEqual(rows[1]["level"], "mid")

    def test_current_slot_detected(self):
        """Exactly one row should have is_current=True for the live 15-min slot."""
        now_aware = pd.Timestamp.now(tz="Europe/Stockholm").floor("15min")
        start = now_aware - pd.Timedelta(minutes=15)
        idx = pd.date_range(start, periods=3, freq="15min")
        prices = pd.Series([0.3, 0.5, 0.4], index=idx)
        rows = _build_price_rows(prices)
        current_rows = [r for r in rows if r["is_current"]]
        self.assertEqual(len(current_rows), 1)
        self.assertEqual(current_rows[0]["time"], now_aware.strftime("%H:%M"))

    def test_no_current_slot_when_all_past(self):
        """No row is current when all timestamps are in the past."""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
        prices = self._make_series(
            [0.3, 0.5],
            start=yesterday,
        )
        rows = _build_price_rows(prices)
        self.assertFalse(any(r["is_current"] for r in rows))

    def test_price_converted_to_ore(self):
        """Price in the row dict should be öre/kWh (SEK × 100), rounded to 1 dp."""
        prices = self._make_series([0.8])
        rows = _build_price_rows(prices)
        self.assertAlmostEqual(rows[0]["price"], 80.0, places=1)

    def test_pct_field(self):
        """pct should be the price as a percentage of the daily max."""
        prices = self._make_series([0.5, 1.0])
        rows = _build_price_rows(prices)
        self.assertEqual(rows[0]["pct"], 50)
        self.assertEqual(rows[1]["pct"], 100)

    def test_pct_uses_each_rates_calendar_day(self):
        """Rates on a new day are measured against that day's maximum."""
        prices = self._make_series(
            [0.5, 1.0, 0.4, 0.8],
            start="2026-04-24 23:30",
        )
        rows = _build_price_rows(prices)
        self.assertEqual([row["pct"] for row in rows], [50, 100, 50, 100])


class TestNextAnnouncement(unittest.TestCase):
    """Tests for _next_announcement()."""

    def setUp(self):
        """Reset the module-level scheduler to None before each test."""
        set_scheduler(None)

    def test_returns_none_when_no_scheduler(self):
        result = _next_announcement()
        self.assertEqual(result, (None, None))

    def test_returns_none_when_no_upcoming_jobs(self):
        mock_scheduler = MagicMock()
        mock_scheduler.get_jobs.return_value = []
        set_scheduler(mock_scheduler)

        result = _next_announcement()
        self.assertEqual(result, (None, None))

    def test_ignores_non_notify_jobs(self):
        from src.notify import notify_google_home

        mock_scheduler = MagicMock()
        other_job = MagicMock()
        other_job.func = MagicMock()  # not notify_google_home
        other_job.next_run_time = datetime.now(tz=timezone.utc) + timedelta(minutes=5)
        mock_scheduler.get_jobs.return_value = [other_job]
        set_scheduler(mock_scheduler)

        result = _next_announcement()
        self.assertEqual(result, (None, None))

    def test_returns_nearest_notify_job(self):
        from src.notify import notify_google_home

        mock_scheduler = MagicMock()
        now = datetime.now(tz=timezone.utc)
        # Use +30 s buffer so integer-division by 60 reliably yields the expected minute count
        soon = now + timedelta(minutes=5, seconds=30)
        later = now + timedelta(minutes=30, seconds=30)

        job_soon = MagicMock(func=notify_google_home, next_run_time=soon)
        job_later = MagicMock(func=notify_google_home, next_run_time=later)
        mock_scheduler.get_jobs.return_value = [job_later, job_soon]
        set_scheduler(mock_scheduler)

        time_label, until_label = _next_announcement()
        self.assertEqual(time_label, soon.strftime("%H:%M:%S"))
        self.assertIn("5", until_label)

    def test_countdown_minutes_label(self):
        from src.notify import notify_google_home

        mock_scheduler = MagicMock()
        now = datetime.now(tz=timezone.utc)
        future = now + timedelta(minutes=45, seconds=30)

        job = MagicMock(func=notify_google_home, next_run_time=future)
        mock_scheduler.get_jobs.return_value = [job]
        set_scheduler(mock_scheduler)

        _, until_label = _next_announcement()
        self.assertIn("45", until_label)
        self.assertIn("min", until_label)

    def test_countdown_hours_label(self):
        from src.notify import notify_google_home

        mock_scheduler = MagicMock()
        now = datetime.now(tz=timezone.utc)
        future = now + timedelta(hours=2, minutes=30, seconds=30)

        job = MagicMock(func=notify_google_home, next_run_time=future)
        mock_scheduler.get_jobs.return_value = [job]
        set_scheduler(mock_scheduler)

        _, until_label = _next_announcement()
        self.assertIn("2h", until_label)
        self.assertIn("30", until_label)

    def test_countdown_exact_hours_label(self):
        from src.notify import notify_google_home

        mock_scheduler = MagicMock()
        now = datetime.now(tz=timezone.utc)
        future = now + timedelta(hours=3, seconds=30)

        job = MagicMock(func=notify_google_home, next_run_time=future)
        mock_scheduler.get_jobs.return_value = [job]
        set_scheduler(mock_scheduler)

        _, until_label = _next_announcement()
        self.assertEqual(until_label, "in 3h")

    def test_past_jobs_are_excluded(self):
        from src.notify import notify_google_home

        mock_scheduler = MagicMock()
        now = datetime.now(tz=timezone.utc)
        past = now - timedelta(minutes=10)

        job = MagicMock(func=notify_google_home, next_run_time=past)
        mock_scheduler.get_jobs.return_value = [job]
        set_scheduler(mock_scheduler)

        result = _next_announcement()
        self.assertEqual(result, (None, None))


class TestLoadPrices(unittest.TestCase):
    """Tests for _load_prices() — date validation and EUR→SEK conversion."""

    def test_returns_none_when_no_cache_file(self):
        from src.web import _load_prices

        with patch("src.web.os.path.exists", return_value=False):
            self.assertIsNone(_load_prices())

    def test_returns_none_when_cache_date_is_stale(self):
        from datetime import date, timedelta
        from src.web import _load_prices

        yesterday_str = (date.today() - timedelta(days=1)).isoformat()
        tz = "Europe/Stockholm"
        idx = pd.date_range(yesterday_str, periods=4, freq="15min", tz=tz)
        stale_series = pd.Series([100.0] * 4, index=idx)

        # New dict format: keyed on yesterday's date, not today's
        stale_cache = {yesterday_str: stale_series}

        with patch("src.web.os.path.exists", return_value=True), \
             patch("src.web.pd.read_pickle", return_value=stale_cache):
            result = _load_prices()
        self.assertIsNone(result)

    def test_returns_none_when_cache_date_is_stale_legacy_format(self):
        """Backward compat: old tuple format with a stale date still returns None."""
        from datetime import date, timedelta
        from src.web import _load_prices

        yesterday_str = (date.today() - timedelta(days=1)).isoformat()
        tz = "Europe/Stockholm"
        idx = pd.date_range(yesterday_str, periods=4, freq="15min", tz=tz)
        stale_series = pd.Series([100.0] * 4, index=idx)
        stale_cache = (yesterday_str, stale_series)  # legacy tuple format

        with patch("src.web.os.path.exists", return_value=True), \
             patch("src.web.pd.read_pickle", return_value=stale_cache):
            result = _load_prices()
        self.assertIsNone(result)

    def test_converts_eur_mwh_to_sek_kwh(self):
        from datetime import date
        from src.web import _load_prices

        today_str = date.today().isoformat()
        tz = "Europe/Stockholm"
        idx = pd.date_range(today_str, periods=4, freq="15min", tz=tz)
        eur_series = pd.Series([100.0] * 4, index=idx)  # 100 EUR/MWh
        # New dict format: cache stores both today and (optionally) tomorrow
        cache = {today_str: eur_series}
        fx_rate = 11.0  # 100 * 11 / 1000 = 1.1 SEK/kWh

        with patch("src.web.os.path.exists", return_value=True), \
             patch("src.web.pd.read_pickle", return_value=cache), \
             patch("src.web.get_eur_to_sek", return_value=fx_rate):
            result = _load_prices()

        self.assertIsNotNone(result)
        self.assertAlmostEqual(float(result.iloc[0]), 1.1)

    def test_converts_eur_mwh_to_sek_kwh_legacy_format(self):
        """Backward compat: old tuple format is still readable."""
        from datetime import date
        from src.web import _load_prices

        today_str = date.today().isoformat()
        tz = "Europe/Stockholm"
        idx = pd.date_range(today_str, periods=4, freq="15min", tz=tz)
        eur_series = pd.Series([100.0] * 4, index=idx)
        cache = (today_str, eur_series)  # legacy tuple format
        fx_rate = 11.0

        with patch("src.web.os.path.exists", return_value=True), \
             patch("src.web.pd.read_pickle", return_value=cache), \
             patch("src.web.get_eur_to_sek", return_value=fx_rate):
            result = _load_prices()

        self.assertIsNotNone(result)
        self.assertAlmostEqual(float(result.iloc[0]), 1.1)

    def test_loads_today_and_tomorrow_from_dict_cache(self):
        """Dict cache should merge both available days so the UI can render them."""
        from datetime import date, timedelta
        from src.web import _load_prices

        today = date.today()
        tomorrow = today + timedelta(days=1)
        tz = "Europe/Stockholm"
        today_idx = pd.date_range(today.isoformat(), periods=2, freq="15min", tz=tz)
        tomorrow_idx = pd.date_range(tomorrow.isoformat(), periods=2, freq="15min", tz=tz)
        cache = {
            today.isoformat(): pd.Series([100.0, 110.0], index=today_idx),
            tomorrow.isoformat(): pd.Series([120.0, 130.0], index=tomorrow_idx),
        }

        with patch("src.web.os.path.exists", return_value=True), \
             patch("src.web.pd.read_pickle", return_value=cache), \
             patch("src.web.get_eur_to_sek", return_value=11.0):
            result = _load_prices()

        self.assertIsNotNone(result)
        self.assertEqual(len(result), 4)
        self.assertEqual(result.index[0].date(), today)
        self.assertEqual(result.index[-1].date(), tomorrow)


class TestNotificationControl(unittest.TestCase):
    def setUp(self):
        from src.web import app

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.state_path = os.path.join(self.temp_dir.name, "notifications")
        self.state_patch = patch("src.notification_settings.STATE_FILE", self.state_path)
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)
        self.default_patch = patch("src.notification_settings.ENABLE_NOTIFICATIONS", True)
        self.default_patch.start()
        self.addCleanup(self.default_patch.stop)
        self.client = app.test_client()

    def test_mobile_table_headers_remain_available_to_assistive_technology(self):
        with patch("src.web._load_prices", return_value=None):
            html = self.client.get("/").get_data(as_text=True)

        self.assertIn("thead {\n        position: absolute;", html)
        self.assertEqual(html.count('<th scope="col">'), 5)

    def test_dashboard_has_manual_refresh_instead_of_auto_reload(self):
        with patch("src.web._load_prices", return_value=None):
            html = self.client.get("/").get_data(as_text=True)

        self.assertIn('class="refresh-button" onclick="location.reload()"', html)
        self.assertNotIn("setTimeout(() => location.reload()", html)

    def test_toggle_persists_across_requests_and_controls_both_audio_paths(self):
        from src.web import _csrf_token
        from src.notify import notify_google_home, notify_play_sound
        from src.notification_settings import notifications_enabled

        with patch("src.web._load_prices", return_value=None):
            self.assertIn(b"Disable notifications", self.client.get("/").data)
            response = self.client.post(
                "/notifications", data={"csrf_token": _csrf_token, "enabled": "false"}
            )
            self.assertEqual(response.status_code, 303)
            self.assertFalse(notifications_enabled())
            self.assertIn(b"Enable notifications", self.client.get("/").data)
            self.assertIn(b"Paused", self.client.get("/").data)
            status = self.client.get("/api/status").json
            self.assertFalse(status["notifications_enabled"])
            self.assertIsNone(status["next_announcement"])

            with patch("src.notify.gTTS") as tts, patch("src.notify._serve_file") as serve:
                self.assertTrue(notify_google_home("test"))
                self.assertTrue(notify_play_sound())
                tts.assert_not_called()
                serve.assert_not_called()

            response = self.client.post(
                "/notifications", data={"csrf_token": _csrf_token, "enabled": "true"}
            )
            self.assertEqual(response.status_code, 303)
            self.assertTrue(notifications_enabled())
            self.assertIn(b"Disable notifications", self.client.get("/").data)
            self.assertTrue(self.client.get("/api/status").json["notifications_enabled"])

    def test_rejects_missing_or_invalid_token_and_value(self):
        from src.web import _csrf_token
        from src.notification_settings import notifications_enabled

        self.assertEqual(self.client.post("/notifications", data={"enabled": "false"}).status_code, 403)
        self.assertEqual(self.client.post("/notifications", data={
            "csrf_token": "wrong", "enabled": "false"
        }).status_code, 403)
        self.assertEqual(self.client.post("/notifications", data={
            "csrf_token": _csrf_token, "enabled": "unexpected"
        }).status_code, 400)
        self.assertTrue(notifications_enabled())
        self.assertFalse(os.path.exists(self.state_path))

    def test_invalid_state_fails_closed_and_missing_state_uses_default(self):
        from src.notification_settings import notifications_enabled

        self.assertTrue(notifications_enabled())
        with open(self.state_path, "w", encoding="utf-8") as state:
            state.write("invalid")
        self.assertFalse(notifications_enabled())
        with patch("src.notification_settings.ENABLE_NOTIFICATIONS", False):
            os.unlink(self.state_path)
            self.assertFalse(notifications_enabled())

    def test_write_error_does_not_report_success(self):
        from src.web import _csrf_token

        with patch("src.web.set_notifications_enabled", side_effect=OSError("read only")):
            response = self.client.post(
                "/notifications", data={"csrf_token": _csrf_token, "enabled": "false"}
            )
        self.assertEqual(response.status_code, 503)
        self.assertFalse(os.path.exists(self.state_path))


if __name__ == "__main__":
    unittest.main()
