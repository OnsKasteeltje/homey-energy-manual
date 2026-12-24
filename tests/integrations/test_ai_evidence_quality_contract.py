#!/usr/bin/env python3
import importlib.util
import json
from datetime import date, timedelta
import sqlite3
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "services/pi/api/analysis/server.py"


def load_module():
    spec = importlib.util.spec_from_file_location("ems_ai_evidence_quality_contract", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The deploy gate also runs on the Pi: never read its production database.
    module.HISTORY_DB = "/nonexistent/ems-history.sqlite"
    return module


def check_dense_history():
    """Exercise real SQLite readers, not pre-truncated mocked arrays."""
    from test_ai_v0_3_context_contract import create_history
    from test_ai_semantic_event_evidence_contract import create_history as create_semantic_history

    ai = load_module()
    day = date(2026, 10, 4)
    start, end = ai._bounds(day)

    def stamp(minutes):
        return ai._iso_z(start + timedelta(minutes=minutes))

    def ingress_schema(filename, db):
        path = ROOT / "services/pi/integrations/homey/ingress" / filename
        spec = importlib.util.spec_from_file_location(filename, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module._ensure_schema(db)

    with tempfile.TemporaryDirectory() as temp:
        history = Path(temp) / "history.sqlite"
        create_history(history)
        create_semantic_history(history)
        ai.HISTORY_DB = str(history)
        ai.PLANNER_DB = str(Path(temp) / "absent-planner.sqlite")
        with sqlite3.connect(history) as db:
            ingress_schema("ev_control_ingest.py", db)
            ingress_schema("quooker_evidence_ingest.py", db)
            db.execute("DELETE FROM measurements")
            db.execute("DELETE FROM semantic_events")
            db.execute(
                "INSERT INTO metrics VALUES (3,'ev_connected',NULL,'boolean','connected')"
            )
            # 288 active five-minute slots: older points must survive the reader.
            db.executemany(
                "INSERT INTO measurements(ts_utc,device_id,metric_id,value_real) "
                "VALUES(?,?,?,?)",
                (
                    (stamp(i), device, 1, -500 if device == 1 else 500)
                    for i in range(0, 1440, 5)
                    for device in range(1, 6)
                ),
            )
            db.executemany(
                "INSERT INTO measurements(ts_utc,device_id,metric_id,value_real) "
                "VALUES(?,5,3,1)",
                ((stamp(i),) for i in range(0, 1440, 5)),
            )
            # Production-like density: one control event per minute.
            db.executemany(
                "INSERT INTO ev_control_events(event_hash,ts_utc,source_revision,"
                "gate_status,raw_json) VALUES(?,?,?,'PASS','{}')",
                ((str(i), stamp(i), i) for i in range(1440)),
            )
            db.executemany(
                "INSERT INTO quooker_control_events(event_hash,ts_utc,control_reason,"
                "raw_json) VALUES(?,?,?,'{}')",
                ((str(i), stamp(i), str(i)) for i in range(0, 1440, 5)),
            )
            # Rare EV evidence among many unrelated state transitions.
            db.executemany(
                "INSERT INTO semantic_events(event_hash,ts_utc,event_type,domain,"
                "subject,state_key,provenance_class,source_name,observed_at_utc,"
                "after_json,details_json) VALUES(?,?,?,?,?,?,'OBSERVED_STATE',"
                "'fixture',?,'true','{}')",
                (
                    (str(i), stamp(i), "EV_FIXTURE" if i == 401 else "HEATING_FIXTURE",
                     "EV" if i == 401 else "HEATING", str(i), str(i), stamp(i))
                    for i in range(600)
                ),
            )

        ai._load_performance = lambda _day: {"surplusWindowsForReplay": []}
        ai._load_health = lambda: {"status": "HEALTHY"}
        ai._load_constrained_replay = lambda _day: {"available": False}
        # Only external commands are stubbed; real readers and budget remain.
        assert len(ai._timeline(day)) == 288
        assert len(ai._ev_telemetry(day)) == 288
        assert len(ai._ev_control_events(day)) == 1440
        assert len(ai._quooker_events(day)) == 288

        for minute in (60, 480, 720, 900, 1140, 1320):
            clock = f"{minute // 60:02d}:{minute % 60:02d}"
            target = (start + timedelta(minutes=minute)).astimezone(ai.LOCAL_TZ).isoformat()
            evidence = ai.build_evidence(day, f"EV en Quooker om {clock}?")
            selection = evidence["evidenceSelection"]
            assert selection["mode"] == "EXPLICIT_TIME_WINDOW"
            for field in ("timeline5m", "evTelemetry5m", "evControlEvents", "quookerEvents"):
                assert any(p["atLocal"] == target for p in evidence[field]), (field, clock)
            assert selection["originalCounts"]["evControlEvents"] == 1440
            assert selection["inputBudget"]["estimatedTokens"] <= ai.MODEL_INPUT_HARD_LIMIT_TOKENS

        followup = ai.build_evidence(
            day, "Waarom dan?",
            [{"role": "user", "content": "EV om 08:00?"}],
        )
        assert followup["evidenceSelection"]["mode"] == "CONTEXT_TIME_WINDOW"
        assert any(p["sourceRevision"] == 480 for p in followup["evControlEvents"])
        daily = ai.build_evidence(day, "Analyseer de EV vandaag")
        selection = daily["evidenceSelection"]
        assert selection["mode"] == "TOPIC_DAY_SCOPE"
        assert len(daily["evControlEvents"]) <= ai.DAY_SCOPE_LIMITS["evControlEvents"]
        assert daily["evControlEvents"][0]["sourceRevision"] == 0
        assert daily["evControlEvents"][-1]["sourceRevision"] == 1439
        assert daily["quookerEvents"] == []
        assert "quookerEvents" in selection["omittedFields"]
        assert "quookerEvents" not in selection["compactedFields"]
        assert [p["eventType"] for p in daily["semanticEvents"]] == ["EV_FIXTURE"]
        assert "semanticEvents" in selection["omittedFields"]
        assert "semanticEvents" not in selection["compactedFields"]
        generic = ai.build_evidence(day, "Analyseer de dag")
        for field in ("timeline5m", "evTelemetry5m", "evControlEvents", "quookerEvents", "semanticEvents"):
            assert len(generic[field]) <= ai.DAY_SCOPE_LIMITS[field]
        assert generic["evidenceSelection"]["inputBudget"]["estimatedTokens"] <= ai.MODEL_INPUT_HARD_LIMIT_TOKENS


def check_deadline_execution_evidence():
    """Guard against the legacy flag hiding an executed deadline from the model."""
    ai = load_module()

    def intent(**changes):
        projection = {
            "reason": "HOMEY_EXECUTOR_DEADLINE_GUARD",
            "authoritySelector": "PI",
            "deadlineGuardApplied": True,
            "deadlineAt": "2026-10-04T17:00:00Z",
            "deadlineRemainingKWh": 2.5,
            **changes,
        }
        return ai._ev_intent_reason_context({"intent": {
            "policyProjection": projection,
            "safety": {"deadlineStateSource": "PI_CONTROL_COMMAND"},
        }})

    driven = intent()
    assert driven["deadlineExecution"] == "DEADLINE_DRIVEN"
    assert driven["deadlineRemainingKWh"] == 2.5
    released = intent(deadlineGuardApplied=False, reason="REALTIME_P1_HOLD")
    assert released["deadlineExecution"] == "GUARD_NOT_APPLIED"
    # An incomplete signature is missing evidence, not a negative.
    assert intent(authoritySelector=None)["deadlineExecution"] == "UNKNOWN"

    def at(minute):
        return f"2026-10-04T18:{minute:02d}:00+02:00"

    telemetry = [{"atLocal": at(m)} for m in (0, 5, 10, 15)]
    ai._annotate_deadline_execution(telemetry, [
        {"atLocal": at(1), **driven}, {"atLocal": at(6), **driven},
        {"atLocal": at(8), **released}, {"atLocal": at(11), **released},
    ])
    assert [p["deadlineExecution"] for p in telemetry] == [
        "DEADLINE_DRIVEN", "MIXED", "GUARD_NOT_APPLIED", "UNKNOWN",
    ]

    def command(minute, before, after):
        return {"atLocal": at(minute), "stateKey": "ev.deadline.command",
                "before": before, "after": after}

    def status(minute, request, value, remaining):
        return {"atLocal": at(minute), "stateKey": "ev.deadline.status",
                "before": None, "after": {"requestId": request, "status": value,
                                          "remainingKWh": remaining}}

    def outcome(*events):
        return [(o["requestId"], o["outcome"], o["remainingKWhAtEnd"])
                for o in ai._deadline_outcomes(events)]

    on = {"requestId": "a", "active": True, "goalKWh": 5}
    assert outcome(command(0, {}, on), status(1, "a", "TRACKING", 5)) == []
    # The last telemetry sample may complete the goal just after expiry.
    assert outcome(status(0, "a", "EXPIRED", 0.1), status(2, "a", "GOAL_COMPLETE", 0)) == [
        ("a", "GOAL_REACHED", 0)]
    assert outcome(status(0, "a", "EXPIRED", 1.5), status(2, "a", "EXPIRED", 1.4)) == [
        ("a", "EXPIRED_WITH_SHORTFALL", 1.4)]
    # Later charging does not turn a missed deadline into a success.
    late = ai._deadline_outcomes([
        status(0, "a", "EXPIRED", 1.5), status(40, "a", "GOAL_COMPLETE", 0)])
    assert late[0]["outcome"] == "EXPIRED_WITH_SHORTFALL"
    assert late[0]["remainingKWhAtEnd"] == 1.5
    assert late[0]["goalReachedLaterAtLocal"] == at(40)
    assert outcome(
        command(0, {}, on), status(1, "a", "TRACKING", 4),
        command(2, on, {"requestId": "b", "active": True}),
        command(3, {"requestId": "b", "active": True}, {"requestId": "b", "active": False}),
        status(4, "b", "INACTIVE", 0),
    ) == [("a", "REPLACED", 4), ("b", "CANCELLED", None)]
    # The controller's own reason after release must not hide the real cause.
    ended = ai._deadline_outcomes([status(10, "a", "EXPIRED", 0.5)])

    def release(*events):
        ai._annotate_deadline_release(ended, [
            {"atLocal": at(m), "deadlineExecution": state, "targetW": watts}
            for m, state, watts in events])
        return (ended[0]["release"] or {}).get("deadlineEndStoppedCharging")

    assert release((9, "DEADLINE_DRIVEN", 4140), (11, "GUARD_NOT_APPLIED", 0)) is True
    assert release((9, "DEADLINE_DRIVEN", 8280), (11, "GUARD_NOT_APPLIED", 1380)) is False
    # Charging had already stopped, or the transition is far away: no claim.
    assert release((9, "DEADLINE_DRIVEN", 0), (11, "GUARD_NOT_APPLIED", 0)) is None
    assert release((9, "DEADLINE_DRIVEN", 4140), (20, "GUARD_NOT_APPLIED", 0)) is None

    # A request that ended on an earlier day is not reported as replaced today.
    assert outcome(command(0, on, {"requestId": "b", "active": True})) == []


def check_battery_evidence():
    """Battery data must be signed correctly, stay topical and never alter house load."""
    from test_ai_v0_3_context_contract import create_history
    from test_ai_semantic_event_evidence_contract import create_history as create_semantic_history

    ai = load_module()
    path = ROOT / "services/pi/integrations/alphaess/collect_readonly.py"
    spec = importlib.util.spec_from_file_location("alphaess_collector", path)
    collector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(collector)
    day = date(2026, 10, 4)
    start, _end = ai._bounds(day)

    with tempfile.TemporaryDirectory() as temp:
        history = Path(temp) / "history.sqlite"
        create_history(history)
        create_semantic_history(history)
        ai.HISTORY_DB = str(history)
        ai.PLANNER_DB = str(Path(temp) / "absent-planner.sqlite")
        ai._load_performance = lambda _day: {"surplusWindowsForReplay": []}
        ai._load_health = lambda: {}
        ai._load_constrained_replay = lambda _day: {"available": False}

        assert ai._battery(day) == (
            [], {"available": False, "reason": "NO_BATTERY_SAMPLES_THIS_DAY"})
        house_before = [p["houseW"] for p in ai._timeline(day)]

        # Written by the real collector archive: charging, idle, discharging.
        for minute, power, soc, charged in (
            (720, -1500, 40, 50.0), (725, 10, 41, 50.1), (1200, 900, 39.5, 50.1),
        ):
            collector.archive_snapshot(history, {
                "sampledAtUtc": (start + timedelta(minutes=minute)).isoformat(),
                "quality": "OBSERVED_PI_POLL_TIME",
                "measurements": {
                    "socPct": soc, "inverterAcPowerW": power, "chargeTotalKWh": charged,
                    "dischargeTotalKWh": 40.0, "bmsWarningMask": 0, "bmsFaultMask": 0,
                },
            })

        points, summary = ai._battery(day)
        assert [p["state"] for p in points] == ["CHARGING", "IDLE", "DISCHARGING"]
        assert summary["socPct"] == {"first": 40, "last": 39.5, "min": 39.5, "max": 41}
        assert summary["latest"]["bmsFaultMask"] == 0
        assert summary["lowSocCycling"]["detected"] is False
        assert summary["latest"]["sohPct"] is None
        assert [p["houseW"] for p in ai._timeline(day)] == house_before

        # An almost empty battery that keeps switching direction.
        other = day + timedelta(days=5)
        for step in range(13):
            collector.archive_snapshot(history, {
                "sampledAtUtc": (
                    ai._bounds(other)[0] + timedelta(minutes=1 + 5 * step)).isoformat(),
                "quality": "OBSERVED_PI_POLL_TIME",
                "measurements": {
                    "socPct": 10.8, "inverterAcPowerW": -1600 if step % 2 else 800},
            })
        assert ai._battery(other)[1]["lowSocCycling"] == {
            "detected": True, "switches": 12, "maxSocPct": 15}

        status = ai.build_evidence(day, "Hoe is de status van de VitaPower?")
        assert status["evidenceSelection"]["topics"] == ["BATTERY"]
        assert len(status["batteryTelemetry5m"]) == 3 and status["evControlEvents"] == []
        # A time window limits the points, but the day summary stays complete.
        noon = ai.build_evidence(day, "Waarom laadt de Tesla niet om 12:00?")
        assert len(noon["batteryTelemetry5m"]) == 2
        assert noon["evSurplusDay"] is not None and status["evSurplusDay"] is None
        assert noon["batterySummary"]["sampleCount"] == 3
        water = ai.build_evidence(day, "Hoe warm is het warm water?")
        assert water["batteryTelemetry5m"] == [] and water["batterySummary"] is None


def check_ev_surplus_day():
    """Day-wide surplus must match the controller formula and the connection state."""
    import re
    import sqlite3
    from test_ai_v0_3_context_contract import create_history

    ai = load_module()
    status_api = (ROOT / "services/pi/api/status/server.py").read_text(encoding="utf-8")
    assert int(re.search(r'"start1p_W": (\d+)', status_api)[1]) == ai.EV_SURPLUS_START_W

    day = date(2026, 10, 25)  # 25-hour day: both 02:00 hours must stay separate.
    start, _end = ai._bounds(day)

    def telemetry(minute, connected):
        at = (start + timedelta(minutes=minute)).astimezone(ai.LOCAL_TZ)
        return {"atLocal": at.isoformat(), "connected": connected}

    with tempfile.TemporaryDirectory() as temp:
        history = Path(temp) / "history.sqlite"
        create_history(history)
        ai.HISTORY_DB = str(history)
        assert ai._ev_surplus_day(day, [])["available"] is False

        with sqlite3.connect(history) as con:
            for minute, grid, tesla in (
                (120, -2000, 0), (180, -2000, 0),  # 02:00 summer and winter time
                (600, -1349, 0),                   # just below the start value
                (720, -2000, 0), (725, -1600, 0),  # car absent, then present
                (730, 500, 2000),                  # 1500 W surplus while charging
                (900, 2400, 0),                    # import
            ):
                stamp = ai._iso_z(start + timedelta(minutes=minute))
                for device, value in ((1, grid), (5, tesla)):
                    con.execute(
                        "INSERT INTO measurements(ts_utc,device_id,metric_id,value_real)"
                        " VALUES(?,?,1,?)", (stamp, device, value))
        result = ai._ev_surplus_day(
            day, [telemetry(720, False), telemetry(725, True), telemetry(730, True)])

    assert result["windowCount"] == 3 and result["coveredMinutes"] == 35
    assert result["windows"][0]["startLocal"] == "2026-10-25T02:00:00+02:00"
    assert result["windows"][1]["startLocal"] == "2026-10-25T02:00:00+01:00"
    noon = result["windows"][2]
    assert (noon["avgSurplusW"], noon["maxSurplusW"]) == (1700, 2000)
    assert (noon["connectedMinutes"], noon["notConnectedMinutes"]) == (10, 5)
    assert result["minutesAtOrAboveStart"] == 25
    assert result["connectionUnknownMinutes"] == 10
    assert [c["connected"] for c in result["connectionChanges"]] == [False, True]


def check_energy_periods():
    """Week totals must come from meter differences, with gaps and resets visible."""
    import sqlite3
    from datetime import datetime
    from test_ai_v0_3_context_contract import create_history

    ai = load_module()
    day = date(2026, 12, 23)  # Wednesday
    now = datetime(2026, 12, 23, 13, 0, tzinfo=ai.timezone.utc)
    with tempfile.TemporaryDirectory() as temp:
        history = Path(temp) / "history.sqlite"
        create_history(history)
        ai.HISTORY_DB = str(history)
        with sqlite3.connect(history) as con:
            con.execute("INSERT INTO devices(id,device_key) VALUES(50,'battery_alphaess')")
            for ident, key in enumerate(
                ("battery_charge_total_kwh", "battery_discharge_total_kwh",
                 "energy_delivered_kwh", "soc_pct", "nominal_capacity_kwh"), 50):
                con.execute("INSERT INTO metrics(id,metric_key) VALUES(?,?)", (ident, key))

            def add(at, device, metric, value):
                con.execute(
                    "INSERT INTO measurements(ts_utc,device_id,metric_id,value_real)"
                    " VALUES(?,?,?,?)", (ai._iso_z(at), device, metric, value))

            for back in range(31):
                at = ai._bounds(day - timedelta(days=back))[0] - timedelta(minutes=2)
                if back != 3:  # no battery reading at the start of 20 December
                    add(at, 50, 50, 200 - 2 * back)
                if back <= 4:  # discharge meter available since 19 December
                    add(at, 50, 51, 100 - back)
                add(at, 5, 52, 10 if back < 2 else 900)  # meter replaced
                add(at, 50, 53, 20)
                add(at, 50, 54, 8)
            add(now - timedelta(minutes=5), 50, 50, 201.5)
            add(now - timedelta(minutes=5), 50, 51, 100.1)
            add(now - timedelta(minutes=5), 50, 53, 30)
            add(now - timedelta(minutes=5), 50, 54, 8)
        result = ai._energy_periods(day, now)

    week = result["last7Days"]
    assert (week["fromDate"], week["toDate"]) == ("2026-12-17", "2026-12-23")
    assert week["values"]["batteryChargedKWh"]["kWh"] == 13.5
    assert week["values"]["batteryChargedKWh"]["complete"] is True
    assert week["values"]["batteryDischargedKWh"] == {
        "kWh": 4.1, "complete": False, "measuredFromDate": "2026-12-19"}
    assert week["values"]["teslaChargedKWh"]["kWh"] is None
    assert week["values"]["gridImportKWh"]["kWh"] is None
    assert week["batteryOwnUseKWh"] is None  # discharge meter started late
    # This week: 5.5 in, 2.1 out and 0.8 kWh more stored.
    assert result["thisCalendarWeek"]["batteryOwnUseKWh"] == 2.6
    last = result["previousCalendarWeek"]
    assert (last["fromDate"], last["toDate"]) == ("2026-12-14", "2026-12-20")
    assert last["values"]["batteryChargedKWh"]["kWh"] == 14
    assert result["thisCalendarWeek"]["fromDate"] == "2026-12-21"
    days = {item["date"]: item["batteryChargedKWh"] for item in result["days"]}
    assert result["days"][-1]["batteryOwnUseKWh"] == 0.6  # 1.5 in, 0.1 out, 0.8 stored
    assert len(days) == 31 and days["2026-12-23"] == 1.5 and days["2026-12-18"] == 2
    assert days["2026-12-19"] is None and days["2026-12-20"] is None


def check_consumer_overview():
    """Ranking must use the charger meter and never invent an unknown remainder."""
    import sqlite3
    from datetime import datetime
    from test_ai_v0_3_context_contract import create_history

    ai = load_module()
    day = date(2026, 12, 22)
    now = datetime(2026, 12, 23, 13, 0, tzinfo=ai.timezone.utc)
    with tempfile.TemporaryDirectory() as temp:
        history = Path(temp) / "history.sqlite"
        create_history(history)
        ai.HISTORY_DB = str(history)
        with sqlite3.connect(history) as con:
            con.executescript("""
                INSERT INTO devices(id,device_key) VALUES(50,'battery_alphaess');
                INSERT INTO metrics(id,metric_key) VALUES
                    (50,'energy_delivered_kwh'),(51,'battery_ac_power_w'),
                    (52,'energy_export_kwh');
                CREATE TABLE house_energy_intervals(
                    start_ts_utc TEXT, end_ts_utc TEXT, house_kwh REAL,
                    pv_total_kwh REAL, quality TEXT);
            """)
            # Charger meter: 5.8 and 12.3 kWh shifted past midnight, 14.6 on the 22nd.
            meter = {date(2026, 12, 15): 5.8, date(2026, 12, 16): 12.3, day: 14.6}
            reading = 100.0
            for back in range(31, -2, -1):
                item = day - timedelta(days=back)
                start = ai._bounds(item)[0]
                con.execute(
                    "INSERT INTO measurements(ts_utc,device_id,metric_id,value_real)"
                    " VALUES(?,5,50,?)", (ai._iso_z(start - timedelta(minutes=2)), reading))
                con.execute(
                    "INSERT INTO measurements(ts_utc,device_id,metric_id,value_real)"
                    " VALUES(?,1,52,?)",
                    (ai._iso_z(start - timedelta(minutes=2)), 503 if item > day else 500))
                reading += meter.get(item, 0)
                recorded = {date(2026, 12, 15): 11.2, date(2026, 12, 16): 7.1, day: 6.6}
                tesla = recorded.get(item, 0) * 1000 / 24
                for quarter in range(96):
                    at = start + timedelta(minutes=15 * quarter)
                    night = at.astimezone(ai.LOCAL_TZ).hour < 5
                    tesla_now = 0 if night else tesla * 24 / 19
                    grid = 300 + 500 + 50 + tesla_now
                    for device, metric, watts in (
                        (1, 1, grid), (5, 1, tesla_now), (6, 1, 0), (7, 1, 500),
                        (50, 51, -50)):
                        con.execute(
                            "INSERT INTO measurements_15m(slot_start_utc,device_id,"
                            "metric_id,value_avg,energy_wh) VALUES(?,?,?,?,?)",
                            (ai._iso_z(at), device, metric, watts, watts / 4))
                    if item == day:
                        con.execute(
                            "INSERT INTO house_energy_intervals VALUES(?,?,?,?,'estimated')",
                            (ai._iso_z(at), ai._iso_z(at + timedelta(minutes=15)), 51.2 / 96, 2.4 / 96))
        result = ai._consumer_overview(ai._energy_periods(day, now), day, now)

    today = result["day"]
    assert [(r["consumer"], r["kWh"], r["basis"]) for r in today["ranking"]] == [
        ("OTHER", 16.2, "ESTIMATE"),  # 51.2 - 1.2 battery - 14.6 - 12 - 7.2
        ("TESLA", 14.6, "MEASURED"), ("QUATT", 12.0, "MEASURED"),
        ("ALWAYS_ON_LOAD", 7.2, "ESTIMATE"), ("ELECTRIC_BOILER", 0.0, "MEASURED")]
    assert today["alwaysOnW"] == 300 and today["unknown"] == ["BATTERY_OWN_USE"]
    week = result["last7Days"]
    assert week["houseWithoutBatteryKWh"] is None
    assert "OTHER" in week["unknown"] and week["incompleteDays"] == {}
    # Quarter averages hide short export peaks; the surplus must include the meter.
    assert result["solar"]["last7Days"]["surplusKWh"] == 3
    assert result["solar"]["last7Days"]["exportKWh"] == 3
    # Solar production is known for one day; that must not become a week total.
    solar = result["solar"]
    assert (solar["last7Days"]["pvKWh"], solar["last7Days"]["pvKnownDays"]) == (None, 1)
    assert solar["days"][-1] == {"date": "2026-12-22", "pvKWh": 2.4, "surplusKWh": 3}
    assert solar["thisCalendarMonth"]["fromDate"] == "2026-12-01"
    # The shifted days match together; only the 22nd misses recorded power.
    assert result["teslaDataGaps"] == [
        {"date": "2026-12-22", "meterKWh": 14.6, "recordedPowerKWh": 6.6}]


def check_hidden_charging():
    """A recorded zero must not prove that the car was idle when the grid shows it."""
    import sqlite3
    from test_ai_v0_3_context_contract import create_history

    ai = load_module()
    day = date(2026, 12, 22)
    start = ai._bounds(day)[0]
    local = lambda minute: (
        start + timedelta(minutes=minute)).astimezone(ai.LOCAL_TZ).isoformat()
    with tempfile.TemporaryDirectory() as temp:
        history = Path(temp) / "history.sqlite"
        create_history(history)
        ai.HISTORY_DB = str(history)
        with sqlite3.connect(history) as con:
            con.executescript("""
                INSERT INTO metrics(id,metric_key) VALUES
                    (60,'grid_l1_power_w'),(61,'grid_l2_power_w'),(62,'grid_l3_power_w');
            """)
            for minute in range(600, 1200, 5):
                charging = 660 <= minute < 770
                cooking = 1060 <= minute < 1080  # three phases busy, but no request
                one_phase = 900 <= minute < 930  # request, load on one phase only
                phases = (
                    (1490, 1470, 2080) if charging else (1855, 1419, 2245) if cooking
                    else (150, 2700, 700) if one_phase else (100, 200, 700))
                for device, metric, watts in (
                    *((1, 60 + i, w) for i, w in enumerate(phases)), (5, 1, 0)):
                    con.execute(
                        "INSERT INTO measurements(ts_utc,device_id,metric_id,value_real)"
                        " VALUES(?,?,?,?)",
                        (ai._iso_z(start + timedelta(minutes=minute)), device, metric, watts))
        control = [
            {"atLocal": local(m), "requestedA": 6, "targetW": 4140, "chargeState": "paused"}
            for m in (*range(655, 770, 10), *range(895, 930, 10))
        ] + [{"atLocal": local(1055), "requestedA": 0, "targetW": 0}]
        windows = ai._hidden_charging(day, control)
    assert windows == [
        (start + timedelta(minutes=660), start + timedelta(minutes=770))]

    timeline = [{"atLocal": local(m), "teslaW": 0, "otherHouseWDerived": 4700}
                for m in (690, 800)]
    telemetry = [{"atLocal": local(690), "connected": True, "charging": False}]
    ai._mark_unreliable_charger_data(windows, timeline, telemetry, control)
    assert timeline[0]["teslaW"] is None and timeline[0]["otherHouseWDerived"] is None
    assert timeline[1]["teslaW"] == 0
    assert telemetry[0]["charging"] is None and telemetry[0]["connected"] is True
    assert control[4]["chargerDataUnreliable"] is True
    assert "chargerDataUnreliable" not in control[-1]


def check_quatt_performance():
    """Cold weather must not look like a fault, and a real drop must be found."""
    import sqlite3
    from datetime import datetime
    from test_ai_v0_3_context_contract import create_history

    ai = load_module()
    day = date(2026, 12, 23)
    now = datetime(2026, 12, 23, 13, 0, tzinfo=ai.timezone.utc)
    cold = {day - timedelta(days=back) for back in (9, 8, 2)}
    faulty = day - timedelta(days=1)
    with tempfile.TemporaryDirectory() as temp:
        history = Path(temp) / "history.sqlite"
        create_history(history)
        ai.HISTORY_DB = str(history)
        assert ai._quatt_performance(day, now)["available"] is False
        with sqlite3.connect(history) as con:
            con.executescript("""
                INSERT INTO metrics(id,metric_key) VALUES (70,'hp1_thermal_power_w'),
                    (71,'hp2_thermal_power_w'),(72,'outside_temperature_c'),
                    (73,'gas_meter_m3'),(74,'supervisory_control_mode');
            """)
            meter = 1000.0
            for back in range(40, -1, -1):
                item = day - timedelta(days=back)
                start = ai._bounds(item)[0]
                con.execute(
                    "INSERT INTO measurements(ts_utc,device_id,metric_id,value_real)"
                    " VALUES(?,1,73,?)",
                    # On most days the last gas was used hours before midnight.
                    (ai._iso_z(start - timedelta(hours=3 if back % 2 else 0, minutes=3)),
                     meter))
                meter += 5 if item in cold else 1
                ratio = 2.2 if item in cold else 3.0 if item == faulty else 4.0
                for quarter in range(56 if back == 0 else 96):
                    at = ai._iso_z(start + timedelta(minutes=15 * quarter))
                    for metric, average, energy in (
                        (1, 800, 200), (70, 400 * ratio, 100 * ratio),
                        (71, 400 * ratio, 100 * ratio),
                        (72, -1 if item in cold else 5, None)):
                        con.execute(
                            "INSERT INTO measurements_15m(slot_start_utc,device_id,"
                            "metric_id,value_avg,energy_wh) VALUES(?,7,?,?,?)",
                            (at, metric, average, energy))
                    con.execute(
                        "INSERT INTO measurements_15m(slot_start_utc,device_id,metric_id,"
                        "value_avg,value_min,value_max) VALUES(?,7,74,?,?,?)",
                        (at, *((3, 3, 3) if item in cold and quarter < 48
                               else (2, 1, 3) if item in cold and quarter < 52
                               else (0, 0, 0))))
        result = ai._quatt_performance(day, now)

    days = {item["fromDate"]: item for item in result["days"]}
    chilly = days["2026-12-21"]
    assert (chilly["heatPerKWh"], chilly["assessment"]) == (2.2, "NORMAL")
    assert (chilly["electricKWh"], chilly["heatKWh"], chilly["gasM3"]) == (19.2, 42.2, 5)
    # 12.5 hours asked; 4 m3 above the usual 1 m3 of hot water is about 35 kWh.
    assert chilly["boiler"] == {
        "requestHours": 12.5, "heatKWhEstimate": 35, "sharePctEstimate": 45}
    assert result["hotWaterGasPerDayM3"] == 1
    assert days["2026-12-20"]["boiler"] == {
        "requestHours": 0, "heatKWhEstimate": 0, "sharePctEstimate": 0}
    bad = days["2026-12-22"]
    assert (bad["heatPerKWh"], bad["deviationPct"]) == (3, -25)
    assert bad["assessment"] == "WORSE_THAN_NORMAL"
    assert days["2026-12-20"]["assessment"] == "NORMAL"
    # The last gas reading of today is over 12 hours old.
    assert days["2026-12-23"]["coveragePct"] == 100 and days["2026-12-23"]["gasM3"] is None
    assert result["previousCalendarWeek"]["fromDate"] == "2026-12-14"
    assert [row["outsideFromC"] for row in result["normalByOutsideTemperature"]] == [-3, 3]


def check_solar_outlook():
    """The planner forecast is only for today, and an old plan is not a forecast."""
    import sqlite3
    import zlib
    from datetime import datetime

    ai = load_module()
    now = datetime(2026, 12, 23, 15, 0, tzinfo=ai.timezone.utc)
    slots = [{
        "slot_start_utc": ai._iso_z(now + timedelta(minutes=15 * i)),
        "pvForecastW": 1000 if 64 <= i < 80 else 0,  # 08:00-12:00 tomorrow
        "forecastExportBeforeFlexW": 200 if 64 <= i < 80 else 0,
    } for i in range(96)]
    with tempfile.TemporaryDirectory() as temp:
        ai.PLANNER_DB = str(Path(temp) / "planner.sqlite")
        with sqlite3.connect(ai.PLANNER_DB) as con:
            con.execute("CREATE TABLE planner_snapshots(generated_at_utc TEXT, snapshot_zlib BLOB)")
            con.execute("INSERT INTO planner_snapshots VALUES(?,?)", (
                ai._iso_z(now - timedelta(minutes=5)),
                zlib.compress(json.dumps({"plan": {"slots": slots}}).encode())))
        today = date(2026, 12, 23)
        assert ai._solar_outlook(today, now)["dates"] == [
            {"date": "2026-12-23", "hours": 8, "pvKWh": 0, "surplusKWh": 0},
            {"date": "2026-12-24", "hours": 16, "pvKWh": 4, "surplusKWh": 0.8}]
        assert ai._solar_outlook(date(2026, 12, 22), now)["available"] is False
        assert ai._solar_outlook(today, now + timedelta(hours=3))["available"] is False


def check_local_times():
    """The model must see clock times, or it reports a deadline one hour early."""
    ai = load_module()
    evidence = {
        "deadlineOutcomes": [{"deadlineAt": "2026-12-13T17:30:00Z"}],
        "windows": [{"start": "2026-07-01T10:00:00.250000+00:00"}],
        "atLocal": "2026-12-13T18:30:00+01:00", "date": "2026-12-13", "text": "om 17:30Z",
    }
    text = ai._model_input_text("Vraag", evidence)
    sent = json.loads(text[text.index("{"):])
    assert sent["deadlineOutcomes"][0]["deadlineAt"] == "2026-12-13T18:30:00+01:00"
    assert sent["windows"][0]["start"] == "2026-07-01T12:00:00.250000+02:00"
    assert {key: sent[key] for key in ("atLocal", "date", "text")} == {
        key: evidence[key] for key in ("atLocal", "date", "text")}
    assert evidence["deadlineOutcomes"][0]["deadlineAt"].endswith("Z")  # copy only


def check_canonical_pv():
    """Frozen Homey GoodWe power must not appear as solar power or house load."""
    import sqlite3
    from test_ai_v0_3_context_contract import create_history

    ai = load_module()
    path = ROOT / "services/pi/history/build_house_energy_history.py"
    spec = importlib.util.spec_from_file_location("house_energy_builder", path)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    start_new = ai._bounds(ai.CANONICAL_PV_FROM)[0]
    assert start_new.astimezone(ai.timezone.utc) == builder.SEMS_CUTOVER_UTC

    with tempfile.TemporaryDirectory() as temp:
        history = Path(temp) / "history.sqlite"
        create_history(history)
        ai.HISTORY_DB = str(history)
        assert ai._timeline(date(2026, 10, 3))[0]["pvW"] > 0  # legacy day unchanged
        builder.build(history)  # creates the real derived table

        day = date(2026, 12, 7)
        start = ai._bounds(day)[0]
        with sqlite3.connect(history) as con:
            for minute in (0, 720, 725):
                stamp = ai._iso_z(start + timedelta(minutes=minute))
                for device, value in ((1, 1000), (2, 0), (3, 400), (4, 243), (5, 500)):
                    con.execute(
                        "INSERT INTO measurements(ts_utc,device_id,metric_id,value_real)"
                        " VALUES(?,?,1,?)", (stamp, device, value))
            # 00:00 known zero, 12:00-12:05 known 1200 W, 12:05 only one minute known.
            for minute, length, pv in ((0, 5, 0.0), (718, 7, 0.14), (725, 1, 0.02)):
                con.execute(
                    "INSERT INTO house_energy_intervals(start_ts_utc,end_ts_utc,"
                    "duration_seconds,pv_total_kwh,quality) VALUES(?,?,?,?,'observed')",
                    (ai._iso_z(start + timedelta(minutes=minute)),
                     ai._iso_z(start + timedelta(minutes=minute + length)),
                     length * 60, pv))
        night, noon, unknown = ai._timeline(day)
    assert (night["pvW"], night["houseW"]) == (0, 1000)
    assert (noon["pvW"], noon["houseW"], noon["otherHouseWDerived"]) == (1200, 2200, 1700)
    assert unknown["pvW"] is unknown["houseW"] is unknown["otherHouseWDerived"] is None
    assert unknown["gridW"] == 1000


def check_question_day_selection():
    """A question about an earlier day must not be answered with today's evidence."""
    ai = load_module()
    today = date(2026, 12, 23)

    def select(question, requested="today", context=None):
        day, meta = ai._select_day(requested, question, context, today)
        return day.isoformat(), meta["source"], meta["otherDatesNotCovered"]

    for text, expected in (
        ("Waarom stopte het laden op 20 december om 19:10?", "2026-12-20"),
        ("EV op 4 dec om 04:52", "2026-12-04"),
        ("Laden op 20-12-2026?", "2026-12-20"),
        ("Laden op 2026-12-08?", "2026-12-08"),
        ("Hoe ging het gisteren?", "2026-12-22"),
        ("Hoe ging het afgelopen zondag?", "2026-12-20"),
        # Without a year, a date far ahead means last year.
        ("Export op 1 mei?", "2026-05-01"),
        ("Export op 30 januari 2026?", "2026-01-30"),
    ):
        assert select(text) == (expected, "QUESTION", []), text
    assert ai._dates_in_text("op 28 december", date(2026, 3, 1)) == [date(2025, 12, 28)]

    # The request's local reference day applies even across a year boundary.
    for requested in (None, "", "today"):
        day, meta = ai._select_day(requested, "Hoeveel stroom?", None, date(2027, 1, 1))
        assert (day, meta["source"]) == (date(2027, 1, 1), "DEFAULT_TODAY")
    day, meta = ai._select_day("yesterday", "Hoeveel stroom?", None, date(2027, 1, 1))
    assert (day, meta["source"]) == (date(2026, 12, 31), "REQUEST")

    # No usable past date: keep today. Invalid and upcoming dates are not guessed.
    for text in ("Waarom laadt de Tesla niet?", "Laden op 31 februari?",
                 "Deadline op 25 december?", "Hij laadt 10-12 A om 14:00"):
        assert select(text) == ("2026-12-23", "DEFAULT_TODAY", []), text

    assert select("Vergelijk 20 december met 8 december") == (
        "2026-12-20", "QUESTION", ["2026-12-08"])
    # An explicit API date wins over the text.
    assert select("Hoe was 20 december?", "2026-12-08")[:2] == ("2026-12-08", "REQUEST")
    context = [{"role": "user", "content": "Laden op 20 december?"},
               {"role": "assistant", "content": "Op 23 december 2026 is geen bewijs."}]
    assert select("Waarom dan?", context=context) == ("2026-12-20", "CONVERSATION", [])
    assert select("Hoeveel PV vandaag?", context=context)[0] == "2026-12-23"
    # A period of its own or a comparison is not a reference to the earlier question.
    for text in (
        "Hoe presteert de Quatt deze week?", "En hoe was die vorige week?",
        "Welke dagen presteerde de Quatt de afgelopen maand slechter dan normaal?",
        "Was het verbruik de laatste 14 dagen hoger?", "Is het nu kouder dan normaal?",
        "Laadde hij langzamer dan normaal?",
    ):
        assert select(text, context=context) == ("2026-12-23", "DEFAULT_TODAY", []), text
    timed = [{"role": "user", "content": "Laden op 20 december om 19:10?"}]
    assert ai._context_followup_anchors("En die deze week?", today, timed) == []
    assert len(ai._context_followup_anchors("Waarom dan?", today, timed)) == 1
    for text in ("Wanneer dan?", "En die dag?", "Hoe zat het met de vorige?",
                 "Waarom stopte het toen op dit tijdslot?", "Was dat meer dan die dag ervoor?"):
        assert select(text, context=context)[:2] == ("2026-12-20", "CONVERSATION"), text


def main():
    check_dense_history()
    check_question_day_selection()
    check_consumer_overview()
    check_hidden_charging()
    check_quatt_performance()
    check_solar_outlook()
    check_local_times()
    check_canonical_pv()
    check_energy_periods()
    check_ev_surplus_day()
    check_battery_evidence()
    check_deadline_execution_evidence()
    ai = load_module()

    inactive = ai._deadline_semantics(
        {
            "deadlineActive": False,
            "remainingKWh": 3.85,
            "deadlineAt": "2026-09-20T07:00:00Z",
        },
        "2026-10-04T08:00:00+02:00",
    )
    assert inactive["effective"] is False
    assert inactive["state"] == "INACTIVE"

    stale_active = ai._deadline_semantics(
        {
            "deadlineActive": True,
            "remainingKWh": 3.85,
            "deadlineAt": "2026-10-02T18:00:00Z",
            "status": "TRACKING",
        },
        "2026-10-04T08:00:00+02:00",
    )
    assert stale_active["effective"] is False
    assert stale_active["state"] == "EXPIRED_OR_STALE"

    active = ai._deadline_semantics(
        {
            "active": True,
            "remainingKWh": 5.0,
            "deadlineAt": "2026-10-04T18:00:00Z",
            "status": "TRACKING",
        },
        "2026-10-04T08:00:00+02:00",
    )
    assert active["effective"] is True
    assert active["state"] == "ACTIVE"

    planner = [{
        "snapshotGeneratedAtLocal": "2026-10-04T08:00:00+02:00",
        "deadline": {
            "active": False,
            "remainingKWh": 3.85,
            "deadlineAt": "2026-09-20T07:00:00Z",
        },
    }]
    flex = [{
        "snapshotCapturedAtLocal": "2026-10-04T08:00:00+02:00",
        "priority": {
            "ev": {
                "deadlineActive": True,
                "remainingKWh": 3.85,
                "deadlineAt": "2026-10-02T18:00:00Z",
                "urgency": "AVAILABLE_LATER",
            }
        },
    }]

    ai._annotate_deadline_semantics(planner, flex)

    # A legacy planner flag must not be presented as proof of no deadline.
    assert planner[0]["deadline"]["deadlineSemantics"]["effective"] is None
    assert flex[0]["priority"]["ev"]["deadlineSemantics"]["state"] == "EXPIRED_OR_STALE"

    instructions = ai.SYSTEM_INSTRUCTIONS
    assert "directly observed device-state fields" in instructions
    assert "washerActive" in instructions
    assert "dryerActive" in instructions
    assert "mention that state as a Feit" in instructions
    assert "Relevance is mandatory" in instructions
    # A freer form must not weaken the rule against invented content.
    assert "Never fill the gap with an invented number" in instructions
    assert "Missing is never the same as zero" in instructions
    assert "Use ONLY the supplied EMS evidence for factual claims" in instructions
    assert "do not mention unrelated device-state observations" in instructions
    assert "whether the Tesla charged" in instructions
    assert "omit washer/dryer state" in instructions
    assert "Never equate an active device state with measured power attribution" in instructions
    assert "evidenceSelection.mode is EXPLICIT_TIME_WINDOW" in instructions
    assert "Recent conversation context" in instructions
    assert "referential context only" in instructions
    assert "TOPIC_DAY_SCOPE" in instructions
    assert "omittedFields" in instructions
    assert "evidenceSelection.inputBudget.status" in instructions
    assert "budgetCompactedFields" in instructions
    assert "Easee requestedA matching the EMS request while offeredA is lower" in instructions
    assert "consistent with Equalizer/load-balancing constraint" in instructions

    downstream = ai._ev_intent_reason_context({
        "intent": {
            "policyProjection": {
                "reason": "HOMEY_EXECUTOR_DEADLINE_GUARD",
                "realtime": {"phaseShadow": {}},
            },
            "targets": {"ev": {"source": "REMAINING_KWH_OVER_TIME_TO_DEADLINE"}},
        },
        "deviceHealth": {
            "easee": {
                "requestedA": 10,
                "offeredA": 8,
                "targetCircuitA": 20,
                "measureW": 5647,
                "phaseCurrentsA": {"l1": 8.06, "l2": 8.11, "l3": 8.09},
            },
            "equalizer": {
                "deviceAvailable": True,
                "measureW": 7868,
                "phaseCurrentsA": {"l1": 16, "l2": 9, "l3": 8},
                "telemetryAgeSec": 1,
            },
            "p1": {"l1A": 15.89, "l2A": 9.41, "l3A": 8.39},
        },
    })
    assert downstream["easeeRequestedA"] == 10
    assert downstream["easeeOfferedA"] == 8
    assert downstream["easeeTargetCircuitA"] == 20
    assert downstream["offeredBelowRequestedA"] is True
    assert downstream["easeePhaseCurrentsA"]["l1"] == 8.06
    assert downstream["equalizerAvailable"] is True
    assert downstream["equalizerPhaseCurrentsA"]["l1"] == 16
    assert downstream["p1PhaseCurrentsA"]["l1"] == 15.89

    day = date(2026, 10, 4)
    explicit = ai._explicit_question_anchors(
        "Waarom was het verbruik rond 05:20 zo hoog?",
        day,
    )
    assert len(explicit) == 1
    assert explicit[0].hour == 5
    assert explicit[0].minute == 20
    assert ai._explicit_question_anchors(
        "Hoe heeft het EMS het vandaag gedaan?",
        day,
    ) == []

    points = [
        {"atLocal": "2026-10-04T04:49:00+02:00", "id": "too-early"},
        {"atLocal": "2026-10-04T04:50:00+02:00", "id": "window-start"},
        {"atLocal": "2026-10-04T05:20:00+02:00", "id": "anchor"},
        {"atLocal": "2026-10-04T05:50:00+02:00", "id": "window-end"},
        {"atLocal": "2026-10-04T05:51:00+02:00", "id": "too-late"},
        {"atLocal": "2026-10-04T14:00:00+02:00", "id": "other-time"},
    ]
    selected = ai._select_points_near_anchors(points, explicit)
    assert [point["id"] for point in selected] == [
        "window-start",
        "anchor",
        "window-end",
    ]
    assert ai._select_points_near_anchors(points, []) == points

    two_anchors = ai._explicit_question_anchors(
        "Vergelijk 05:20 met 14:00.",
        day,
    )
    selected_two = ai._select_points_near_anchors(points, two_anchors)
    assert [point["id"] for point in selected_two] == [
        "window-start",
        "anchor",
        "window-end",
        "other-time",
    ]

    fallback = ai._question_anchors(
        "Hoe heeft het EMS het vandaag gedaan?",
        day,
        {
            "surplusWindowsForReplay": [
                {"start": "2026-10-04T10:00:00+02:00"}
            ]
        },
        [],
    )
    assert len(fallback) == 1
    assert fallback[0].hour == 10
    assert fallback[0].minute == 0

    context = ai._validate_conversation_context([
        {
            "role": "user",
            "content": "De EV deadline loopt tot 17:00.",
        },
        {
            "role": "assistant",
            "content": "Om 16:45 zat de planner in dat tijdslot.",
        },
    ])
    assert len(context) == 2
    context_anchor = ai._context_followup_anchors(
        "Waarom staat er in dit tijdslot geen waarde?",
        day,
        context,
    )
    assert len(context_anchor) == 1
    assert context_anchor[0].hour == 16
    assert context_anchor[0].minute == 45

    assert ai._question_topics(
        "is de deadline opdracht goed in de keten verwerkt?",
        [],
    ) == ["EV"]

    followup_topics = ai._question_topics(
        "waarom staat er op de PV&Flex pagina dan in dit tijdslot geen waarde?",
        context,
    )
    assert "PV_FLEX" in followup_topics
    assert "EV" in followup_topics

    try:
        ai._validate_conversation_context([
            {
                "role": "assistant",
                "content": "x" * (ai.MAX_CONTEXT_MESSAGE_CHARS + 1),
            }
        ])
        raise AssertionError("oversized context must fail")
    except ValueError as exc:
        assert str(exc) == "CONTEXT_INVALID"

    bounded_source = [
        {"id": index, "state": "A" if index < 50 else "B"}
        for index in range(100)
    ]
    bounded = ai._bounded_points(
        bounded_source,
        10,
        change_paths=(("state",),),
    )
    assert len(bounded) == 10
    assert bounded[0]["id"] == 0
    assert bounded[-1]["id"] == 99
    assert any(item["state"] == "A" for item in bounded)
    assert any(item["state"] == "B" for item in bounded)

    def points(count, prefix):
        return [
            {
                "atLocal": (
                    f"2026-10-04T{index // 60:02d}:{index % 60:02d}:00+02:00"
                ),
                "id": f"{prefix}-{index}",
            }
            for index in range(count)
        ]

    ai._load_performance = lambda _day: {
        "schema": "EMS_PI_DAY_PERFORMANCE_V0.1",
        "surplusWindowsForReplay": [],
    }
    ai._ev_control_events = lambda _day: points(100, "control")
    ai._ev_telemetry = lambda _day: points(100, "telemetry")
    ai._quooker_events = lambda _day: points(100, "quooker")
    ai._timeline = lambda _day: points(100, "timeline")
    ai._planner_decision_window = lambda _day, _anchors: []
    ai._flex_context_window = lambda _day, _anchors: [
        {"id": index} for index in range(5)
    ]
    ai._forecast_vs_actual_15m = lambda _day, _anchors: {
        "available": True,
        "summary": {},
        "slots": [],
    }
    ai._load_health = lambda: {
        "schema": "EMS_PI_HEALTH_V0.1",
        "status": "HEALTHY",
    }

    ev_evidence = ai.build_evidence(
        day,
        "is de deadline opdracht goed in de keten verwerkt?",
        [],
    )
    assert ev_evidence["evidenceSelection"]["mode"] == "TOPIC_DAY_SCOPE"
    assert ev_evidence["evidenceSelection"]["topics"] == ["EV"]
    assert len(ev_evidence["evControlEvents"]) <= ai.DAY_SCOPE_LIMITS["evControlEvents"]
    assert len(ev_evidence["evTelemetry5m"]) <= ai.DAY_SCOPE_LIMITS["evTelemetry5m"]
    assert ev_evidence["quookerEvents"] == []
    assert len(ev_evidence["flexContextWindow"]) <= ai.DAY_SCOPE_LIMITS["flexContextWindow"]

    pv_evidence = ai.build_evidence(
        day,
        "waarom staat er op de PV&Flex pagina geen waarde?",
        [],
    )
    assert pv_evidence["evidenceSelection"]["mode"] == "TOPIC_DAY_SCOPE"
    assert "PV_FLEX" in pv_evidence["evidenceSelection"]["topics"]
    assert pv_evidence["evControlEvents"] == []
    assert pv_evidence["evTelemetry5m"] == []
    assert pv_evidence["quookerEvents"] == []

    pv_context = [
        {
            "role": "user",
            "content": "Ik kijk naar het PV&Flex tijdslot rond 00:45.",
        },
        {
            "role": "assistant",
            "content": "Rond 00:45 is dit het relevante PV&Flex tijdslot.",
        },
    ]
    pv_context_evidence = ai.build_evidence(
        day,
        "waarom staat er op de PV&Flex pagina dan in dit tijdslot geen waarde?",
        pv_context,
    )
    assert pv_context_evidence["evidenceSelection"]["mode"] == "CONTEXT_TIME_WINDOW"
    assert pv_context_evidence["evidenceSelection"]["topics"] == ["PV_FLEX"]
    assert pv_context_evidence["evidenceSelection"]["contextTimeAnchorsLocal"] == [
        "2026-10-04T00:45:00+02:00"
    ]
    assert pv_context_evidence["evidenceSelection"]["originalCounts"]["evControlEvents"] == 100
    assert pv_context_evidence["evidenceSelection"]["selectedCounts"]["evControlEvents"] == 0
    assert pv_context_evidence["evidenceSelection"]["selectedCounts"]["evTelemetry5m"] == 0
    assert pv_context_evidence["evControlEvents"] == []
    assert pv_context_evidence["evTelemetry5m"] == []
    assert pv_context_evidence["quookerEvents"] == []
    assert "evControlEvents" in pv_context_evidence["evidenceSelection"]["omittedFields"]
    assert "evTelemetry5m" in pv_context_evidence["evidenceSelection"]["omittedFields"]

    pv_explicit_evidence = ai.build_evidence(
        day,
        "waarom ontbreekt PV&Flex om 00:45?",
        [],
    )
    assert pv_explicit_evidence["evidenceSelection"]["mode"] == "EXPLICIT_TIME_WINDOW"
    assert pv_explicit_evidence["evidenceSelection"]["topics"] == ["PV_FLEX"]
    assert pv_explicit_evidence["evControlEvents"] == []
    assert pv_explicit_evidence["evTelemetry5m"] == []
    assert pv_explicit_evidence["quookerEvents"] == []

    normal_budget = pv_explicit_evidence["evidenceSelection"]["inputBudget"]
    assert normal_budget["targetTokens"] == 80000
    assert normal_budget["hardLimitTokens"] == 100000
    assert normal_budget["exactTokenizer"] is False
    assert normal_budget["status"] in {
        "WITHIN_BUDGET",
        "COMPACTED_TO_BUDGET",
        "WITHIN_HARD_LIMIT",
    }
    assert normal_budget["estimatedTokens"] <= normal_budget["hardLimitTokens"]

    budget_evidence = {
        "evidenceSelection": {
            "compactedFields": [],
            "selectedCounts": {
                "timeline5m": 100,
                "evTelemetry5m": 0,
                "evControlEvents": 0,
                "quookerEvents": 0,
                "flexContextWindow": 0,
            },
        },
        "timeline5m": [
            {
                "atLocal": f"2026-10-04T00:{index % 60:02d}:00+02:00",
                "blob": "x" * 4000,
            }
            for index in range(100)
        ],
        "evTelemetry5m": [],
        "evControlEvents": [],
        "quookerEvents": [],
        "plannerDecisionWindow": [],
        "flexContextWindow": [],
        "forecastVsActual15m": {"available": True, "summary": {}, "slots": []},
    }
    budgeted = ai._apply_model_input_budget(
        budget_evidence,
        "analyseer vandaag",
        [],
    )
    compact_budget = budgeted["evidenceSelection"]["inputBudget"]
    assert compact_budget["status"] in {
        "COMPACTED_TO_BUDGET",
        "WITHIN_HARD_LIMIT",
    }
    assert compact_budget["compactionStepsApplied"] >= 1
    assert "timeline5m" in compact_budget["budgetCompactedFields"]
    assert len(budgeted["timeline5m"]) < 100
    assert compact_budget["estimatedTokens"] <= ai.MODEL_INPUT_HARD_LIMIT_TOKENS
    if compact_budget["status"] == "COMPACTED_TO_BUDGET":
        assert compact_budget["estimatedTokens"] <= ai.MODEL_INPUT_TARGET_TOKENS
    else:
        assert compact_budget["estimatedTokens"] > ai.MODEL_INPUT_TARGET_TOKENS
    assert budgeted["evidenceSelection"]["selectedCounts"]["timeline5m"] == len(
        budgeted["timeline5m"]
    )

    hard_evidence = {
        "evidenceSelection": {
            "compactedFields": [],
            "selectedCounts": {},
        },
        "timeline5m": [],
        "evTelemetry5m": [],
        "evControlEvents": [],
        "quookerEvents": [],
        "plannerDecisionWindow": [],
        "flexContextWindow": [],
        "forecastVsActual15m": {"available": True, "summary": {}, "slots": []},
        "nonCompactable": "x" * 400000,
    }
    try:
        ai._apply_model_input_budget(
            hard_evidence,
            "analyseer vandaag",
            [],
        )
        raise AssertionError("hard input budget must fail closed")
    except RuntimeError as exc:
        assert str(exc) == "MODEL_INPUT_BUDGET_EXCEEDED"
        assert (
            hard_evidence["evidenceSelection"]["inputBudget"]["status"]
            == "HARD_LIMIT_EXCEEDED"
        )

    maxed = {
        "id": "resp_test_max",
        "status": "incomplete",
        "incomplete_details": {"reason": "max_output_tokens"},
        "usage": {
            "input_tokens": 1200,
            "output_tokens": 4096,
            "output_tokens_details": {"reasoning_tokens": 4096},
            "total_tokens": 5296,
        },
        "output": [{"type": "reasoning"}],
    }
    assert ai._model_failure_reason(maxed) == "MODEL_INCOMPLETE_MAX_OUTPUT_TOKENS"
    maxed_diag = ai._model_response_diagnostics(
        maxed, ai._model_failure_reason(maxed)
    )
    assert maxed_diag["responseId"] == "resp_test_max"
    assert maxed_diag["status"] == "incomplete"
    assert maxed_diag["incompleteReason"] == "max_output_tokens"
    assert maxed_diag["outputTokens"] == 4096
    assert maxed_diag["reasoningTokens"] == 4096
    assert set(maxed_diag) == {
        "event",
        "reason",
        "responseId",
        "status",
        "durationMs",
        "incompleteReason",
        "errorCode",
        "refusalPresent",
        "inputTokens",
        "outputTokens",
        "reasoningTokens",
        "totalTokens",
    }

    refused = {
        "id": "resp_test_refused",
        "status": "completed",
        "output": [{
            "type": "message",
            "content": [{"type": "refusal", "refusal": "not logged"}],
        }],
    }
    assert ai._model_failure_reason(refused) == "MODEL_REFUSED"
    assert ai._model_response_diagnostics(
        refused, ai._model_failure_reason(refused)
    )["refusalPresent"] is True

    completed_empty = {
        "id": "resp_test_empty",
        "status": "completed",
        "output": [{"type": "message", "content": []}],
    }
    assert ai._model_failure_reason(completed_empty) == "MODEL_EMPTY_RESPONSE_COMPLETED"

    normal = {
        "id": "resp_test_ok",
        "status": "completed",
        "output": [{
            "type": "message",
            "content": [{"type": "output_text", "text": "antwoord"}],
        }],
    }
    assert ai._extract_output_text(normal) == "antwoord"
    success_diag = ai._model_success_diagnostics(
        {
            **normal,
            "usage": {
                "input_tokens": 2000,
                "output_tokens": 300,
                "output_tokens_details": {"reasoning_tokens": 120},
                "total_tokens": 2300,
            },
        },
        1234,
    )
    assert success_diag == {
        "event": "EMS_AI_MODEL_RESPONSE_SUCCESS",
        "responseId": "resp_test_ok",
        "status": "completed",
        "durationMs": 1234,
        "inputTokens": 2000,
        "outputTokens": 300,
        "reasoningTokens": 120,
        "totalTokens": 2300,
    }

    print("PASS: AI evidence quality semantics contract")


if __name__ == "__main__":
    main()
