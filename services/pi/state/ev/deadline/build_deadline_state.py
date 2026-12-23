#!/usr/bin/env python3
"""Build read-only Pi shadow state for Tesla deadline ownership migration.

Realtime deadline progress is derived from canonical Homey Core measured power.
The Easee cumulative meter is deliberately only a session checkpoint: observed
runtime behaviour shows that it can remain unchanged while charging and jump
only after the session stops. This component performs no Homey calls, device
writes or control writes.
"""

import json
import fcntl
import os
import tempfile
import math
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

COMMAND_FILE = Path("/home/jeroen/ems/data/tesla-deadline-command.json")
ENERGY_STATE_FILE = Path("/home/jeroen/ems/data/energy-state-v2.json")
STATE_FILE = Path("/home/jeroen/ems/data/ev-deadline-shadow-state.json")
HISTORY_DB = Path("/home/jeroen/ems/data/ems-history.sqlite")
TZ = ZoneInfo("Europe/Amsterdam")
EV_W_PER_A = 690
MIN_A = 6
MAX_A = 16
MAX_INTEGRATION_GAP_S = 420
MIN_CHARGE_POWER_W = 100
# Charging needs time to start and can run just below nominal power. Without a
# margin, deadlines were missed by a few minutes of charging.
LATEST_START_MARGIN_S = 15 * 60


def load(path, default=None):
    try:
        return json.loads(path.read_text())
    except Exception:
        return {} if default is None else default


def parse_deadline_local(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def parse_utc(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def finite_number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def previous_for_request(previous, request_id):
    return previous if previous.get("requestId") == request_id else {}


def charge_now_terminal_evidence(command, now, history_db=HISTORY_DB):
    """Existing authenticated executor evidence may only terminate, never arm.
    Preserve a disconnect seen between slower Core snapshots. No new writer.
    """
    request_at = parse_utc(command.get("requestedAt"))
    if request_at is None:
        return "CONNECTION_UNVERIFIED"
    try:
        with closing(sqlite3.connect(history_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            row = db.execute("""
                SELECT ts_utc, raw_json FROM ev_control_events
                WHERE ts_utc >= ? AND json_valid(raw_json)
                  AND json_extract(raw_json, '$.intent.schema') = 'EM2_POWER_INTENT_V0.2'
                  AND json_extract(raw_json, '$.intent.policyProjection.executor') = 'HOMEY'
                  AND json_extract(raw_json, '$.intent.policyProjection.plannerOwner') = 'PI'
                  AND json_extract(raw_json, '$.intent.policyProjection.chargeNowEndedRequestId') = ?
                  AND json_extract(raw_json, '$.intent.policyProjection.chargeNowEndReason')
                      IN ('DISCONNECTED', 'CONNECTION_UNVERIFIED')
                ORDER BY ts_utc DESC LIMIT 1
            """, (request_at.strftime("%Y-%m-%dT%H:%M:%S"), command.get("requestId"))).fetchone()
        if row:
            observed = parse_utc(row[0])
            event = json.loads(row[1])["intent"]
            generated = parse_utc(event.get("generatedAt"))
            if observed and generated and request_at <= generated <= observed <= now:
                return event["policyProjection"]["chargeNowEndReason"]
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return "CONNECTION_UNVERIFIED"
    return None


def charge_now_state(command, energy_state, previous, now, terminal=None):
    """Single-request lifecycle: terminal states cannot reactivate on reconnect.

    Only explicit connection evidence is used; zero power or a charging pause
    is not a disconnect. The Homey bridge additionally interlocks against live
    charger observations between Pi snapshots.
    """
    prior = previous.get("chargeNow") or {}
    sample = parse_utc((energy_state.get("meta") or {}).get("source_sample_at"))
    request_at = parse_utc(command.get("requestedAt"))
    tesla = energy_state.get("tesla") or {}
    state = str(tesla.get("charge_state") or "").lower()
    result = {"requestId": command.get("requestId"), "active": False, "status": "INVALID_COMMAND",
              "maxA": 14, "connectionSampleAt": sample.isoformat() if sample else None}
    if (command.get("schema") != 2 or not command.get("requestId")
            or command.get("active") is not False or command.get("maxA") != 14
            or command.get("deadline") != "" or command.get("goalKWh") != 0
            or command.get("currentSoc") is not None or command.get("targetSoc") is not None
            or request_at is None or request_at > now):
        return result
    # A previous terminal result is durable; the same PIN request cannot be reused.
    if prior.get("requestId") == result["requestId"] and prior.get("status") in (
            "DISCONNECTED", "CONNECTION_UNVERIFIED", "INVALID_COMMAND"):
        return dict(prior)
    if terminal in ("DISCONNECTED", "CONNECTION_UNVERIFIED"):
        result["status"] = terminal
    elif prior.get("requestId") != result["requestId"] and (now - request_at).total_seconds() > 120:
        # A lost lifecycle state is not permission to re-arm an old request.
        result["status"] = "CONNECTION_UNVERIFIED"
    elif sample is None or not 0 <= (now - sample).total_seconds() <= MAX_INTEGRATION_GAP_S:
        result["status"] = "CONNECTION_UNVERIFIED"
    elif state in ("plugged_out", "unplugged", "disconnected") or tesla.get("connected") is False:
        result["status"] = "DISCONNECTED"
    elif state in ("plugged_in", "plugged_in_paused", "plugged_in_charging") and tesla.get("connected") is True:
        result.update(active=True, status="ACTIVE")
    else:
        result["status"] = "CONNECTION_UNVERIFIED"
    return result


def build(command, energy_state, previous, now_utc=None, charge_now_terminal=None):
    now_utc = now_utc or datetime.now(timezone.utc)
    tesla = energy_state.get("tesla") or {}
    meta = energy_state.get("meta") or {}
    request_id = command.get("requestId")
    same = previous_for_request(previous, request_id)

    meter = finite_number(tesla.get("meter_kwh"))
    power_w = finite_number(tesla.get("power_w"))
    telemetry_at = parse_utc(meta.get("generated_at"))
    charging = tesla.get("charging") is True

    out = {
        "schema": "EMS_PI_EV_DEADLINE_SHADOW_STATE_V0.2",
        "generatedAt": now_utc.isoformat().replace("+00:00", "Z"),
        "mode": "PURE_SHADOW",
        "readOnly": True,
        "controlWrites": False,
        "authority": "HOMEY_CURRENT_PI_SHADOW",
        "requestId": request_id,
        "requestedAt": command.get("requestedAt"),
        "active": command.get("active") is True,
        "deadlineCommandLocal": command.get("deadline"),
        "deadlineAt": None,
        "currentSocCommandOnly": command.get("currentSoc"),
        "targetSocCommandOnly": command.get("targetSoc"),
        "calibrationKWhPerPercent": command.get("calibrationKWhPerPercent"),
        "goalKWh": finite_number(command.get("goalKWh")),
        "maxA": finite_number(command.get("maxA")),
        "charging": charging,
        "powerW": power_w,
        "telemetryAt": telemetry_at.isoformat().replace("+00:00", "Z") if telemetry_at else None,
        "lastTelemetryAt": same.get("lastTelemetryAt"),
        "lastPowerW": finite_number(same.get("lastPowerW")),
        "meterKWh": meter,
        "baselineMeterKWh": same.get("baselineMeterKWh"),
        "baselineCapturedAt": same.get("baselineCapturedAt"),
        "lastMeterCheckpointKWh": same.get("lastMeterCheckpointKWh"),
        "lastMeterCheckpointObservedAt": same.get("lastMeterCheckpointObservedAt"),
        "meterDeliveredKWh": same.get("meterDeliveredKWh"),
        "deliveredKWh": finite_number(same.get("deliveredKWh")) or 0.0,
        "remainingKWh": same.get("remainingKWh"),
        "latestStartAt": same.get("latestStartAt"),
        "status": "INIT",
        "diagnostics": [],
    }

    if not request_id:
        out["status"] = "INVALID_COMMAND"
        out["diagnostics"].append("REQUEST_ID_MISSING")
        return out
    # Manual charging is separate from the deadline lifecycle: all legacy
    # deadline consumers see INACTIVE (no fictitious deadline or energy target).
    if command.get("chargeNow") is True:
        out["chargeNow"] = charge_now_state(command, energy_state, same, now_utc, charge_now_terminal)
        out["active"] = False
        out["status"] = "INACTIVE"
        out["remainingKWh"] = 0.0
        out["latestStartAt"] = None
        return out
    # Cancellation has no deadline/SoC; do not misclassify it as invalid.
    if not out["active"]:
        out["status"] = "INACTIVE"
        out["remainingKWh"] = 0.0
        out["latestStartAt"] = None
        return out

    deadline = parse_deadline_local(command.get("deadline"))
    if deadline:
        out["deadlineAt"] = deadline.isoformat().replace("+00:00", "Z")
    else:
        out["status"] = "INVALID_DEADLINE"
        out["diagnostics"].append("DEADLINE_PARSE_FAILED")
        return out
    if out["goalKWh"] is None or out["goalKWh"] < 0:
        out["status"] = "INVALID_COMMAND"
        out["diagnostics"].append("GOAL_KWH_INVALID")
        return out
    if out["maxA"] is None or out["maxA"] < MIN_A or out["maxA"] > MAX_A:
        out["status"] = "INVALID_COMMAND"
        out["diagnostics"].append("MAX_A_INVALID")
        return out

    baseline = finite_number(out["baselineMeterKWh"])
    if baseline is None and meter is not None:
        baseline = meter
        out["baselineMeterKWh"] = round(baseline, 6)
        out["baselineCapturedAt"] = out["generatedAt"]
        out["lastMeterCheckpointKWh"] = round(meter, 6)
        out["lastMeterCheckpointObservedAt"] = out["telemetryAt"] or out["generatedAt"]

    # Realtime progress: integrate the PREVIOUS measured power over the bounded
    # interval to the current canonical telemetry timestamp. The 420 s bound matches\n    # the intentional 5-minute canonical Homey Core cadence with 2 minutes of\n    # transport/scheduling margin. This avoids using
    # the new sample retroactively and never integrates across long/stale gaps.
    delivered = finite_number(out["deliveredKWh"]) or 0.0
    previous_at = parse_utc(same.get("lastTelemetryAt"))
    previous_power = finite_number(same.get("lastPowerW"))
    if telemetry_at and previous_at:
        dt_s = (telemetry_at - previous_at).total_seconds()
        if dt_s < 0:
            out["diagnostics"].append("TELEMETRY_TIME_MOVED_BACKWARDS")
        elif dt_s == 0:
            pass
        elif dt_s > MAX_INTEGRATION_GAP_S:
            out["diagnostics"].append("TELEMETRY_GAP_NOT_INTEGRATED")
        elif same.get("charging") is True and previous_power is not None and previous_power >= MIN_CHARGE_POWER_W:
            delivered += previous_power * dt_s / 3_600_000.0
    elif same and telemetry_at and not previous_at:
        out["diagnostics"].append("PREVIOUS_TELEMETRY_TIMESTAMP_MISSING")

    out["deliveredKWh"] = round(max(0.0, delivered), 6)

    # Easee meter is checkpoint-only. An unchanged value has no effect. A new
    # value is recorded for validation, never used to pull realtime progress
    # backwards or added to the power integral (which would double count).
    if baseline is not None and meter is not None:
        if meter + 1e-6 < baseline:
            out["diagnostics"].append("METER_RESET_SUSPECTED_IGNORED_FOR_REALTIME_PROGRESS")
        else:
            meter_delivered = max(0.0, meter - baseline)
            out["meterDeliveredKWh"] = round(meter_delivered, 6)
            prior_checkpoint = finite_number(same.get("lastMeterCheckpointKWh"))
            if prior_checkpoint is None or abs(meter - prior_checkpoint) > 1e-6:
                out["lastMeterCheckpointKWh"] = round(meter, 6)
                out["lastMeterCheckpointObservedAt"] = out["telemetryAt"] or out["generatedAt"]
                if charging:
                    out["diagnostics"].append("METER_CHANGED_DURING_ACTIVE_CHARGE")
                else:
                    out["diagnostics"].append("SESSION_END_METER_CHECKPOINT_OBSERVED")

    # Persist the canonical sample for the next invocation.
    if telemetry_at:
        out["lastTelemetryAt"] = out["telemetryAt"]
        out["lastPowerW"] = power_w

    remaining = max(0.0, out["goalKWh"] - out["deliveredKWh"])
    out["remainingKWh"] = round(remaining, 6)

    max_kw = out["maxA"] * EV_W_PER_A / 1000
    hours_needed = remaining / max_kw if max_kw > 0 else None
    if hours_needed is None:
        out["status"] = "FAIL_CLOSED"
        return out

    latest = deadline.timestamp() - hours_needed * 3600 - LATEST_START_MARGIN_S
    out["latestStartAt"] = datetime.fromtimestamp(latest, timezone.utc).isoformat().replace("+00:00", "Z")

    if remaining <= 1e-9:
        out["status"] = "GOAL_COMPLETE"
    elif deadline <= now_utc:
        out["status"] = "EXPIRED"
    elif telemetry_at is None:
        out["status"] = "WAITING_FOR_CANONICAL_TELEMETRY"
    else:
        out["status"] = "TRACKING"
    return out


def main():
    # The live command API and systemd watcher/timer must serialize derivation.
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    lock_file = STATE_FILE.parent / ".ev-deadline-state.lock"
    with open(lock_file, "a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        command = load(COMMAND_FILE, {})
        energy_state = load(ENERGY_STATE_FILE, {})
        previous = load(STATE_FILE, {})
        now = datetime.now(timezone.utc)
        terminal = charge_now_terminal_evidence(command, now) if command.get("chargeNow") is True else None
        payload = build(command, energy_state, previous, now, charge_now_terminal=terminal)
        fd, temp = tempfile.mkstemp(prefix=STATE_FILE.name + ".", suffix=".tmp",
                                    dir=STATE_FILE.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(payload, output, separators=(",", ":"))
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp, STATE_FILE)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
