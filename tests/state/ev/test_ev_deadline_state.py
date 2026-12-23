import importlib.util
import unittest
import sqlite3
import tempfile
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

MODULE = Path(__file__).parents[3] / "services/pi/state/ev/deadline/build_deadline_state.py"
spec = importlib.util.spec_from_file_location("deadline_shadow", MODULE)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

NOW = datetime(2026, 9, 20, 0, 0, tzinfo=timezone.utc)
CMD = {
    "requestId": "req-1",
    "requestedAt": "2026-09-19T20:53:16Z",
    "active": True,
    "deadline": "2026-09-20T07:00",
    "currentSoc": 66,
    "targetSoc": 90,
    "calibrationKWhPerPercent": 0.62,
    "goalKWh": 14.88,
    "maxA": 8,
}


def state(ts, meter=100.0, power=0, charging=False):
    return {
        "meta": {"generated_at": ts},
        "tesla": {
            "meter_kwh": meter,
            "power_w": power,
            "charging": charging,
        },
    }


class TestEvDeadlineShadowState(unittest.TestCase):
    def test_first_sample_captures_baseline_but_does_not_integrate(self):
        out = m.build(CMD, state("2026-09-20T00:00:00Z", power=5579, charging=True), {}, NOW)
        self.assertEqual(out["baselineMeterKWh"], 100.0)
        self.assertEqual(out["deliveredKWh"], 0.0)

    def test_one_minute_at_5579w_integrates_about_0093kwh(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", power=5579, charging=True), {}, NOW)
        out = m.build(CMD, state("2026-09-20T00:01:00Z", power=5579, charging=True), first, NOW)
        self.assertAlmostEqual(out["deliveredKWh"], 5579 / 60000, places=6)
        self.assertAlmostEqual(out["remainingKWh"], 14.88 - 5579 / 60000, places=6)

    def test_stationary_meter_does_not_block_power_progress(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", meter=100.0, power=5579, charging=True), {}, NOW)
        out = m.build(CMD, state("2026-09-20T00:01:00Z", meter=100.0, power=5579, charging=True), first, NOW)
        self.assertGreater(out["deliveredKWh"], 0)
        self.assertEqual(out["meterDeliveredKWh"], 0.0)

    def test_meter_jump_is_checkpoint_and_not_double_counted(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", meter=100.0, power=5579, charging=True), {}, NOW)
        second = m.build(CMD, state("2026-09-20T00:01:00Z", meter=100.0, power=0, charging=False), first, NOW)
        out = m.build(CMD, state("2026-09-20T00:02:00Z", meter=100.093, power=0, charging=False), second, NOW)
        self.assertAlmostEqual(out["deliveredKWh"], 5579 / 60000, places=6)
        self.assertEqual(out["meterDeliveredKWh"], 0.093)
        self.assertIn("SESSION_END_METER_CHECKPOINT_OBSERVED", out["diagnostics"])

    def test_five_minute_canonical_interval_is_integrated(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", power=5579, charging=True), {}, NOW)
        out = m.build(CMD, state("2026-09-20T00:05:00Z", power=5579, charging=True), first, NOW)
        self.assertAlmostEqual(out["deliveredKWh"], 5579 * 300 / 3_600_000, places=6)
        self.assertNotIn("TELEMETRY_GAP_NOT_INTEGRATED", out["diagnostics"])

    def test_gap_beyond_canonical_margin_is_not_integrated(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", power=5579, charging=True), {}, NOW)
        out = m.build(CMD, state("2026-09-20T00:08:00Z", power=5579, charging=True), first, NOW)
        self.assertEqual(out["deliveredKWh"], 0.0)
        self.assertIn("TELEMETRY_GAP_NOT_INTEGRATED", out["diagnostics"])

    def test_no_integration_when_previous_sample_not_charging(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", power=0, charging=False), {}, NOW)
        out = m.build(CMD, state("2026-09-20T00:01:00Z", power=5579, charging=True), first, NOW)
        self.assertEqual(out["deliveredKWh"], 0.0)

    def test_watchdog_refresh_same_telemetry_does_not_double_integrate(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", power=5579, charging=True), {}, NOW)
        second = m.build(CMD, state("2026-09-20T00:05:00Z", power=5579, charging=True), first, NOW)
        refreshed = m.build(CMD, state("2026-09-20T00:05:00Z", power=5579, charging=True), second, NOW)
        self.assertEqual(refreshed["deliveredKWh"], second["deliveredKWh"])
        self.assertEqual(refreshed["lastTelemetryAt"], second["lastTelemetryAt"])

    def test_same_request_keeps_immutable_baseline(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", meter=100.0), {}, NOW)
        out = m.build(CMD, state("2026-09-20T00:01:00Z", meter=102.5), first, NOW)
        self.assertEqual(out["baselineMeterKWh"], 100.0)

    def test_new_request_gets_new_baseline_and_zero_progress(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", meter=100.0, power=5579, charging=True), {}, NOW)
        cmd2 = dict(CMD, requestId="req-2")
        out = m.build(cmd2, state("2026-09-20T00:01:00Z", meter=104.0, power=5579, charging=True), first, NOW)
        self.assertEqual(out["baselineMeterKWh"], 104.0)
        self.assertEqual(out["deliveredKWh"], 0.0)

    def test_meter_reset_does_not_erase_integrated_progress(self):
        previous = {
            "requestId": "req-1",
            "baselineMeterKWh": 100.0,
            "baselineCapturedAt": "2026-09-20T00:00:00Z",
            "deliveredKWh": 1.25,
            "remainingKWh": 11.95,
            "lastTelemetryAt": "2026-09-20T00:00:00Z",
            "lastPowerW": 0,
            "charging": False,
        }
        out = m.build(CMD, state("2026-09-20T00:01:00Z", meter=99.0), previous, NOW)
        self.assertEqual(out["deliveredKWh"], 1.25)
        self.assertIn("METER_RESET_SUSPECTED_IGNORED_FOR_REALTIME_PROGRESS", out["diagnostics"])

    def test_latest_start_keeps_a_fixed_margin_before_the_deadline(self):
        # 7.2 kWh at 12 A (8.28 kW) needs 52m10s; the deadline is 05:00 UTC.
        cmd = dict(CMD, goalKWh=7.2, maxA=12)
        out = m.build(cmd, state("2026-09-20T00:00:00Z"), {}, NOW)
        latest = m.parse_utc(out["latestStartAt"])
        deadline = m.parse_utc(out["deadlineAt"])
        self.assertAlmostEqual(
            (deadline - latest).total_seconds(), 7.2 / 8.28 * 3600 + 15 * 60, delta=1
        )
        # The margin must not move the deadline itself or end the request early.
        self.assertEqual(deadline, datetime(2026, 9, 20, 5, 0, tzinfo=timezone.utc))
        inside_margin = datetime(2026, 9, 20, 4, 50, tzinfo=timezone.utc)
        self.assertEqual(
            m.build(cmd, state("2026-09-20T04:50:00Z"), out, inside_margin)["status"],
            "TRACKING",
        )

    def test_inactive_command_never_captures_baseline(self):
        cmd = dict(CMD, active=False)
        out = m.build(cmd, state("2026-09-20T00:00:00Z", meter=100.0), {}, NOW)
        self.assertEqual(out["status"], "INACTIVE")
        self.assertIsNone(out["baselineMeterKWh"])

    def test_missing_meter_does_not_block_power_integration(self):
        first = m.build(CMD, state("2026-09-20T00:00:00Z", meter=100.0, power=3600, charging=True), {}, NOW)
        no_meter = state("2026-09-20T00:01:00Z", meter=None, power=3600, charging=True)
        out = m.build(CMD, no_meter, first, NOW)
        self.assertAlmostEqual(out["deliveredKWh"], 0.06, places=6)
        self.assertEqual(out["baselineMeterKWh"], 100.0)


class ChargeNowLifecycle(unittest.TestCase):
    def command(self, request="manual-1", at=NOW):
        return dict(schema=2, requestId=request, requestedAt=at.isoformat(), active=False,
                    chargeNow=True, maxA=14, deadline="", goalKWh=0, currentSoc=None, targetSoc=None)

    def state(self, at=NOW, connected=True, charge_state="plugged_in_paused"):
        return dict(meta={"generated_at": at.isoformat(), "source_sample_at": at.isoformat()},
                    tesla={"connected": connected, "charge_state": charge_state, "power_w": 0})

    def test_disconnect_is_terminal_and_new_request_required(self):
        cmd = self.command()
        active = m.build(cmd, self.state(), {}, NOW)
        self.assertFalse(active["active"])  # no deadline
        self.assertTrue(active["chargeNow"]["active"])  # zero W/paused is not unplugged
        t = NOW + timedelta(minutes=1)
        ended = m.build(cmd, self.state(t,False,"plugged_out"), active, t)
        self.assertEqual(ended["chargeNow"]["status"], "DISCONNECTED")
        reconnected = m.build(cmd, self.state(t), ended, t)
        self.assertFalse(reconnected["chargeNow"]["active"])
        self.assertEqual(reconnected["chargeNow"]["status"], "DISCONNECTED")
        fresh = m.build(self.command("new-pin-request",t), self.state(t), ended,t)
        self.assertTrue(fresh["chargeNow"]["active"])

    def test_stale_unknown_or_lost_state_never_rearms_old_request(self):
        cmd = self.command()
        for energy in (self.state(NOW-timedelta(minutes=8)),self.state(charge_state="unknown")):
            initial = m.build(cmd, energy, {}, NOW)
            self.assertEqual(initial["chargeNow"]["status"],"CONNECTION_UNVERIFIED")
            self.assertFalse(m.build(cmd,self.state(),initial,NOW)["chargeNow"]["active"])
        t=NOW+timedelta(minutes=3)
        self.assertFalse(m.build(cmd,self.state(t),{},t)["chargeNow"]["active"])

    def test_authenticated_archived_homey_disconnect_survives_missed_pi_snapshot(self):
        cmd=self.command()
        active=m.build(cmd,self.state(),{},NOW)
        t=NOW+timedelta(seconds=30)
        with tempfile.TemporaryDirectory() as d:
            db=Path(d)/"history.sqlite"
            event={"intent":{"schema":"EM2_POWER_INTENT_V0.2","generatedAt":t.isoformat(),
                   "policyProjection":{"executor":"HOMEY","plannerOwner":"PI",
                   "chargeNowEndedRequestId":"manual-1","chargeNowEndReason":"DISCONNECTED"}}}
            with sqlite3.connect(db) as con:
                con.execute("CREATE TABLE ev_control_events(ts_utc TEXT, raw_json TEXT)")
                con.execute("INSERT INTO ev_control_events VALUES (?,?)",(t.isoformat(),json.dumps(event)))
            self.assertIsNone(m.charge_now_terminal_evidence(self.command("other"),t,db))
            reason=m.charge_now_terminal_evidence(cmd,t,db)
            self.assertEqual(reason,"DISCONNECTED")
            # Latest Core snapshot is already connected again.
            ended=m.build(cmd,self.state(t),active,t,charge_now_terminal=reason)
            self.assertFalse(ended["chargeNow"]["active"])
            self.assertEqual(ended["chargeNow"]["status"],"DISCONNECTED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
