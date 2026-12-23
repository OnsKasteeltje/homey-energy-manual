import importlib.util
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "services/pi/api/web-data/server.py"
SPEC = importlib.util.spec_from_file_location("ems_web_data_server", SOURCE)
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)


class SeasonalAdviceResourceTest(unittest.TestCase):
    def write_source(self, payload):
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False)
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name

    def test_allowlisted_projection(self):
        server.WW_SEASONAL_FILE = self.write_source({
            "schema": "INTERNAL_SCHEMA",
            "generatedAt": "2026-09-19T07:30:00Z",
            "status": "OK",
            "advice": "KEEP_CURRENT",
            "currentMode": "CV",
            "confirmation": {"confirmed": True, "streak": 5},
            "internalSecretLikeField": "must-not-leak",
        })
        result = server.seasonal_advice_resource()
        self.assertEqual(set(result), {
            "schema", "generatedAt", "status", "advice", "currentMode", "confirmation"
        })
        self.assertEqual(result["schema"], "EMS_WEB_WW_SEASONAL_ADVICE_V1")
        self.assertEqual(result["confirmation"], {"confirmed": True})
        self.assertNotIn("internalSecretLikeField", result)

    def test_invalid_mode_fails_closed(self):
        server.WW_SEASONAL_FILE = self.write_source({
            "generatedAt": "2026-09-19T07:30:00Z",
            "status": "OK",
            "advice": "KEEP_CURRENT",
            "currentMode": "UNKNOWN",
        })
        with self.assertRaises(ValueError):
            server.seasonal_advice_resource()


class StateCurrentResourceTest(unittest.TestCase):
    def write_source(self, payload):
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False)
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name

    def test_live_projection_is_allowlisted(self):
        server.ENERGY_STATE_FILE = self.write_source({
            "meta": {"generated_at": "2026-09-19T08:30:03Z", "state_age_sec": 1, "secret": "no"},
            "balance": {"control_gate": {"grid_measurement_valid": True}, "internal": "no"},
            "grid": {"power_w": -694, "l1_w": 57},
            "pv": {"total_w": 890, "solaredge_w": 432},
            "quatt": {"power_w": 10, "thermostat_heating_on": False, "cop_1": 0},
            "energy_budget": {"other_house_load_w": None, "discretionary_import_budget_w": 4000},
            "tesla": {"connected": False, "charging": False, "power_w": 0, "requested_a": 0,
                      "deadline_at": "2026-09-19T08:00:00Z", "deadline_active": False,
                      "need": "HOLD", "remaining_kwh": 7.15, "offered_a": 0},
            "hot_water": {"boiler_on": False, "boiler_power_w": 0, "mode": False,
                          "control": {"action": "HOLD", "reason": "internal"}},
            "manager": {"decision": "HOLD", "reason": "reason", "priority": "MAY", "constraints": ["internal"]},
            "internalSecretLikeField": "must-not-leak",
        })
        result = server.state_current_resource()
        self.assertEqual(result["schema"], "EMS_WEB_STATE_CURRENT_V1")
        self.assertEqual(result["grid"], {
            "power_w": -694, "l1_w": 57, "l2_w": None, "l3_w": None
        })
        self.assertEqual(result["balance"]["control_gate"]["grid_measurement_valid"], True)
        self.assertEqual(result["hot_water"]["control"], {"action": "HOLD"})
        self.assertNotIn("internalSecretLikeField", result)
        self.assertEqual(result["diagnostics"]["dishwasher_l1_history"], [])
        self.assertNotIn("secret", result["meta"])
        self.assertNotIn("reason", result["hot_water"]["control"])

    def test_invalid_state_timestamp_fails_closed(self):
        server.ENERGY_STATE_FILE = self.write_source({"meta": {"generated_at": "bad"}})
        with self.assertRaises(ValueError):
            server.state_current_resource()



class LiveQuookerResourceTest(unittest.TestCase):
    def setUp(self):
        original_db, original_state = server.HISTORY_DB, server.ENERGY_STATE_FILE
        self.addCleanup(setattr, server, "HISTORY_DB", original_db)
        self.addCleanup(setattr, server, "ENERGY_STATE_FILE", original_state)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        server.HISTORY_DB = str(Path(self.tmp.name) / "events.sqlite")
        server.ENERGY_STATE_FILE = str(Path(self.tmp.name) / "state.json")

    @staticmethod
    def stamp(seconds_ago):
        return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat().replace("+00:00", "Z")

    def fixture(self, event_age, core_age, event_switch, core_switch, mode="OPPORTUNITY"):
        event_at = self.stamp(event_age)
        heated_at = "2026-10-14T09:17:00Z"
        with sqlite3.connect(server.HISTORY_DB) as db:
            db.execute("""
                CREATE TABLE quooker_control_events (
                    id INTEGER PRIMARY KEY, ts_utc TEXT, control_mode TEXT,
                    detector_switch_on INTEGER, actuator_actual_on_after INTEGER,
                    detector_last_heating_at TEXT
                )
            """)
            db.execute("""
                INSERT INTO quooker_control_events
                    (ts_utc,control_mode,detector_switch_on,actuator_actual_on_after,detector_last_heating_at)
                VALUES (?,?,?,?,?)
            """, (event_at, mode, event_switch, None, heated_at))
        with open(server.ENERGY_STATE_FILE, "w", encoding="utf-8") as handle:
            json.dump({
                "meta": {"source_sample_at": self.stamp(core_age)},
                "loads": {"quooker": {"fresh": True, "switch_on": core_switch}},
                "secret": "must-not-leak",
            }, handle)
        return heated_at

    def test_fresher_core_switch_and_event_last_heated(self):
        heated_at = self.fixture(event_age=90, core_age=30, event_switch=0, core_switch=True)
        result = server.live_quooker_resource()
        self.assertEqual(result["schema"], "EMS_WEB_LIVE_QUOOKER_V1")
        self.assertTrue(result["switch_on"])
        self.assertEqual(result["mode"], "OPPORTUNITY")
        self.assertEqual(result["last_heated_at"], heated_at)
        self.assertNotIn("secret", result)
        self.assertNotIn("detector_active", result)

    def test_newer_detector_event_overrides_core_switch(self):
        self.fixture(event_age=10, core_age=90, event_switch=0, core_switch=True)
        result = server.live_quooker_resource()
        self.assertFalse(result["switch_on"])
        self.assertEqual(result["mode"], "OPPORTUNITY")

    def test_stale_evidence_does_not_claim_live_switch(self):
        self.fixture(event_age=500, core_age=500, event_switch=1, core_switch=True)
        result = server.live_quooker_resource()
        self.assertIsNone(result["switch_on"])
        self.assertEqual(result["mode"], "OPPORTUNITY")
        self.assertEqual(result["last_heated_at"], "2026-10-14T09:17:00Z")



class CommandsCurrentResourceTest(unittest.TestCase):
    def write_source(self, payload):
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False)
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name

    def test_command_projection_is_allowlisted(self):
        server.TESLA_COMMAND_FILE = self.write_source({
            "requestId": "tesla-1", "active": True, "currentSoc": 38, "targetSoc": 51,
            "deadline": "2026-09-19T10:00", "maxA": 7, "goalKWh": 7.15, "secret": "no",
        })
        server.EMS_SETTINGS_COMMAND_FILE = self.write_source({
            "requestId": "settings-1", "contractType": "FIXED", "hotWaterSource": "CV",
            "secret": "no",
        })
        result = server.commands_current_resource()
        self.assertEqual(result["schema"], "EMS_WEB_COMMANDS_CURRENT_V1")
        self.assertEqual(result["tesla"], {
            "active": True, "currentSoc": 38, "targetSoc": 51,
            "deadline": "2026-09-19T10:00", "maxA": 7, "requestId": "tesla-1",
        })
        self.assertEqual(result["settings"], {
            "contractType": "FIXED", "hotWaterSource": "CV", "requestId": "settings-1",
        })
        self.assertNotIn("goalKWh", result["tesla"])
        self.assertNotIn("secret", result["settings"])

    def test_manual_lifecycle_projection_matches_request_without_claiming_physical_charge(self):
        server.TESLA_COMMAND_FILE = self.write_source({
            "requestId":"manual-1","active":False,"chargeNow":True,"maxA":14})
        server.EMS_SETTINGS_COMMAND_FILE = self.write_source({
            "requestId":"settings","contractType":"FIXED","hotWaterSource":"CV"})
        now=datetime.now(timezone.utc).isoformat()
        state={"requestId":"manual-1","generatedAt":now,
               "chargeNow":{"requestId":"manual-1","maxA":14,"active":True,"status":"ACTIVE",
                            "connectionSampleAt":now,"secret":"no"}}
        server.EV_DEADLINE_FILE=self.write_source(state)
        result=server.commands_current_resource()["tesla"]
        self.assertFalse(result["active"])
        self.assertEqual(result["chargeNow"],{"requestId":"manual-1","maxA":14,"active":True,"status":"ACTIVE"})
        state["chargeNow"].update(active=False,status="DISCONNECTED")
        server.EV_DEADLINE_FILE=self.write_source(state)
        self.assertEqual(server.commands_current_resource()["tesla"]["chargeNow"]["status"],"DISCONNECTED")
        state["requestId"]="previous"
        server.EV_DEADLINE_FILE=self.write_source(state)
        self.assertEqual(server.commands_current_resource()["tesla"]["chargeNow"]["status"],"UNVERIFIED")

    def test_invalid_command_state_fails_closed(self):
        server.TESLA_COMMAND_FILE = self.write_source({
            "requestId": "tesla-1", "active": True, "currentSoc": 51, "targetSoc": 38,
            "deadline": "2026-09-19T10:00", "maxA": 7,
        })
        server.EMS_SETTINGS_COMMAND_FILE = self.write_source({
            "requestId": "settings-1", "contractType": "FIXED", "hotWaterSource": "CV",
        })
        with self.assertRaises(ValueError):
            server.commands_current_resource()


class HistoryResourceTest(unittest.TestCase):
    def make_db(self, rows):
        handle = tempfile.NamedTemporaryFile(delete=False)
        handle.close()
        path = handle.name
        self.addCleanup(lambda: Path(path).unlink(missing_ok=True))
        with sqlite3.connect(path) as db:
            db.execute("""
                CREATE TABLE house_energy_intervals (
                    start_ts_utc TEXT NOT NULL,
                    end_ts_utc TEXT NOT NULL PRIMARY KEY,
                    duration_seconds INTEGER NOT NULL,
                    import_kwh REAL, export_kwh REAL,
                    pv_solaredge_kwh REAL, pv_goodwe4200_kwh REAL, pv_goodwe2000_kwh REAL,
                    pv_total_kwh REAL, house_kwh REAL,
                    quality TEXT NOT NULL,
                    p1_quality TEXT NOT NULL DEFAULT 'unknown',
                    pv_quality TEXT NOT NULL DEFAULT 'unknown',
                    discontinuity_reason TEXT,
                    updated_at_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.executemany("""
                INSERT INTO house_energy_intervals
                (start_ts_utc,end_ts_utc,duration_seconds,import_kwh,export_kwh,
                 pv_solaredge_kwh,pv_goodwe4200_kwh,pv_goodwe2000_kwh,
                 pv_total_kwh,house_kwh,quality,discontinuity_reason)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """, rows)
        return path

    def test_day_splits_coarse_interval_and_preserves_formula_components(self):
        server.HISTORY_DB = self.make_db([
            ("2026-01-01T00:00:00.000Z", "2026-01-01T06:00:00.000Z", 21600,
             6.0, 1.0, 3.0, 1.2, 1.8, 6.0, 11.0, "observed", None),
        ])
        result = server.history_resource("day", "2026-01-01")
        self.assertEqual(result["schema"], "EMS_WEB_HISTORY_V1")
        self.assertEqual(result["period"]["timezone"], "Europe/Amsterdam")
        self.assertEqual(result["period"]["bucket"], "hour")
        self.assertEqual(len(result["series"]), 24)
        self.assertAlmostEqual(result["summary"]["houseKWh"], 11.0)
        self.assertAlmostEqual(result["summary"]["pvKWh"], 6.0)
        self.assertAlmostEqual(result["summary"]["pvSolarEdgeKWh"], 3.0)
        self.assertAlmostEqual(result["summary"]["pvGoodWe4200KWh"], 1.2)
        self.assertAlmostEqual(result["summary"]["pvGoodWe2000KWh"], 1.8)
        populated = [x for x in result["series"] if x["houseKWh"] > 0]
        self.assertEqual(len(populated), 6)

    def test_held_counter_interval_is_served_as_covered_energy(self):
        server.HISTORY_DB = self.make_db([
            ("2026-01-01T20:00:00.000Z", "2026-01-01T21:00:00.000Z", 3600,
             0.4, 0.0, 0.0, 0.0, 0.0, 0.0, 0.4, "held", None),
        ])
        result = server.history_resource("day", "2026-01-01")
        self.assertAlmostEqual(result["summary"]["houseKWh"], 0.4)
        self.assertAlmostEqual(result["summary"]["importKWh"], 0.4)
        self.assertEqual(result["quality"]["gapCount"], 0)
        self.assertEqual(result["quality"]["discontinuityCount"], 0)
        populated = [x for x in result["series"] if x["houseKWh"] > 0]
        self.assertEqual(len(populated), 1)
        self.assertAlmostEqual(populated[0]["houseKWh"], 0.4)
        self.assertGreater(populated[0]["coverage"], 0.99)

    def test_discontinuity_is_not_counted_as_energy(self):
        server.HISTORY_DB = self.make_db([
            ("2026-01-01T10:00:00.000Z", "2026-01-01T11:00:00.000Z", 3600,
             None, None, None, None, None, None, None, "discontinuity", "counter_decrease"),
        ])
        result = server.history_resource("day", "2026-01-01")
        self.assertEqual(result["summary"]["houseKWh"], 0.0)
        self.assertEqual(result["quality"]["discontinuityCount"], 1)
        self.assertLess(result["quality"]["coverage"], 1.0)

    def test_sems_source_is_combined_and_missing_pv_is_not_zero(self):
        path = self.make_db([
            ("2026-10-25T08:00:00Z", "2026-10-25T08:05:00Z", 300,
             .1, 0, .01, None, None, .16, .26, "estimated", None),
            ("2026-10-25T08:05:00Z", "2026-10-25T08:10:00Z", 300,
             .1, 0, .01, None, None, None, None, "observed", None),
        ])
        with sqlite3.connect(path) as db:
            db.execute("ALTER TABLE house_energy_intervals ADD COLUMN pv_goodwe_sems_kwh REAL")
            db.execute("""
                UPDATE house_energy_intervals SET pv_goodwe_sems_kwh=.15
                WHERE end_ts_utc='2026-10-25T08:05:00Z'
            """)
        server.HISTORY_DB = path
        result = server.history_resource("day", "2026-10-25")
        matching = [x for x in result["series"]
                    if x["start"].startswith("2026-10-25T09:00")]
        assert len(matching) == 1
        hour = matching[0]
        self.assertAlmostEqual(hour["pvGoodWeSemsKWh"], .15)
        self.assertIsNone(hour["pvGoodWe4200KWh"])
        self.assertIsNone(hour["pvGoodWe2000KWh"])
        self.assertIsNone(hour["pvKWh"])
        self.assertIsNone(hour["houseKWh"])
        self.assertAlmostEqual(hour["importKWh"], .2)
        self.assertIsNone(result["summary"]["pvKWh"])

    def test_week_uses_monday_as_local_calendar_start(self):
        server.HISTORY_DB = self.make_db([])
        result = server.history_resource("week", "2026-09-19")
        self.assertTrue(result["period"]["start"].startswith("2026-09-14T00:00:00"))
        self.assertEqual(len(result["series"]), 7)

    def test_day_bucket_count_follows_amsterdam_dst(self):
        server.HISTORY_DB = self.make_db([])
        self.assertEqual(len(server.history_resource("day", "2026-03-29")["series"]), 23)
        self.assertEqual(len(server.history_resource("day", "2026-10-25")["series"]), 25)

    def test_invalid_period_fails_closed(self):
        server.HISTORY_DB = self.make_db([])
        with self.assertRaises(ValueError):
            server.history_resource("day", "2026-02-30")
        with self.assertRaises(ValueError):
            server.history_resource("month", "2026-13")


class PvFlexDeviceActualsTest(unittest.TestCase):
    def make_db(self):
        handle = tempfile.NamedTemporaryFile(delete=False)
        handle.close()
        path = handle.name
        self.addCleanup(lambda: Path(path).unlink(missing_ok=True))
        with sqlite3.connect(path) as db:
            db.executescript("""
                CREATE TABLE house_energy_intervals (
                    start_ts_utc TEXT NOT NULL,
                    end_ts_utc TEXT NOT NULL PRIMARY KEY,
                    duration_seconds INTEGER NOT NULL,
                    import_kwh REAL, export_kwh REAL,
                    pv_total_kwh REAL, house_kwh REAL,
                    quality TEXT NOT NULL,
                    p1_quality TEXT NOT NULL DEFAULT 'unknown',
                    pv_quality TEXT NOT NULL DEFAULT 'unknown',
                    discontinuity_reason TEXT
                );
                CREATE TABLE devices (
                    id INTEGER PRIMARY KEY,
                    device_key TEXT NOT NULL
                );
                CREATE TABLE metrics (
                    id INTEGER PRIMARY KEY,
                    metric_key TEXT NOT NULL
                );
                CREATE TABLE measurements_15m (
                    slot_start_utc TEXT NOT NULL,
                    device_id INTEGER NOT NULL,
                    metric_id INTEGER NOT NULL,
                    value_avg REAL,
                    energy_wh REAL,
                    quality TEXT NOT NULL
                );
                CREATE TABLE pv_forecast_v2_archive (
                    slot_start_utc TEXT NOT NULL,
                    forecast_w REAL NOT NULL,
                    confidence REAL,
                    model_basis TEXT,
                    generated_at TEXT NOT NULL
                );
            """)
            db.execute("INSERT INTO devices(id,device_key) VALUES (1,'tesla')")
            db.execute("INSERT INTO metrics(id,metric_key) VALUES (1,'electrical_power_w')")
            db.executemany(
                """
                INSERT INTO measurements_15m
                (slot_start_utc,device_id,metric_id,value_avg,energy_wh,quality)
                VALUES (?,?,?,?,?,?)
                """,
                [
                    ("2026-09-26T08:00:00Z", 1, 1, 3450.0, 862.5, "complete"),
                    ("2026-09-26T08:15:00Z", 1, 1, 1380.0, 345.0, "partial"),
                    ("2026-09-26T08:30:00Z", 1, 1, 9999.0, 2499.75, "held"),
                ],
            )
        return path

    def test_pv_flex_accepts_canonical_15m_device_quality(self):
        server.HISTORY_DB = self.make_db()
        result = server.pv_flex_analysis_resource("2026-09-26")
        by_start = {item["start"]: item for item in result["series"]}
        self.assertEqual(
            by_start["2026-09-26T10:00:00+02:00"]["devices"]["evPowerW"],
            3450.0,
        )
        self.assertEqual(
            by_start["2026-09-26T10:15:00+02:00"]["devices"]["evPowerW"],
            1380.0,
        )
        self.assertIsNone(
            by_start["2026-09-26T10:30:00+02:00"]["devices"]["evPowerW"]
        )



class HeatingTemperatureHistoryResourceTest(unittest.TestCase):
    def make_db(self):
        handle = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        handle.close()
        path = handle.name
        self.addCleanup(lambda: Path(path).unlink(missing_ok=True))
        with sqlite3.connect(path) as db:
            db.executescript("""
                CREATE TABLE devices (
                    id INTEGER PRIMARY KEY,
                    device_key TEXT NOT NULL
                );
                CREATE TABLE metrics (
                    id INTEGER PRIMARY KEY,
                    metric_key TEXT NOT NULL
                );
                CREATE TABLE measurements_15m (
                    slot_start_utc TEXT NOT NULL,
                    device_id INTEGER NOT NULL,
                    metric_id INTEGER NOT NULL,
                    value_avg REAL,
                    value_min REAL,
                    value_max REAL,
                    sample_count INTEGER,
                    energy_wh REAL,
                    quality TEXT
                );
                CREATE TABLE semantic_event_state (
                    state_key TEXT PRIMARY KEY,
                    domain TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    provenance_class TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    source_at_utc TEXT,
                    first_observed_at_utc TEXT NOT NULL,
                    last_observed_at_utc TEXT NOT NULL
                );
                CREATE TABLE semantic_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_hash TEXT NOT NULL UNIQUE,
                    ts_utc TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    state_key TEXT NOT NULL,
                    provenance_class TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    source_at_utc TEXT,
                    observed_at_utc TEXT NOT NULL,
                    before_json TEXT,
                    after_json TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)
            db.executemany(
                "INSERT INTO devices(id,device_key) VALUES (?,?)",
                [
                    (1, "honeywell_woonkamer"),
                    (2, "honeywell_eetkamer"),
                    (3, "honeywell_keuken"),
                    (4, "honeywell_serre"),
                    (5, "honeywell_douwe_slaapkamer"),
                    (6, "honeywell_erker_douwe"),
                ],
            )
            db.execute(
                "INSERT INTO metrics(id,metric_key) VALUES (1,'room_temperature_c')"
            )
            db.executemany(
                """
                INSERT INTO measurements_15m
                (slot_start_utc,device_id,metric_id,value_avg,value_min,value_max,
                 sample_count,energy_wh,quality)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                [
                    ("2026-09-27T06:00:00Z", 2, 1, 17.8, 17.7, 17.9, 12, None, "complete"),
                    ("2026-09-27T06:15:00Z", 2, 1, 18.0, 17.9, 18.0, 8, None, "partial"),
                    ("2026-09-27T06:30:00Z", 2, 1, 99.0, 99.0, 99.0, 1, None, "held"),
                    ("2026-09-27T00:00:00Z", 1, 1, 16.0, 16.0, 16.0, 4, None, "complete"),
                    ("2026-09-27T06:15:00Z", 5, 1, 17.2, 17.1, 17.3, 12, None, "complete"),
                    ("2026-09-27T06:30:00Z", 6, 1, 18.1, 18.0, 18.2, 8, None, "partial"),
                ],
            )
            kitchen_before = json.dumps({
                "targetTemperature_C": 18.0,
                "setpointMode": "follow_schedule",
                "overrideUntil": None,
                "systemMode": "auto",
            }, sort_keys=True, separators=(",", ":"))
            kitchen_after = json.dumps({
                "targetTemperature_C": 19.0,
                "setpointMode": "temporary_override",
                "overrideUntil": "2026-09-27T10:00:00+02:00",
                "systemMode": "auto",
            }, sort_keys=True, separators=(",", ":"))
            db.execute(
                """
                INSERT INTO semantic_event_state(
                    state_key,domain,subject,source_name,provenance_class,
                    value_json,source_at_utc,first_observed_at_utc,last_observed_at_utc
                )
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    "heating.honeywell_target.keuken", "HEATING", "keuken",
                    "honeywell-state.json", "OBSERVED_STATE", kitchen_after,
                    "2026-09-27T06:30:00Z", "2026-09-27T00:00:00Z",
                    "2026-09-27T06:31:00Z",
                ),
            )
            db.execute(
                """
                INSERT INTO semantic_events(
                    event_hash,ts_utc,event_type,domain,subject,state_key,
                    provenance_class,source_name,source_at_utc,observed_at_utc,
                    before_json,after_json,details_json
                )
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    "kitchen-change", "2026-09-27T06:30:00Z",
                    "HEATING_HONEYWELL_TARGET_CHANGED", "HEATING", "keuken",
                    "heating.honeywell_target.keuken", "OBSERVED_STATE",
                    "honeywell-state.json", "2026-09-27T06:30:00Z",
                    "2026-09-27T06:31:00Z", kitchen_before, kitchen_after,
                    json.dumps({
                        "schema": "EMS_PI_SEMANTIC_EVENT_ARCHIVE_V0.1",
                        "historicalBackfill": False,
                        "firstObservedAt": "2026-09-27T00:00:00Z",
                        "baselineWasObserved": True,
                    }),
                ),
            )

            douwe_value = json.dumps({
                "targetTemperature_C": 16.0,
                "setpointMode": "permanent_override",
                "overrideUntil": None,
                "systemMode": "auto",
            }, sort_keys=True, separators=(",", ":"))
            db.execute(
                """
                INSERT INTO semantic_event_state(
                    state_key,domain,subject,source_name,provenance_class,
                    value_json,source_at_utc,first_observed_at_utc,last_observed_at_utc
                )
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    "heating.honeywell_target.douwe_slaapkamer", "HEATING",
                    "douwe_slaapkamer", "honeywell-state.json", "OBSERVED_STATE",
                    douwe_value, "2026-09-27T06:10:00Z",
                    "2026-09-27T06:10:00Z", "2026-09-27T06:55:00Z",
                ),
            )
        return path

    def test_temperature_history_projects_only_recent_measured_slots(self):
        server.HISTORY_DB = self.make_db()
        now = server.datetime.fromisoformat("2026-09-27T07:00:00+00:00")
        result = server.heating_temperature_history_resource(generated_at=now)

        self.assertEqual(result["schema"], "EMS_WEB_HEATING_TEMPERATURE_HISTORY_V1")
        self.assertTrue(result["presentationOnly"])
        self.assertEqual(result["period"]["historyMinutes"], 360)
        self.assertEqual(result["period"]["targetHistoryDays"], 7)
        self.assertEqual(result["targetMetric"], "observed_honeywell_target_c")
        self.assertEqual(
            [room["key"] for room in result["rooms"]],
            ["woonkamer", "eetkamer", "keuken", "serre", "douwe_slaapkamer", "erker_douwe"],
        )

        eetkamer = next(room for room in result["rooms"] if room["key"] == "eetkamer")
        self.assertEqual([item["avg_C"] for item in eetkamer["series"]], [17.8, 18.0])
        self.assertEqual([item["quality"] for item in eetkamer["series"]], ["complete", "partial"])
        self.assertNotIn(99.0, [item["avg_C"] for item in eetkamer["series"]])

        woonkamer = next(room for room in result["rooms"] if room["key"] == "woonkamer")
        self.assertEqual(woonkamer["series"], [])
        douwe = next(room for room in result["rooms"] if room["key"] == "douwe_slaapkamer")
        erker = next(room for room in result["rooms"] if room["key"] == "erker_douwe")
        self.assertEqual([item["avg_C"] for item in douwe["series"]], [17.2])
        self.assertEqual([item["avg_C"] for item in erker["series"]], [18.1])

        keuken = next(room for room in result["rooms"] if room["key"] == "keuken")
        self.assertEqual(
            [(item["at"], item["target_C"], item["setpointMode"]) for item in keuken["targetSeries"]],
            [
                ("2026-09-27T00:00:00.000Z", 18.0, "follow_schedule"),
                ("2026-09-27T06:30:00.000Z", 19.0, "temporary_override"),
            ],
        )
        self.assertEqual(
            keuken["targetSeries"][1]["overrideUntil"],
            "2026-09-27T10:00:00+02:00",
        )
        self.assertEqual(
            [(item["at"], item["target_C"], item["setpointMode"]) for item in douwe["targetSeries"]],
            [("2026-09-27T06:10:00.000Z", 16.0, "permanent_override")],
        )
        self.assertEqual(erker["targetSeries"], [])



class HeatingPreheatShadowResourceTest(unittest.TestCase):
    def write_source(self, payload):
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False)
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name

    def source(self):
        rooms = []
        for key in ("woonkamer", "eetkamer", "keuken", "serre", "douwe_slaapkamer", "erker_douwe"):
            rooms.append({
                "key": key,
                "displayName": key.title(),
                "preheatScope": True,
                "group": "living_area" if key in {"woonkamer", "eetkamer"} else None,
                "current": {"temperature_C": 18.0, "baselineDemand": False},
                "baseline": {
                    "currentTargetTemperature_C": 15.5,
                    "changeAt": "2026-09-26T16:00:00+02:00",
                    "targetTemperature_C": 19.0,
                    "direction": "UP",
                },
                "candidate": {
                    "status": "ELIGIBLE_UP_TRANSITION",
                    "reason": "AWAITING_PV_OPPORTUNITY_EVALUATION",
                    "opportunityOpensAt": "2026-09-26T13:00:00+02:00",
                    "opportunityClosesAt": "2026-09-26T16:00:00+02:00",
                    "steps_C": [18.5, 19.0],
                },
                "shadow": {
                    "state": "PREHEAT_READY_FOR_GRANT",
                    "reason": "AWAITING_CENTRAL_PV_PRIORITY",
                    "plannerGrant": "NOT_EVALUATED",
                    "activeStepTarget_C": None,
                    "activeStepReached": None,
                    "nextStepTarget_C": 18.5,
                },
                "secret": "must-not-leak",
            })
        return {
            "schema": "EMS_HEATING_PREHEAT_SHADOW_V0.3",
            "mode": "READ_ONLY",
            "controlMode": "SHADOW",
            "controlWrites": False,
            "generatedAt": "2026-09-26T12:00:00Z",
            "baselineAuthority": "HONEYWELL",
            "allocationAuthority": "DYNAMIC_PI_PLANNER",
            "house": {
                "baselineHeatingDemandPresent": False,
                "baselineDemandRooms": [],
            },
            "cvGuard": {
                "status": "OK",
                "reason": "CURRENT_QUATT_OBSERVER",
                "cvActive": False,
                "ageSeconds": 30,
                "observedAt": "2026-09-26T11:59:30Z",
                "sourceLastUpdated": "2026-09-24T07:15:32Z",
            },
            "policy": {
                "maxAdvanceMinutes": 180.0,
                "maxStep_C": 0.5,
                "cvCheckedEveryIteration": True,
                "advanceOnlyAfterCurrentStepReached": True,
                "normalBaselineCvIsNotPreheatFault": True,
                "purePreheatCvAssistBlocksFurtherSteps": True,
            },
            "rooms": rooms,
            "internalSecretLikeField": "no",
        }

    def test_allowlisted_preheat_projection(self):
        server.HEATING_PREHEAT_SHADOW_FILE = self.write_source(self.source())
        result = server.heating_preheat_shadow_resource()
        self.assertEqual(result["schema"], "EMS_WEB_HEATING_PREHEAT_SHADOW_V1")
        self.assertIn("cvActive", result["cvGuard"])
        self.assertNotIn("boilerAssistOn", result["cvGuard"])
        self.assertEqual(result["cvGuard"]["observedAt"], "2026-09-26T11:59:30Z")
        self.assertEqual(result["cvGuard"]["sourceLastUpdated"], "2026-09-24T07:15:32Z")
        self.assertEqual(len(result["rooms"]), 6)
        self.assertEqual({room["key"] for room in result["rooms"]}, {
            "woonkamer", "eetkamer", "keuken", "serre", "douwe_slaapkamer", "erker_douwe",
        })
        self.assertFalse(result["controlWrites"])
        self.assertEqual(result["baselineAuthority"], "HONEYWELL")
        self.assertEqual(result["policy"]["maxAdvanceMinutes"], 180.0)
        self.assertEqual(result["rooms"][0]["shadow"]["state"], "PREHEAT_READY_FOR_GRANT")
        self.assertNotIn("secret", result["rooms"][0])
        self.assertNotIn("internalSecretLikeField", result)

    def test_missing_douwe_room_fails_closed(self):
        payload = self.source()
        payload["rooms"] = [r for r in payload["rooms"] if r["key"] != "erker_douwe"]
        server.HEATING_PREHEAT_SHADOW_FILE = self.write_source(payload)
        with self.assertRaisesRegex(ValueError, "HEATING_PREHEAT_SHADOW_ROOMS_INCOMPLETE"):
            server.heating_preheat_shadow_resource()

    def test_invalid_max_advance_fails_closed(self):
        payload = self.source()
        payload["policy"]["maxAdvanceMinutes"] = 0
        server.HEATING_PREHEAT_SHADOW_FILE = self.write_source(payload)
        with self.assertRaises(ValueError):
            server.heating_preheat_shadow_resource()

    def test_write_capable_source_fails_closed(self):
        payload = self.source()
        payload["controlWrites"] = True
        server.HEATING_PREHEAT_SHADOW_FILE = self.write_source(payload)
        with self.assertRaises(ValueError):
            server.heating_preheat_shadow_resource()


class HeatingPreheatProgressionResourceTest(unittest.TestCase):
    def write_source(self, payload):
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False)
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name

    def source(self):
        rooms = []
        for key in ("woonkamer", "eetkamer", "keuken", "serre", "douwe_slaapkamer", "erker_douwe"):
            rooms.append({
                "key": key,
                "displayName": key.title(),
                "preheatScope": True,
                "group": "living_area" if key in {"woonkamer", "eetkamer"} else None,
                "opportunityId": f"{key}|2026-09-26T16:00:00+02:00|19.000",
                "currentTemperature_C": 18.0,
                "futureHoneywellTarget_C": 19.0,
                "opportunityClosesAt": "2026-09-26T16:00:00+02:00",
                "heatingEligibility": {
                    "state": "PREHEAT_READY_FOR_GRANT",
                    "reason": "AWAITING_CENTRAL_PV_PRIORITY",
                },
                "planner": {
                    "domainGrant": "SHADOW_GRANT",
                    "priorityReason": "HEATING_WINDOW_CLOSES_FIRST",
                },
                "opportunityHistory": [{
                    "opportunityId": f"{key}|2026-09-26T16:00:00+02:00|19.000",
                    "opensAt": "2026-09-26T11:00:00Z",
                    "closesAt": "2026-09-26T14:00:00Z",
                    "target_C": 19.0,
                }],
                "stepHistory": [{
                    "opportunityId": f"{key}|2026-09-26T16:00:00+02:00|19.000",
                    "target_C": 18.0,
                    "startedAt": "2026-09-26T11:00:00Z",
                    "endedAt": "2026-09-26T11:30:00Z",
                    "outcome": "ADVANCED_STEP",
                    "reason": "ADVANCED_AFTER_MEASURED_STEP_COMPLETION",
                }],
                "progression": {
                    "state": "STEP_WAIT",
                    "reason": "WAITING_FOR_MEASURED_TEMPERATURE",
                    "activeStepTarget_C": 18.5,
                    "activeStepReached": False,
                    "activeStepStartedAt": "2026-09-26T12:00:00Z",
                    "nextStepTarget_C": 19.0,
                    "completedSteps_C": [],
                    "lastTransition": "STARTED_STEP",
                    "lastTransitionAt": "2026-09-26T12:00:00Z",
                    "physicalWritePerformed": False,
                },
                "secret": "must-not-leak",
            })
        return {
            "schema": "EMS_HEATING_PREHEAT_PROGRESSION_SHADOW_V0.4",
            "mode": "READ_ONLY",
            "controlMode": "SHADOW",
            "controlWrites": False,
            "physicalWriteAllowed": False,
            "generatedAt": "2026-09-26T12:00:30Z",
            "baselineAuthority": "HONEYWELL",
            "eligibilityAuthority": "EMS_HEATING_PREHEAT_SHADOW_V0.3",
            "allocationAuthority": "EMS_PI_DYNAMIC_HEATING_GRANT_V0.1",
            "sourceFreshness": {
                "heating": {"status": "OK", "reason": "HEATING_SHADOW_CURRENT", "ageSeconds": 30},
                "priority": {"status": "OK", "reason": "FLEX_PRIORITY_CURRENT", "ageSeconds": 29},
                "priorityConsistentWithHeating": True,
            },
            "policy": {
                "maxStep_C": 0.5,
                "stepReachedTolerance_C": 0.0,
                "advanceOnlyAfterMeasuredStepReached": True,
                "groupAdvanceRequiresAllSelectedRoomsReached": True,
                "plannerGrantRequiredForStartAndAdvance": True,
                "cvGuardInheritedEveryIterationFromV03": True,
                "baselineDemandGuardInheritedFromV03": True,
                "intentionalGridImportAllowed": False,
                "rollbackBehavior": "NOT_DEFINED_SHADOW_ONLY",
                "statePersistence": "LOCAL_SHADOW_ARTIFACT",
                "stepHistoryRetentionHours": 48,
                "opportunityHistoryRetentionHours": 48,
            },
            "rooms": rooms,
            "internalSecretLikeField": "no",
        }

    def test_allowlisted_progression_projection(self):
        server.HEATING_PREHEAT_PROGRESSION_FILE = self.write_source(self.source())
        result = server.heating_preheat_progression_resource()
        self.assertEqual(result["schema"], "EMS_WEB_HEATING_PREHEAT_PROGRESSION_V1")
        self.assertEqual({room["key"] for room in result["rooms"]}, {
            "woonkamer", "eetkamer", "keuken", "serre", "douwe_slaapkamer", "erker_douwe",
        })
        self.assertFalse(result["controlWrites"])
        self.assertFalse(result["physicalWriteAllowed"])
        self.assertEqual(result["policy"]["maxStep_C"], 0.5)
        self.assertEqual(result["rooms"][0]["progression"]["state"], "STEP_WAIT")
        self.assertEqual(result["rooms"][0]["progression"]["activeStepTarget_C"], 18.5)
        self.assertEqual(result["policy"]["stepHistoryRetentionHours"], 48)
        self.assertEqual(result["policy"]["opportunityHistoryRetentionHours"], 48)
        self.assertEqual(result["rooms"][0]["opportunityHistory"][0]["target_C"], 19.0)
        self.assertEqual(result["rooms"][0]["opportunityHistory"][0]["opensAt"], "2026-09-26T11:00:00Z")
        self.assertEqual(result["rooms"][0]["stepHistory"][0]["target_C"], 18.0)
        self.assertEqual(result["rooms"][0]["stepHistory"][0]["outcome"], "ADVANCED_STEP")
        self.assertNotIn("secret", result["rooms"][0])
        self.assertNotIn("internalSecretLikeField", result)

    def test_obsolete_flex_priority_allocation_authority_fails_closed(self):
        payload = self.source()
        payload["allocationAuthority"] = "EMS_PI_FLEX_PRIORITY_SHADOW_V0.1"
        server.HEATING_PREHEAT_PROGRESSION_FILE = self.write_source(payload)
        with self.assertRaisesRegex(ValueError, "HEATING_PREHEAT_PROGRESSION_ALLOCATION_INVALID"):
            server.heating_preheat_progression_resource()

    def test_missing_douwe_room_fails_closed(self):
        payload = self.source()
        payload["rooms"] = [r for r in payload["rooms"] if r["key"] != "douwe_slaapkamer"]
        server.HEATING_PREHEAT_PROGRESSION_FILE = self.write_source(payload)
        with self.assertRaisesRegex(ValueError, "HEATING_PREHEAT_PROGRESSION_ROOMS_INCOMPLETE"):
            server.heating_preheat_progression_resource()

    def test_invalid_opportunity_history_fails_closed(self):
        payload = self.source()
        payload["rooms"][0]["opportunityHistory"][0]["closesAt"] = "not-a-time"
        server.HEATING_PREHEAT_PROGRESSION_FILE = self.write_source(payload)
        with self.assertRaises(ValueError):
            server.heating_preheat_progression_resource()

    def test_invalid_step_history_fails_closed(self):
        payload = self.source()
        payload["rooms"][0]["stepHistory"][0]["endedAt"] = "not-a-time"
        server.HEATING_PREHEAT_PROGRESSION_FILE = self.write_source(payload)
        with self.assertRaises(ValueError):
            server.heating_preheat_progression_resource()

    def test_write_capable_progression_fails_closed(self):
        payload = self.source()
        payload["rooms"][0]["progression"]["physicalWritePerformed"] = True
        server.HEATING_PREHEAT_PROGRESSION_FILE = self.write_source(payload)
        with self.assertRaises(ValueError):
            server.heating_preheat_progression_resource()

    def test_step_bound_change_fails_closed(self):
        payload = self.source()
        payload["policy"]["maxStep_C"] = 1.0
        server.HEATING_PREHEAT_PROGRESSION_FILE = self.write_source(payload)
        with self.assertRaises(ValueError):
            server.heating_preheat_progression_resource()


class FlexPriorityShadowResourceTest(unittest.TestCase):
    def write_source(self, payload):
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False)
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name

    def source(self):
        return {
            "schema": "EMS_PI_FLEX_PRIORITY_SHADOW_V0.1",
            "mode": "READ_ONLY",
            "controlMode": "SHADOW",
            "controlWrites": False,
            "generatedAt": "2026-09-26T12:00:00Z",
            "policy": {
                "strategy": "CONSTRAINT_FIRST_THEN_EARLIEST_CLOSING_FLEX",
                "powerReservationW": 0,
                "realtimeOpportunityAuthority": "P1",
                "evMayUseResidualWhenHeatingFirst": True,
            },
            "heating": {
                "readyRooms": ["woonkamer"],
                "earliestOpportunityClosesAt": "2026-09-26T15:00:00Z",
            },
            "ev": {
                "deadlineActive": True,
                "remainingKWh": 4.0,
                "urgency": "AVAILABLE_LATER",
                "latestSafeStartAt": "2026-09-26T16:00:00Z",
            },
            "decision": {
                "priorityOwner": "HEATING",
                "heatingShadowGrant": "SHADOW_GRANT",
                "evRole": "RESIDUAL_OPPORTUNITY",
                "reason": "HEATING_WINDOW_CLOSES_FIRST",
                "appliesOnlyWhenPvOpportunityExists": True,
                "physicalWriteAllowed": False,
            },
            "internalSecretLikeField": "no",
        }

    def test_allowlisted_priority_projection(self):
        server.FLEX_PRIORITY_SHADOW_FILE = self.write_source(self.source())
        result = server.flex_priority_shadow_resource()
        self.assertEqual(result["schema"], "EMS_WEB_FLEX_PRIORITY_SHADOW_V1")
        self.assertFalse(result["controlWrites"])
        self.assertEqual(result["policy"]["powerReservationW"], 0)
        self.assertEqual(result["policy"]["realtimeOpportunityAuthority"], "P1")
        self.assertEqual(result["decision"]["priorityOwner"], "HEATING")
        self.assertEqual(result["decision"]["evRole"], "RESIDUAL_OPPORTUNITY")
        self.assertNotIn("internalSecretLikeField", result)

    def test_nonzero_power_reservation_fails_closed(self):
        payload = self.source()
        payload["policy"]["powerReservationW"] = 3000
        server.FLEX_PRIORITY_SHADOW_FILE = self.write_source(payload)
        with self.assertRaises(ValueError):
            server.flex_priority_shadow_resource()

    def test_physical_write_capability_fails_closed(self):
        payload = self.source()
        payload["decision"]["physicalWriteAllowed"] = True
        server.FLEX_PRIORITY_SHADOW_FILE = self.write_source(payload)
        with self.assertRaises(ValueError):
            server.flex_priority_shadow_resource()


if __name__ == "__main__":
    unittest.main()
