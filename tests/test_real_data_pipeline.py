from __future__ import annotations

import io
import json
import ssl
import sqlite3
import tempfile
import unittest
import urllib.error
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend import data_hub
from backend.data_hub import (
    DataHubError,
    actual_series_for_day,
    build_online_history,
    data_status,
    ingest_http_measurement,
    ingest_measurement,
)
from backend.device_io import DeviceIOError, load_device_config, save_device_config
from backend.lstm_forecast import ForecastDataError, forecast_day_ahead


FIXED_NOW = datetime(2026, 8, 23, 0, 0, tzinfo=timezone.utc)


def scenario() -> dict:
    return {
        "renewables": [
            {"kind": "wind", "rated_kw": 1200.0},
            {"kind": "pv", "rated_kw": 800.0},
        ],
        "buses": [{"p_load_kw": 1000.0}],
        "time": {"periods": 24, "load_multiplier": [1.0] * 24},
    }


def archive_payload(start: date, days: int = 60) -> dict:
    times = [
        f"{(start + timedelta(days=day)).isoformat()}T{hour:02d}:00"
        for day in range(days)
        for hour in range(24)
    ]
    count = len(times)
    shortwave = [max(0.0, 800.0 * (1.0 - abs((i % 24) - 12) / 6.0)) for i in range(count)]
    return {
        "latitude": 31.23,
        "longitude": 121.47,
        "elevation": 8.0,
        "timezone": "Asia/Shanghai",
        "utc_offset_seconds": 28800,
        "hourly_units": {
            "temperature_2m": "°C",
            "wind_speed_10m": "m/s",
            "wind_speed_100m": "m/s",
            "shortwave_radiation": "W/m²",
            "direct_radiation": "W/m²",
        },
        "hourly": {
            "time": times,
            "temperature_2m": [24.0 + (i % 24) * 0.1 for i in range(count)],
            "wind_speed_10m": [5.0 + (i % 5) * 0.1 for i in range(count)],
            "wind_speed_100m": [7.0 + (i % 5) * 0.1 for i in range(count)],
            "shortwave_radiation": shortwave,
            "direct_radiation": [value * 0.72 for value in shortwave],
        },
    }


class HistoricalWeatherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "data.sqlite3"
        self.start = date(2026, 6, 24)

    def tearDown(self) -> None:
        self.temp.cleanup()

    @patch("backend.data_hub._utc_now", return_value=FIXED_NOW)
    def test_exact_sixty_days_are_validated_cached_and_hashed(self, _clock) -> None:
        payload = archive_payload(self.start)
        with patch("backend.data_hub._json_get", return_value=payload) as request:
            history = build_online_history(
                scenario(), latitude=31.2, longitude=121.5, days=60, path=self.db
            )
        self.assertEqual(request.call_count, 1)
        meta = history["_meta"]
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(meta["retrieval_status"], "ok_live")
        self.assertEqual(meta["complete_natural_days"], 60)
        self.assertEqual(meta["complete_hour_count"], 1440)
        self.assertEqual(meta["timezone"], "Asia/Shanghai")
        self.assertEqual(meta["validation"]["missing_values"], 0)
        self.assertEqual(meta["request_status"], "success")
        self.assertEqual(meta["cache_status"], "miss_refreshed")
        self.assertEqual(meta["actual_days"], 60)
        self.assertEqual(meta["hourly_points"], 1440)
        self.assertEqual(meta["missing_points"], 0)
        self.assertEqual(meta["source_type"], "reanalysis")
        self.assertEqual(meta["model"], "best_match")
        self.assertEqual(len(meta["response_sha256"]), 64)
        self.assertEqual(len(history["wind_kw"]), 60)
        self.assertTrue(all(len(row) == 24 for row in history["wind_kw"]))
        self.assertEqual(history["weather"]["wind_speed_100m_ms"][0][0], 7.0)
        self.assertIn("direct_radiation_wm2", history["weather"])
        with closing(sqlite3.connect(self.db)) as connection:
            row = connection.execute(
                "SELECT status,payload_json,response_sha256 FROM weather_history_cache"
            ).fetchone()
        self.assertEqual(row[0], "ok")
        self.assertTrue(json.loads(row[1])["hourly"]["time"])
        self.assertEqual(row[2], meta["response_sha256"])

        with patch("backend.data_hub._json_get", side_effect=AssertionError("fresh cache should avoid HTTP")):
            cached = build_online_history(
                scenario(), latitude=31.2, longitude=121.5, days=60, path=self.db
            )
        self.assertEqual(cached["_meta"]["retrieval_status"], "ok_cached")
        self.assertTrue(cached["_meta"]["cache"]["hit"])

    @patch("backend.data_hub._utc_now", return_value=FIXED_NOW)
    def test_network_failure_is_explicit_and_never_synthetic(self, _clock) -> None:
        with patch("backend.data_hub._json_get", return_value=archive_payload(self.start)):
            build_online_history(scenario(), latitude=31.2, longitude=121.5, days=60, path=self.db)
        with patch("backend.data_hub._json_get", side_effect=DataHubError("network down")):
            degraded = build_online_history(
                scenario(), latitude=31.2, longitude=121.5, days=60,
                path=self.db, force_refresh=True,
            )
        self.assertEqual(degraded["_meta"]["status"], "degraded")
        self.assertEqual(degraded["_meta"]["retrieval_status"], "degraded_cached")
        self.assertIn("1440 remain missing", degraded["_meta"]["network_error"])
        self.assertEqual(
            degraded["_meta"]["network_diagnostics"]["failure_code"],
            "history_window_incomplete",
        )
        self.assertTrue(degraded["_meta"]["cache"]["stale"])
        with patch("backend.data_hub._json_get", side_effect=AssertionError("degraded cache stays explicit")):
            still_degraded = build_online_history(
                scenario(), latitude=31.2, longitude=121.5, days=60, path=self.db
            )
        self.assertEqual(still_degraded["_meta"]["retrieval_status"], "degraded_cached")
        self.assertIn("1440 remain missing", still_degraded["_meta"]["network_error"])

        other_db = Path(self.temp.name) / "empty.sqlite3"
        with patch("backend.data_hub._json_get", side_effect=DataHubError("network down")):
            with self.assertRaisesRegex(DataHubError, "no validated cache"):
                build_online_history(
                    scenario(), latitude=30.0, longitude=120.0, days=60, path=other_db
                )

    @patch("backend.data_hub._utc_now", return_value=FIXED_NOW)
    def test_missing_archive_value_is_rejected_not_zero_filled(self, _clock) -> None:
        payload = archive_payload(self.start)
        payload["hourly"]["wind_speed_100m"][25] = None
        with patch("backend.data_hub._json_get", return_value=payload):
            with self.assertRaises(DataHubError) as caught:
                build_online_history(
                    scenario(), latitude=31.2, longitude=121.5, days=60, path=self.db
                )
        self.assertEqual(caught.exception.failure_code, "history_sync_unavailable")
        self.assertEqual(caught.exception.diagnostics["missing_points"], 1)
        self.assertIn("no validated cache", str(caught.exception))

    @patch("backend.data_hub._utc_now", return_value=FIXED_NOW)
    def test_archive_recent_gap_is_filled_by_official_historical_forecast(self, _clock) -> None:
        archive = archive_payload(self.start)
        for variable in data_hub.HISTORY_VARIABLES:
            archive["hourly"][variable][-24:] = [None] * 24
        recent = archive_payload(self.start + timedelta(days=59), days=1)

        def request(url, _params, timeout=0):
            self.assertGreater(timeout, 0)
            if url == data_hub.OPEN_METEO_ARCHIVE:
                return archive
            if url == data_hub.OPEN_METEO_HISTORICAL_FORECAST:
                return recent
            raise AssertionError("Forecast endpoint must not be called after complete historical-forecast fill")

        with patch("backend.data_hub._json_get", side_effect=request) as mocked:
            history = build_online_history(
                scenario(), latitude=31.2, longitude=121.5, days=60, path=self.db
            )
        self.assertEqual(mocked.call_count, 2)
        meta = history["_meta"]
        self.assertEqual(meta["hourly_points"], 1440)
        self.assertEqual(meta["missing_points"], 0)
        self.assertTrue(meta["is_stitched"])
        self.assertEqual(meta["source_type_counts"], {"reanalysis": 1416, "model_forecast": 24})
        provenance = history["weather"]["point_provenance"]
        self.assertEqual(provenance[0][0]["dataset"], "archive_best_match")
        self.assertEqual(provenance[-1][-1]["dataset"], "historical_forecast_best_match")
        self.assertEqual(provenance[-1][-1]["source_type"], "model_forecast")

    @patch("backend.data_hub._utc_now", return_value=FIXED_NOW)
    def test_forecast_endpoint_is_final_real_fallback_not_synthesis(self, _clock) -> None:
        archive = archive_payload(self.start)
        historical = archive_payload(self.start + timedelta(days=59), days=1)
        for variable in data_hub.HISTORY_VARIABLES:
            archive["hourly"][variable][-24:] = [None] * 24
            historical["hourly"][variable] = [None] * 24
        recent_forecast = archive_payload(self.start + timedelta(days=59), days=1)

        responses = {
            data_hub.OPEN_METEO_ARCHIVE: archive,
            data_hub.OPEN_METEO_HISTORICAL_FORECAST: historical,
            data_hub.OPEN_METEO_FORECAST: recent_forecast,
        }
        with patch("backend.data_hub._json_get", side_effect=lambda url, *_args, **_kwargs: responses[url]) as mocked:
            history = build_online_history(
                scenario(), latitude=31.2, longitude=121.5, days=60, path=self.db
            )
        self.assertEqual(mocked.call_count, 3)
        last = history["weather"]["point_provenance"][-1][-1]
        self.assertEqual(last["dataset"], "forecast_past_days_best_match")
        self.assertEqual(last["provider_url"], data_hub.OPEN_METEO_FORECAST)
        self.assertNotIn("simulat", json.dumps(history["weather"]["point_provenance"]).lower())

    @patch("backend.data_hub._utc_now", return_value=FIXED_NOW)
    def test_archive_recent_date_rejection_uses_historical_forecast_for_full_window(self, _clock) -> None:
        historical = archive_payload(self.start)

        def request(url, *_args, **_kwargs):
            if url == data_hub.OPEN_METEO_ARCHIVE:
                raise DataHubError(
                    "requested date is not yet available",
                    failure_code="provider_http_error",
                    retryable=True,
                )
            if url == data_hub.OPEN_METEO_HISTORICAL_FORECAST:
                return historical
            raise AssertionError("Forecast endpoint must not run after full historical-forecast response")

        with patch("backend.data_hub._json_get", side_effect=request) as mocked:
            history = build_online_history(
                scenario(), latitude=31.2, longitude=121.5, days=60, path=self.db
            )
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(history["_meta"]["actual_days"], 60)
        self.assertEqual(history["_meta"]["source_type_counts"], {"model_forecast": 1440})
        self.assertFalse(history["_meta"]["is_stitched"])
        self.assertEqual(history["_meta"]["source"], "open_meteo_historical_forecast")
        self.assertEqual(history["_meta"]["provider_url"], data_hub.OPEN_METEO_HISTORICAL_FORECAST)
        self.assertEqual(
            history["weather"]["point_provenance"][0][0]["dataset"],
            "historical_forecast_best_match",
        )

    def test_windows_timezone_and_network_diagnostics_are_actionable(self) -> None:
        with patch("backend.data_hub.ZoneInfo", side_effect=RuntimeError("tzdata missing")):
            tz = data_hub.resolve_timezone("Asia/Shanghai")
        self.assertEqual(tz.utcoffset(datetime(2026, 8, 23)), timedelta(hours=8))

        blocked = PermissionError(13, "forbidden by access permissions")
        blocked.winerror = 10013
        with patch("backend.data_hub.urllib.request.getproxies", return_value={
            "https": "http://user:secret@proxy.example:8080"
        }):
            error = data_hub._network_error(data_hub.OPEN_METEO_ARCHIVE, urllib.error.URLError(blocked))
        details = error.api_details()
        self.assertEqual(details["failure_code"], "windows_socket_blocked")
        self.assertTrue(details["retryable"])
        self.assertEqual(details["proxy_schemes"], ["https"])
        self.assertNotIn("secret", json.dumps(details))

        tls = data_hub._network_error(
            data_hub.OPEN_METEO_ARCHIVE,
            ssl.SSLCertVerificationError(1, "certificate verify failed"),
        )
        self.assertEqual(tls.failure_code, "tls_certificate_error")


class MeasurementIngressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "measurements.sqlite3"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_dense_day_keeps_the_later_quarter_observations(self):
        data_hub.init_data_hub(self.db)
        first = datetime(2026, 8, 22, 16, 0, tzinfo=timezone.utc)
        with closing(sqlite3.connect(self.db)) as db:
            db.executemany(
                "INSERT INTO measurements(timestamp,load_kw,source,quality,created_at) VALUES (?,?,?,?,?)",
                [((first + timedelta(seconds=i)).isoformat(), 25.0, "field:meter", "measured_valid", FIXED_NOW.isoformat())
                 for i in range(10_000)] + [(FIXED_NOW.isoformat(), 95.0, "field:meter", "measured_valid", FIXED_NOW.isoformat())],
            )
            db.commit()
        forecast = {channel: {"forecast": [10.0] * 24} for channel in ("wind", "pv", "load")}
        with patch("backend.data_hub._utc_now", return_value=FIXED_NOW):
            actual, provenance = actual_series_for_day(
                forecast, local_day=date(2026, 8, 23), path=self.db, source_mode="device",
            )
        self.assertTrue(provenance["slot_observed"]["load_kw"][32])
        self.assertEqual(actual["load_kw"][32], 95.0)

    @patch("backend.data_hub._utc_now", return_value=FIXED_NOW)
    def test_http_source_and_quality_are_server_assessed(self, _clock) -> None:
        stored = ingest_http_measurement({
            "timestamp": FIXED_NOW.isoformat(),
            "device_id": "met-station-01",
            "source": "open_meteo_archive",
            "quality": "perfect_measured",
            "wind_height_m": 12.0,
            "radiation_interval": "interval_mean",
            "wind_speed_ms": 8.2,
            "irradiance_wm2": 720.0,
            "temperature_c": 28.0,
        }, self.db)
        self.assertEqual(stored["source"], "field_http:met-station-01")
        self.assertEqual(stored["quality"], "measured_valid")
        self.assertEqual(stored["freshness"]["status"], "fresh")
        self.assertEqual(stored["meta"]["claimed_source"], "open_meteo_archive")
        self.assertEqual(stored["meta"]["wind_height_m"], 12.0)
        self.assertEqual(stored["meta"]["radiation_interval"], "interval_mean")
        self.assertEqual(stored["units"]["irradiance_wm2"], "W/m²")

    @patch("backend.data_hub._utc_now", return_value=FIXED_NOW)
    def test_stale_suspect_future_and_naive_timestamps(self, _clock) -> None:
        stale = ingest_http_measurement({
            "timestamp": (FIXED_NOW - timedelta(hours=1)).isoformat(),
            "wind_speed_ms": 8.0,
        }, self.db)
        self.assertEqual(stale["quality"], "measured_stale")
        self.assertIn("stale_at_ingest", stale["quality_flags"])

        suspect = ingest_http_measurement({
            "timestamp": FIXED_NOW.isoformat(), "device_id": "extreme", "wind_speed_ms": 90.0,
        }, self.db)
        self.assertEqual(suspect["quality"], "measured_suspect")
        self.assertIn("wind_speed_ms:outside_plausible_range", suspect["quality_flags"])

        with self.assertRaisesRegex(DataHubError, "future"):
            ingest_http_measurement({
                "timestamp": (FIXED_NOW + timedelta(minutes=10)).isoformat(), "wind_speed_ms": 5.0,
            }, self.db)
        with self.assertRaisesRegex(DataHubError, "explicit UTC offset"):
            ingest_http_measurement({"timestamp": "2026-08-23T00:00:00", "wind_speed_ms": 5.0}, self.db)
        with self.assertRaisesRegex(DataHubError, "accepted range"):
            ingest_http_measurement({"timestamp": FIXED_NOW.isoformat(), "irradiance_wm2": 2500}, self.db)

    @patch("backend.data_hub._utc_now", return_value=FIXED_NOW)
    def test_simulator_is_never_reported_as_latest_physical_device(self, _clock) -> None:
        simulated = ingest_measurement({
            "timestamp": FIXED_NOW.isoformat(),
            "source": "field_device_simulator",
            "quality": "simulated_for_io_test",
            "wind_speed_ms": 5.0,
        }, self.db)
        status = data_status(self.db)
        self.assertIsNone(status["latest_device"])
        self.assertEqual(status["freshness"]["status"], "no_data")
        self.assertEqual(status["quality_state"], "no_data")
        self.assertEqual(status["latest_simulation"]["timestamp"], simulated["timestamp"])
        self.assertEqual(status["latest_simulation"]["source_type"], "simulation")
        forecast = {
            name: {"forecast": [value] * 24}
            for name, value in (("wind", 1.0), ("pv", 2.0), ("load", 3.0))
        }
        actual, provenance = actual_series_for_day(
            forecast, local_day=date(2026, 8, 23), scenario=scenario(), path=self.db
        )
        self.assertEqual(actual["wind_kw"], [1.0] * 96)
        self.assertEqual(provenance["excluded_simulation_samples"], 1)

        sensor = ingest_http_measurement({
            "timestamp": (FIXED_NOW - timedelta(seconds=5)).isoformat(),
            "device_id": "physical-01",
            "wind_speed_ms": 6.0,
        }, self.db)
        status = data_status(self.db)
        self.assertEqual(status["latest_device"]["timestamp"], sensor["timestamp"])
        self.assertEqual(status["source_type"], "sensor")
        self.assertEqual(status["latest_simulation"]["timestamp"], simulated["timestamp"])


class DeviceAndForecastContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_mqtt_configuration_is_validated_without_storing_a_password(self) -> None:
        path = Path(self.temp.name) / "device.json"
        cfg = load_device_config(path)
        self.assertEqual(cfg["station_id"], "lab_station_01")
        self.assertEqual(cfg["wind_height_m"], 10.0)
        self.assertEqual(cfg["radiation_interval"], "instantaneous")
        cfg["mqtt"].update({"enabled": True, "host": "mqtt.example.org", "tls": True})
        saved = save_device_config(cfg, path)
        self.assertEqual(saved["mqtt"]["password_env"], "HGP_MQTT_PASSWORD")
        self.assertNotIn("password", saved["mqtt"])
        cfg["mqtt"]["host"] = "bad host"
        with self.assertRaisesRegex(DeviceIOError, "hostname"):
            save_device_config(cfg, path)

    def test_lstm_rejects_unverified_open_meteo_claim_before_loading_torch(self) -> None:
        rows = [[1.0] * 24 for _ in range(30)]
        for source in ("open_meteo_archive", "open_meteo_stitched", "open_meteo_archive_cache"):
            history = {
                "wind_kw": rows,
                "pv_kw": rows,
                "load_kw": rows,
                "_meta": {"source": source},
            }
            with self.subTest(source=source):
                with self.assertRaisesRegex(ForecastDataError, "lacks validated retrieval provenance"):
                    forecast_day_ahead(scenario(), history)


class DataApiFailureContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        from app import create_app

        root = Path(self.temp.name)
        self.app = create_app({
            "TESTING": True,
            "DATABASE": str(root / "audit.sqlite3"),
            "DATA_DATABASE": str(root / "data.sqlite3"),
            "DEVICE_CONFIG": str(root / "device.json"),
        })
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_weather_buttons_receive_actionable_json_error_details(self) -> None:
        failure = DataHubError(
            "Open-Meteo HTTPS request failed (windows_socket_blocked)",
            failure_code="windows_socket_blocked",
            retryable=True,
            diagnostics={
                "endpoint_host": "archive-api.open-meteo.com",
                "proxy_configured": False,
                "action": "Allow outbound HTTPS TCP 443, then retry.",
            },
        )
        request_body = {"latitude": 31.2, "longitude": 121.5}
        with patch("app.fetch_online_current", side_effect=failure):
            live = self.client.post("/api/data/live/fetch", json=request_body)
        self.assertEqual(live.status_code, 502)
        live_error = live.get_json()["error"]
        self.assertEqual(live_error["code"], "E_ONLINE_WEATHER")
        self.assertEqual(live_error["details"]["failure_code"], "windows_socket_blocked")
        self.assertTrue(live_error["details"]["retryable"])
        self.assertIn("TCP 443", live_error["details"]["action"])

        with patch("app.build_online_history", side_effect=failure):
            history = self.client.post(
                "/api/data/history/sync",
                json={**request_body, "days": 60, "force_refresh": True},
            )
        self.assertEqual(history.status_code, 502)
        history_error = history.get_json()["error"]
        self.assertEqual(history_error["code"], "E_HISTORY_SYNC")
        self.assertEqual(history_error["details"]["endpoint_host"], "archive-api.open-meteo.com")

    def test_invalid_weather_config_is_a_422_not_a_network_failure(self) -> None:
        live = self.client.post(
            "/api/data/live/fetch", json={"latitude": 1000, "longitude": 121.5}
        )
        self.assertEqual(live.status_code, 422)
        self.assertEqual(live.get_json()["error"]["code"], "E_LOCATION")

        history = self.client.post(
            "/api/data/history/sync",
            json={"latitude": 31.2, "longitude": 121.5, "days": 61},
        )
        self.assertEqual(history.status_code, 422)
        self.assertEqual(history.get_json()["error"]["code"], "E_HISTORY_SYNC")


class TargetWeatherTests(unittest.TestCase):
    def test_tls_eof_retries_the_same_url_with_certificate_verification(self):
        error = urllib.error.URLError(ssl.SSLEOFError(8, "unexpected EOF"))
        with patch("backend.data_hub.urllib.request.urlopen",
                   side_effect=[error, io.BytesIO(b'{"current": {}}')]) as request:
            result = data_hub._json_get(data_hub.OPEN_METEO_FORECAST, {"latitude": 30})
        self.assertEqual(result, {"current": {}})
        first, retry = request.call_args_list
        self.assertEqual(first.args[0].full_url, retry.args[0].full_url)
        context = retry.kwargs["context"]
        self.assertEqual(context.maximum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_target_pv_uses_radiation_at_the_end_of_the_dispatch_hour(self):
        cfg = data_hub.DEFAULT_CONFIG
        tz = data_hub.resolve_timezone(cfg["timezone"])
        start = int(datetime(2026, 8, 23, tzinfo=tz).timestamp())
        hourly = {
            "time": [start + n * 3600 for n in range(25)],
            "temperature_2m": [25] * 25, "wind_speed_80m": [4] * 25,
            "wind_speed_120m": [8] * 25, "shortwave_radiation": [0] * 25,
        }
        hourly["shortwave_radiation"][13] = 500
        units = {
            "temperature_2m": "°C", "wind_speed_80m": "m/s", "wind_speed_120m": "m/s",
            "shortwave_radiation": "W/m²",
        }
        with patch("backend.data_hub._json_get", return_value={"hourly": hourly, "hourly_units": units}):
            power, source = data_hub.fetch_online_day_ahead_weather(
                scenario(), latitude=31.2, longitude=121.5, day=date(2026, 8, 23), cfg=cfg,
            )
        self.assertEqual(source["source_type"], "model_forecast")
        self.assertAlmostEqual(power["pv"][12], 800 * .5 * (1 - .004 * 15))
        self.assertEqual(power["pv"][13], 0)
        self.assertEqual(power["wind"][0], data_hub.wind_power_from_speed(6.0, 1200, cfg))

    def test_current_weather_rejects_future_timestamp_and_accepts_zero_ghi(self):
        stamp = int(FIXED_NOW.timestamp())
        payload = {
            "current": {"time": stamp, "interval": 900, "temperature_2m": 20,
                        "wind_speed_80m": 4, "wind_speed_120m": 8, "shortwave_radiation_instant": 0},
            "current_units": {"temperature_2m": "°C", "wind_speed_80m": "m/s",
                              "wind_speed_120m": "m/s", "shortwave_radiation_instant": "W/m²"},
        }
        with tempfile.TemporaryDirectory() as directory, patch(
            "backend.data_hub._utc_now", return_value=FIXED_NOW,
        ), patch("backend.data_hub._json_get", return_value=payload):
            path = Path(directory) / "weather.sqlite3"
            result = data_hub.fetch_online_current(scenario(), latitude=31.2, longitude=121.5, path=path)
            self.assertEqual(result["pv_kw"], 0.0)
            self.assertEqual(result["source_type"], "model_forecast")
            payload["current"]["time"] += 900
            with self.assertRaisesRegex(DataHubError, "future"):
                data_hub.fetch_online_current(scenario(), latitude=31.2, longitude=121.5, path=path)


if __name__ == "__main__":
    unittest.main()
