#!/usr/bin/env python3
"""KISS regressions for measured P1 and cumulative PV energy, no pytest."""
import importlib.util
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj

builder = load("services/pi/history/build_house_energy_history.py", "kiss_builder")
api = load("services/pi/api/web-data/server.py", "kiss_api")


def fixtures(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE devices (id INTEGER PRIMARY KEY, device_key TEXT);
        CREATE TABLE metrics (id INTEGER PRIMARY KEY, metric_key TEXT);
        CREATE TABLE measurements (
            ts_utc TEXT, device_id INTEGER, metric_id INTEGER,
            value_real REAL, source_resolution_seconds INTEGER, quality TEXT
        );
    """)
    for i, name in enumerate(("grid_p1", "pv_solaredge", "pv_goodwe4200", "pv_goodwe2000"), 1):
        db.execute("INSERT INTO devices VALUES (?,?)", (i, name))
    for i, name in enumerate(("energy_import_kwh", "energy_export_kwh", "energy_produced_kwh"), 1):
        db.execute("INSERT INTO metrics VALUES (?,?)", (i, name))
    return db


class HistoryKissTest(unittest.TestCase):
    def test_solaredge_source_cutover_preserves_p1_and_sems(self):
        # Exercise archive -> derived interval as one regression, including
        # a rollback to a legacy snapshot and a later official-source baseline.
        from test_history_archive_counters import _create_db, _load_archive

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "counter.sqlite"
            _create_db(path)
            archive = _load_archive()
            samples = [
                ("2026-11-03T10:13:00.052Z", 17812.236, None),
                ("2026-11-03T10:18:00.052Z", 17812.324, None),
                ("2026-11-03T10:23:00.052Z", 17812.324, None),
                ("2026-12-21T08:45:00Z", 17812.324, None),
                ("2026-12-21T08:50:00Z", 18017.346, 2),
                ("2026-12-21T08:55:00Z", 18017.356, 2),
                ("2026-12-21T09:00:00Z", 17812.324, None),
                ("2026-12-21T09:05:00Z", 18017.366, 2),
                ("2026-12-21T09:10:00Z", 18017.386, 2),
            ]
            for i, (stamp, energy, epoch) in enumerate(samples):
                pv = {"solaredge_energy_kwh": energy}
                if epoch is not None:
                    pv["solaredge_source_epoch"] = epoch
                archive.archive_state_history({
                    "meta": {"source_sample_at": stamp,
                             "min_publish_interval_sec": 300},
                    "grid": {"energy_import_kwh": 100 + 0.1 * i,
                             "energy_export_kwh": 50 + 0.02 * i},
                    "pv": pv,
                    "balance": {"control_gate": {"grid_measurement_valid": True}},
                }, path)
            # Duplicate timestamp from official app must not tag an old row.
            archive.archive_state_history({
                "meta": {"source_sample_at": samples[3][0]},
                "pv": {"solaredge_energy_kwh": 18017.346,
                       "solaredge_source_epoch": 2},
            }, path)
            with sqlite3.connect(path) as db:
                db.execute("""
                    CREATE TABLE goodwe_sems_curve_15m (
                        slot_start_utc TEXT, energy_kwh REAL,
                        coverage_seconds INTEGER
                    )
                """)
                db.executemany("INSERT INTO goodwe_sems_curve_15m VALUES (?, ?, 900)", [
                    ("2026-12-21T08:45:00+00:00", 0.3),
                    ("2026-12-21T09:00:00+00:00", 0.3),
                ])
            builder.build(path)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("""
                    SELECT COUNT(*) FROM measurements x
                    JOIN metrics m ON m.id=x.metric_id
                    WHERE m.metric_key='solaredge_source_epoch'
                """).fetchone()[0], 4)
                legacy = db.execute("""
                    SELECT SUM(pv_solaredge_kwh) FROM house_energy_intervals
                    WHERE end_ts_utc <= '2026-11-03T10:18:00.052Z'
                """).fetchone()[0]
                self.assertAlmostEqual(legacy, 0.088)
                rows = db.execute("""
                    SELECT end_ts_utc, import_kwh, export_kwh, pv_solaredge_kwh,
                           pv_goodwe_sems_kwh, pv_total_kwh, pv_quality, p1_quality
                    FROM house_energy_intervals
                    WHERE start_ts_utc >= '2026-12-21T08:45:00Z'
                    ORDER BY end_ts_utc
                """).fetchall()
                self.assertEqual(len(rows), 5)
                for row, expected in zip(rows, (None, 0.01, None, None, 0.02)):
                    _, imp, exp, se, gw, pv, pv_quality, p1_quality = row
                    self.assertAlmostEqual(imp, 0.1)
                    self.assertAlmostEqual(exp, 0.02)
                    self.assertAlmostEqual(gw, 0.1)
                    self.assertEqual(p1_quality, "observed")
                    if expected is None:
                        self.assertIsNone(se)
                        self.assertIsNone(pv)
                        self.assertEqual(pv_quality, "gap")
                    else:
                        self.assertAlmostEqual(se, expected)
                        self.assertAlmostEqual(pv, expected + 0.1)
                        self.assertEqual(pv_quality, "estimated")


    def test_missing_goodwe_quarter_is_zero_only_without_sun(self):
        # Sunrise 22 December 2026 is 07:49 UTC, sunset 15:26 UTC.
        cases = {
            "2026-12-22T02:00:00+00:00": 0.0,    # night
            "2026-12-22T07:30:00+00:00": 0.0,    # last quarter before sunrise
            "2026-12-22T07:45:00+00:00": None,   # contains sunrise
            "2026-12-22T11:00:00+00:00": None,   # daylight gap
            "2026-12-22T11:15:00+00:00": 0.4,    # measured
            "2026-12-22T15:15:00+00:00": None,   # contains sunset
            "2026-12-22T15:30:00+00:00": 0.0,    # after sunset
            "2026-06-21T03:15:00+00:00": None,   # summer: already light
        }
        measured = {datetime.fromisoformat("2026-12-22T11:15:00+00:00"): 0.4}
        for text, expected in cases.items():
            start = datetime.fromisoformat(text)
            if start < builder.SEMS_CUTOVER_UTC:
                self.assertFalse(builder._sun_is_down(start), text)
                continue
            self.assertEqual(builder._sems_interval_energy(
                start, start + timedelta(minutes=15), measured), expected, text)

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "counter.sqlite"
            db = fixtures(path)
            for i, minute in enumerate((0, 5, 10)):
                for device, metric, value in (
                    (1, 1, 100 + 0.1 * i), (1, 2, 50), (2, 3, 1000)):
                    db.execute("INSERT INTO measurements VALUES (?,?,?,?,?,?)", (
                        f"2026-12-22T02:{minute:02d}:00Z", device, metric, value,
                        300, "observed"))
            db.commit()
            db.close()
            builder.build(path)
            with sqlite3.connect(path) as db:
                rows = db.execute("SELECT pv_goodwe_sems_kwh,pv_total_kwh,house_kwh,"
                                  "pv_quality FROM house_energy_intervals").fetchall()
            self.assertEqual(len(rows), 2)
            for sems, total, house, quality in rows:
                self.assertEqual((sems, total, quality), (0, 0, "estimated"))
                self.assertAlmostEqual(house, 0.1)

    def test_mixed_timestamp_precision_keeps_correct_order(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "counter.sqlite"
            db = fixtures(path)
            samples = (
                ("2026-09-19T20:00:00Z", 100.0),
                ("2026-09-19T20:00:00.481Z", 100.0),
                ("2026-09-19T20:05:00Z", 100.4),
            )
            for ts, imported in samples:
                for device, metric, value in (
                    (1, 1, imported), (1, 2, 50.0),
                    (2, 3, 1000.0), (3, 3, 2000.0), (4, 3, 3000.0),
                ):
                    db.execute("INSERT INTO measurements VALUES (?,?,?,?,?,?)",
                               (ts, device, metric, value, 300, "observed"))
            db.commit()
            db.close()
            builder.build(path)
            with sqlite3.connect(path) as db:
                rows = db.execute("SELECT import_kwh,quality FROM house_energy_intervals").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertAlmostEqual(rows[0][0], 0.4)
            self.assertEqual(rows[0][1], "observed")

    def test_oct9_delayed_inverter_does_not_hide_measured_house(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "counter.sqlite"
            db = fixtures(path)
            start = datetime(2026, 10, 9, 6, tzinfo=timezone.utc)
            for i in range(52):
                ts = (start + timedelta(minutes=5*i)).isoformat().replace("+00:00", "Z")
                values = (
                    (1, 1, 100 + .2*i), (1, 2, 50.0),
                    (2, 3, 1000 if i < 50 else 1000.456),
                    (3, 3, 2000 + .01*i), (4, 3, 3000.0),
                )
                for device, metric, value in values:
                    db.execute("INSERT INTO measurements VALUES (?,?,?,?,?,?)",
                               (ts, device, metric, value, 300, "observed"))
            db.commit()
            db.close()
            builder.build(path)
            with sqlite3.connect(path) as db:
                rows = db.execute("""
                    SELECT import_kwh,pv_total_kwh,house_kwh,p1_quality,pv_quality
                    FROM house_energy_intervals ORDER BY end_ts_utc
                """).fetchall()
            self.assertEqual(len(rows), 51)
            self.assertTrue(all(r[2] is not None for r in rows))
            self.assertAlmostEqual(sum(r[0] for r in rows), 10.2)
            self.assertAlmostEqual(sum(r[1] for r in rows), .966)
            self.assertAlmostEqual(sum(r[2] for r in rows), 11.166)
            self.assertTrue(all(r[3] == "observed" for r in rows))
            self.assertTrue(all(r[4] == "estimated" for r in rows[:50]))
            self.assertEqual(rows[50][4], "observed")
            # The delayed SolarEdge counter step is distributed across the
            # repeated observed plateau; P1 and total energy stay unchanged.
            expected_plateau_pv = .01 + (.456 / 50.0)
            self.assertAlmostEqual(rows[48][1], expected_plateau_pv)
            self.assertAlmostEqual(rows[49][1], expected_plateau_pv)
            self.assertAlmostEqual(rows[50][1], .01)

    def test_hourly_api_restores_simple_house_balance(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "history.sqlite"
            with sqlite3.connect(path) as db:
                db.execute("""
                    CREATE TABLE house_energy_intervals (
                        start_ts_utc TEXT, end_ts_utc TEXT, duration_seconds INTEGER,
                        import_kwh REAL, export_kwh REAL,
                        pv_solaredge_kwh REAL, pv_goodwe4200_kwh REAL,
                        pv_goodwe2000_kwh REAL, pv_total_kwh REAL, house_kwh REAL,
                        quality TEXT, discontinuity_reason TEXT
                    )
                """)
                db.executemany("INSERT INTO house_energy_intervals VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
                    ("2026-10-09T06:00:00Z", "2026-10-09T07:00:00Z", 3600,
                     7.93, 0, 0, 0, 0, 0, 7.93, "observed", None),
                    ("2026-10-09T07:00:00Z", "2026-10-09T08:00:00Z", 3600,
                     3.79, 0, .1, .1, .1, .3, 4.09, "observed", None),
                ])
            api.HISTORY_DB = str(path)
            result = api.history_resource("day", "2026-10-09")
            self.assertAlmostEqual(result["summary"]["importKWh"], 11.72)
            self.assertAlmostEqual(result["summary"]["pvKWh"], .3)
            self.assertAlmostEqual(result["summary"]["houseKWh"], 12.02)
            self.assertEqual(len(result["series"]), 24)
            self.assertNotIn("houseMinimumKWh", result["summary"])
            self.assertNotIn("metricQuality", result["quality"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
