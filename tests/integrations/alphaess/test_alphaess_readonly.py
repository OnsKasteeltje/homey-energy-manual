#!/usr/bin/env python3
"""Focused safety/decoding checks; no hardware/network writes."""
import importlib.util
import contextlib
import io
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[3] / "services/pi/integrations/alphaess/collect_readonly.py"
spec = importlib.util.spec_from_file_location("alphaess_collect_readonly", SOURCE)
alpha = importlib.util.module_from_spec(spec)
spec.loader.exec_module(alpha)


def reply(tx, words):
    data = struct.pack(">BB", 3, len(words) * 2) + struct.pack(">" + "H" * len(words), *words)
    return struct.pack(">HHHB", tx, 0, len(data) + 1, alpha.UNIT_ID) + data


def battery_words():
    words = [0] * 46
    def put(addr, value):
        words[addr - 0x0100] = value
    # Synthetic representative diagnostics, not private household telemetry.
    put(0x0100, 258)
    put(0x0107, 3210)
    put(0x010A, 3240)
    put(0x010B, 2)
    put(0x010E, 1)
    put(0x0111, 620)
    put(0x0112, 1560)
    put(0x0115, 102)
    put(0x011C, 0x8000)
    put(0x011D, 1)
    put(0x011F, 2)
    put(0x012C, 1600)
    put(0x012D, 4025)
    put(0x0102, 576)       # 57.6%
    put(0x010D, 160)       # 16.0 C min cell temperature
    put(0x0110, 200)       # 20.0 C max cell temperature
    put(0x0118, 2)
    put(0x0119, 80)        # 8.0 kWh
    put(0x011B, 1000)
    put(0x0120, 0)
    put(0x0121, 444)       # 44.4 kWh
    put(0x0122, 0)
    put(0x0123, 392)       # 39.2 kWh
    put(0x0124, 0)
    put(0x0125, 493)       # 49.3 kWh - unverified
    put(0x0126, 862)
    return words


class FakeSocket:
    def __init__(self, replies):
        self.buffer = b"".join(replies)
        self.sent = []
    def __enter__(self):
        return self
    def __exit__(self, *_):
        return None
    def settimeout(self, *_):
        return None
    def sendall(self, data):
        self.sent.append(data)
    def recv(self, count):
        part, self.buffer = self.buffer[:count], self.buffer[count:]
        return part


class AlphaESSReadonlyTests(unittest.TestCase):
    def fake(self):
        return FakeSocket([reply(1, battery_words()), reply(2, [0, 798])])

    def test_one_connection_two_fc03_reads_and_app_correlated_values(self):
        fake = self.fake()
        with patch.object(alpha.socket, "create_connection", return_value=fake) as connect:
            output = alpha.collect("192.0.2.2")
        self.assertEqual(connect.call_count, 1)
        self.assertEqual([p[7] for p in fake.sent], [3, 3])
        self.assertEqual([struct.unpack(">HH", p[8:12]) for p in fake.sent], [(0x0100, 46), (0x040C, 2)])
        self.assertEqual(output["quality"], "OBSERVED_PI_POLL_TIME")
        self.assertFalse(output["eligibleForControl"])
        self.assertFalse(output["eligibleForHouseBalance"])
        self.assertFalse(output["controlWrites"])
        m = output["measurements"]
        self.assertEqual(m["socPct"], 57.6)
        self.assertEqual(m["moduleCount"], 2)
        self.assertEqual(m["cellTempMinC"], 16.0)
        self.assertEqual(m["cellTempMaxC"], 20.0)
        self.assertEqual(m["nominalCapacityKWh"], 8)
        self.assertEqual(m["sohPct"], 100)
        self.assertEqual(m["chargeTotalKWh"], 44.4)
        self.assertEqual(m["dischargeTotalKWh"], 39.2)
        self.assertEqual(m["gridChargeReportedKWh"], 49.3)
        self.assertEqual(m["batteryDcPowerW"], 862)
        self.assertEqual(m["inverterAcPowerW"], 798)
        expected = {"batteryReportedVoltageV":25.8,"cellVoltageMinV":3.21,"cellVoltageMaxV":3.24,"cellTempMinModuleId":2,"cellTempMaxModuleId":1,"bmsMaxChargeCurrentA":62,"bmsMaxDischargeCurrentA":156,"bmsVersionRaw":102,"bmsWarningMask":2147483649,"bmsFaultMask":2,"bmsMaxChargePowerW":1600,"bmsMaxDischargePowerW":4025}
        self.assertEqual({key: m[key] for key in expected}, expected)

    def test_negative_power_decode_and_failed_connection_has_no_measurements(self):
        words = battery_words()
        words[0x0126 - 0x0100] = 65536 - 860
        self.assertEqual(alpha.decode(words, [65535, 65536 - 800])["batteryDcPowerW"], -860)
        self.assertEqual(alpha.decode(words, [65535, 65536 - 800])["inverterAcPowerW"], -800)
        with patch.object(alpha.socket, "create_connection", side_effect=ConnectionRefusedError):
            unavailable = alpha.collect("192.0.2.2")
        self.assertEqual(unavailable["quality"], "UNAVAILABLE")
        self.assertIsNone(unavailable["measurements"])

    def test_invalid_cell_temperature_fail_closed(self):
        words = battery_words()
        words[0x010D - 0x0100] = 300  # Min 30 C > Max 20 C
        with self.assertRaisesRegex(ValueError, "INVALID_CELL_TEMPERATURE"):
            alpha.decode(words, [0, 798])
        words = battery_words()
        words[0x010D - 0x0100] = 65536 - 410  # -41 C
        with self.assertRaisesRegex(ValueError, "INVALID_CELL_TEMPERATURE"):
            alpha.decode(words, [0, 798])

    def test_invalid_optional_diagnostics_preserve_core_and_zero_limit(self):
        words = battery_words()
        words[0x0107 - 0x0100] = 65535
        words[0x010B - 0x0100] = 3
        words[0x0111 - 0x0100] = 65535
        words[0x012C - 0x0100] = 0
        data = alpha.decode(words, [0, 798])
        for key in ("cellVoltageMinV", "cellVoltageMaxV",
                    "cellTempMinModuleId", "bmsMaxChargeCurrentA"):
            self.assertIsNone(data[key])
        self.assertEqual(data["bmsMaxChargePowerW"], 0)
        self.assertEqual(data["inverterAcPowerW"], 798)

    def test_bad_reply_and_implausible_soc_fail_closed(self):
        invalid = self.fake()
        invalid.buffer = invalid.buffer[:0] + bytes([0xFF]) + invalid.buffer[1:]
        with patch.object(alpha.socket, "create_connection", return_value=invalid):
            self.assertIsNone(alpha.collect("192.0.2.2")["measurements"])
        words = battery_words()
        words[0x0102 - 0x0100] = 1200
        with patch.object(alpha.socket, "create_connection", return_value=FakeSocket([
                reply(1, words), reply(2, [0, 798])])):
            self.assertEqual(alpha.collect("192.0.2.2")["errorCode"], "INVALID_BATTERY_IDENTITY")

    def test_archive_requires_existing_db_and_is_idempotent_and_isolated(self):
        with patch.object(alpha.socket, "create_connection", return_value=self.fake()):
            snapshot = alpha.collect("192.0.2.2")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "ems-history.sqlite"
            with self.assertRaises(FileNotFoundError):
                alpha.archive_snapshot(path, snapshot)
            with sqlite3.connect(path) as con:
                con.executescript("""
                CREATE TABLE devices (id INTEGER PRIMARY KEY, source TEXT,
                    source_device_id TEXT, device_key TEXT UNIQUE, name TEXT, device_type TEXT);
                CREATE TABLE metrics (id INTEGER PRIMARY KEY, metric_key TEXT UNIQUE,
                    unit TEXT, value_type TEXT, description TEXT);
                CREATE TABLE measurements (id INTEGER PRIMARY KEY, ts_utc TEXT,
                    device_id INTEGER, metric_id INTEGER, value_real REAL,
                    quality TEXT, source_resolution_seconds INTEGER,
                    UNIQUE(ts_utc, device_id, metric_id));
                """)
            self.assertEqual(alpha.archive_snapshot(path, snapshot, sample_validity_sec=300), len(alpha.ARCHIVE_METRICS))
            self.assertEqual(alpha.archive_snapshot(path, snapshot), 0)
            with sqlite3.connect(path) as con:
                self.assertEqual(con.execute("SELECT count(*) FROM devices").fetchone()[0], 1)
                self.assertEqual(con.execute("SELECT count(*) FROM measurements").fetchone()[0], len(alpha.ARCHIVE_METRICS))
                self.assertEqual(con.execute("SELECT count(*) FROM metrics WHERE metric_key LIKE 'battery_%'").fetchone()[0], 18)
                self.assertEqual(con.execute("SELECT DISTINCT source_resolution_seconds FROM measurements").fetchone()[0], 300)
            snapshot["sampledAtUtc"] = "2026-01-01T00:00:00+00:00"
            snapshot["measurements"]["cellVoltageMinV"] = None
            self.assertEqual(alpha.archive_snapshot(path, snapshot), len(alpha.ARCHIVE_METRICS) - 1)
            with sqlite3.connect(path) as con:
                self.assertIsNone(con.execute("SELECT x.value_real FROM measurements x JOIN metrics m ON m.id=x.metric_id WHERE x.ts_utc=? AND m.metric_key='battery_cell_voltage_min_v'", (snapshot["sampledAtUtc"],)).fetchone())
            with self.assertRaisesRegex(ValueError, "INVALID_SAMPLE_VALIDITY"):
                alpha.archive_snapshot(path, snapshot, sample_validity_sec=600)

    def test_archive_failure_is_nonzero(self):
        with patch.object(alpha.socket, "create_connection", return_value=self.fake()):
            observed = alpha.collect("192.0.2.3")
        with patch.object(alpha, "collect", return_value=observed), patch.object(
            alpha, "archive_snapshot", side_effect=sqlite3.OperationalError("locked")
        ), contextlib.redirect_stdout(io.StringIO()) as output:
            code = alpha.main(["--host", "192.0.2.3", "--archive-db", "/nonexistent/db"])
        self.assertEqual(code, 2)
        self.assertIn('"archiveStatus": "FAILED"', output.getvalue())

    def test_disabled_timer_and_deploy_boundaries(self):
        root = SOURCE.parents[4]
        service = (root / "deploy/systemd/ems-alphaess-readonly.service").read_text()
        timer = (root / "deploy/systemd/ems-alphaess-readonly.timer").read_text()
        installer = (root / "deploy/install/install_alphaess_readonly_v0_2.sh").read_text()
        deploy = (root / "scripts/deploy_ems_pi.sh").read_text()
        drift = (root / "scripts/ems_pi_drift_check.sh").read_text()
        self.assertIn("EnvironmentFile=/etc/ems/alphaess-readonly.env", service)
        self.assertIn("--sample-validity-sec 300", service)
        self.assertIn("OnCalendar=*-*-* *:00/5:00", timer)
        self.assertNotIn("systemctl enable", installer)
        self.assertNotIn("enable --now ems-alphaess", deploy)
        self.assertIn("TARGET_ALPHAESS_RUNTIME", installer + deploy + drift)
        self.assertIn("TARGET-STRUCTURE ALPHAESS", drift)



if __name__ == "__main__":
    unittest.main()
