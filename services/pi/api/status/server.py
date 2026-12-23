import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from state_ingest import handle_state_ingest
from ev_control_ingest import handle_ev_control_ingest
from quooker_evidence_ingest import handle_quooker_evidence_ingest
from tesla_command_ingest import handle_tesla_command

HOST = "0.0.0.0"
PORT = 3100
START_TIME = time.time()

PV_FILE = "/home/jeroen/ems/data/pv-forecast.json"
WEATHER_FILE = "/home/jeroen/ems/data/weather-forecast.json"
QUATT_FILE = "/home/jeroen/ems/data/quatt-forecast.json"
WW_FILE = "/home/jeroen/ems/data/ww-plan.json"
DYNAMIC_PLAN_FILE = "/home/jeroen/ems/data/dynamic-shadow-plan.json"
CONTROL_POLICY_FILE = "/home/jeroen/ems/runtime/planner/control-authority.json"
EV_DEADLINE_STATE_FILE = "/home/jeroen/ems/data/ev-deadline-shadow-state.json"
TESLA_COMMAND_FILE = "/home/jeroen/ems/data/tesla-deadline-command.json"

STALE_AFTER_SECONDS = 25 * 60
SLOT_MINUTES = 15
CONTROL_POLICY_SCHEMA = "EMS_CONTROL_AUTHORITY_V1.0"
PI_PLAN_SCHEMA = "EMS_PI_DYNAMIC_SHADOW_PLAN_V0.3"
EV_MIN_A = 6
EV_MAX_A = 16
EV_DEADLINE_TELEMETRY_MAX_AGE_SECONDS = 420


def git_revision():
    try:
        return subprocess.check_output(
            ["git", "-C", "/home/jeroen/ems/repo/homey-energy-manual", "rev-parse", "--short", "HEAD"],
            text=True,
            timeout=3,
        ).strip()
    except Exception:
        return "unknown"


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def parse_utc_timestamp(value):
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def slot_bounds(slot):
    start = parse_utc_timestamp(slot.get("slot_start_utc"))
    if start is None:
        return None, None
    end = parse_utc_timestamp(slot.get("slot_end_utc"))
    if end is None:
        end = start + timedelta(minutes=SLOT_MINUTES)
    return start, end


def forecast_status(path, expected_schema):
    result = {"status": "missing", "age_seconds": None, "generated_at": None, "slot_count": None}
    if not os.path.exists(path):
        return result
    try:
        data = load_json(path)
    except Exception:
        result["status"] = "invalid"
        return result
    if data.get("schema") != expected_schema or data.get("mode") != "shadow" or data.get("control_writes") is not False:
        result["status"] = "invalid"
        return result
    generated_at = data.get("generated_at")
    generated_dt = parse_utc_timestamp(generated_at)
    slots = data.get("slots")
    if generated_dt is None or not isinstance(slots, list):
        result["status"] = "invalid"
        return result
    slot_count = len(slots)
    if data.get("slot_count") not in (None, slot_count) or slot_count != 96:
        result["status"] = "invalid"
        result["slot_count"] = slot_count
        return result
    age_seconds = max(0, int((datetime.now(timezone.utc) - generated_dt).total_seconds()))
    result.update({"generated_at": generated_at, "age_seconds": age_seconds, "slot_count": slot_count})
    result["status"] = "stale" if age_seconds > STALE_AFTER_SECONDS else "ok"
    return result


def ww_plan_status(path):
    result = forecast_status(path, "EMS_PI_WW_PLAN_V0.7.0")
    result["planned_kwh"] = None
    if result["status"] in ("ok", "stale"):
        try:
            data = load_json(path)
            result["planned_kwh"] = round(sum(float(slot.get("allocatedKWh") or 0) for slot in data.get("slots", [])), 3)
        except Exception:
            result["status"] = "invalid"
    return result


def ev_realtime_envelope(plan, current, ev_w, ww_w, deadline):
    """Expose a bounded realtime EV opportunity envelope without changing targets.

    The Pi remains strategy/authority owner. The envelope answers whether Homey
    may *in shadow* evaluate residual-PV EV modulation in the current slot. It
    is deliberately independent of whether the 15-minute planner selected an
    EV target: otherwise a forecast miss could never be recovered from live P1.

    WW remains reserved exactly as planned. Homey must use net P1 export after
    WW and may add back EV actual power only; WW power is never added back.
    Deadline-required slots remain owned by the canonical deadline target and
    are not realtime-opportunity slots.
    """
    reason = str(current.get("evAllocationReason") or "")
    tesla_plan = plan.get("tesla") or {}
    tesla_connected = tesla_plan.get("connectedNow") is True
    deadline_required = (
        current.get("evDeadlineRequired") is True
        or reason == "DEADLINE_REQUIRED"
    )

    deadline_active = deadline.get("valid") is True and deadline.get("active") is True
    deadline_max_a = deadline.get("maxA") if deadline_active else None
    try:
        deadline_max_a = int(round(float(deadline_max_a))) if deadline_max_a is not None else None
    except (TypeError, ValueError):
        deadline_max_a = None

    hard_max_a = EV_MAX_A

    # Realtime opportunity policy must not be gated by connectivity captured
    # at planner-build time. A car may arrive after the plan was built.
    # Pi decides policy; Homey executor uses live Easee charge-state as the
    # physical connectivity/safety gate before any EV action.
    policy_valid = not deadline_required
    block_reason = None

    if deadline_required:
        policy_valid = False
        block_reason = "DEADLINE_TARGET_OWNS_SLOT"

    if deadline_active:
        if deadline_max_a is None or not (EV_MIN_A <= deadline_max_a <= EV_MAX_A):
            policy_valid = False
            hard_max_a = 0
            block_reason = "INVALID_DEADLINE_MAX_A"
        else:
            hard_max_a = deadline_max_a

    planner_target_a = current.get("evPlanA")
    try:
        planner_target_a = int(round(float(planner_target_a))) if planner_target_a is not None else 0
    except (TypeError, ValueError):
        planner_target_a = 0

    return {
        "schema": "EMS_PI_EV_REALTIME_ENVELOPE_V0.4",
        "shadowOnly": False,
        "productionConsumerAllowed": True,
        "executionOwner": "HOMEY_BOUNDED_REALTIME_WITHIN_PI_ENVELOPE",
        "allowed": policy_valid,
        "mode": "PV_OPPORTUNITY" if policy_valid else "DISABLED",
        "min_A": EV_MIN_A if policy_valid else 0,
        "max_A": hard_max_a if policy_valid else 0,
        "plannerTarget_A": planner_target_a,
        "plannerTarget_W": ev_w,
        "plannerReason": reason or "PI_DYNAMIC_SLOT",
        "plannerSelectedOpportunity": (
            ev_w > 0
            and (
                (reason.startswith("DYNAMIC_PV_") and "OPPORTUNITY" in reason)
                or reason == "DYNAMIC_PV_PEAK_ABSORBER"
            )
        ),
        "policyBasis": "PI_POLICY_ALLOWS_REALTIME_PV_CAPTURE_INDEPENDENT_OF_SLOT_TARGET_AND_PLAN_BUILD_CONNECTIVITY",
        "planConnectedAtBuild": tesla_connected,
        "liveConnectivityOwner": "HOMEY_EASEE_CHARGE_STATE",
        "blockReason": block_reason,
        "wwReserved_W": ww_w,
        "wwMustRemainUnchanged": True,
        "deadlineActive": deadline_active,
        "deadlineMax_A": deadline_max_a,
        "deadlineRequiredSlot": deadline_required,
        "selfLoadCorrection": "P1_NET_EXPORT_PLUS_EV_ACTUAL_W",
        "wwSelfLoadCorrection": False,
        "requiresFreshP1": True,
        "requiresFreshEvActualPower": True,
        "phasePolicy": {
            "schema": "EMS_PI_EV_PHASE_POLICY_V0.1",
            "shadowOnly": True,
            "allowedModes": ["OFF", "1P", "3P"] if policy_valid else ["OFF"],
            "min_A": EV_MIN_A if policy_valid else 0,
            "max_A": hard_max_a if policy_valid else 0,
            "voltage_V": 230,
            "start1p_W": 1350,
            "nominalStartImportAllowance_W": 30,  # 6 A x 230 V = 1380 W
            "opportunityImportPolicy": "BOUNDED_1P_START_REALTIME_GUARDED",
            "stop1p_W": 1100,
            "enter3p_W": 4400,
            "leave3p_W": 3600,
            "minModeDwellSec": 120,
            "p1DecisionBasis": "TOTAL_NET_GRID_POWER_PLUS_ACTUAL_EV_COMMAND",
            "physicalPhaseOwner": "EASEE_EQUALIZER",
            "phaseCommand": None,
            "executionOwner": "HOMEY_BOUNDED_REALTIME_WITHIN_PI_ENVELOPE",
            "failClosed": True,
        },
        "failClosed": True,
    }



def ev_deadline_execution_contract(now):
    """Return Pi-owned deadline execution state for the Homey executor.

    This is an additive control-contract field. It does not itself write devices
    and does not change Homey authority until the prepared bridge is deployed.
    """
    state = load_json(EV_DEADLINE_STATE_FILE)
    generated = parse_utc_timestamp(state.get("generatedAt"))
    telemetry = parse_utc_timestamp(state.get("telemetryAt"))
    deadline = parse_utc_timestamp(state.get("deadlineAt"))
    latest = parse_utc_timestamp(state.get("latestStartAt"))
    active = state.get("active") is True
    status = str(state.get("status") or "UNKNOWN")
    remaining = state.get("remainingKWh")
    max_a = state.get("maxA")

    try:
        remaining = max(0.0, float(remaining))
    except (TypeError, ValueError):
        remaining = None
    try:
        max_a = int(round(float(max_a)))
    except (TypeError, ValueError):
        max_a = None

    valid = (
        state.get("schema") == "EMS_PI_EV_DEADLINE_SHADOW_STATE_V0.2"
        and state.get("readOnly") is True
        and state.get("controlWrites") is False
        and generated is not None
        and telemetry is not None
        and 0 <= (now - telemetry).total_seconds() <= EV_DEADLINE_TELEMETRY_MAX_AGE_SECONDS
        and remaining is not None
        and (not active or (
            deadline is not None
            and latest is not None
            and max_a is not None
            and EV_MIN_A <= max_a <= EV_MAX_A
            and status in ("TRACKING", "GOAL_COMPLETE", "EXPIRED")
        ))
    )
    if not valid:
        return {
            "schema": "EMS_PI_EV_DEADLINE_EXECUTION_V0.1",
            "authority": "PI",
            "valid": False,
            "active": False,
            "status": "FAIL_CLOSED",
            "requestId": state.get("requestId"),
            "generatedAt": state.get("generatedAt"),
            "telemetryAt": state.get("telemetryAt"),
            "deadlineAt": None,
            "remainingKWh": None,
            "latestStartAt": None,
            "maxA": None,
        }

    return {
        "schema": "EMS_PI_EV_DEADLINE_EXECUTION_V0.1",
        "authority": "PI",
        "valid": True,
        "active": active and status == "TRACKING" and remaining > 0,
        "status": status,
        "requestId": state.get("requestId"),
        "generatedAt": state.get("generatedAt"),
        "telemetryAt": state.get("telemetryAt"),
        "deadlineAt": state.get("deadlineAt"),
        "remainingKWh": round(remaining, 6),
        "latestStartAt": state.get("latestStartAt"),
        "maxA": max_a,
    }


def ev_charge_now_execution_contract(now):
    """Only the current authenticated request and its matching derived state authorize 14 A."""
    try:
        command = load_json(TESLA_COMMAND_FILE)
    except (OSError, ValueError):
        return None
    if not isinstance(command, dict) or command.get("chargeNow") is not True:
        return None
    out = {"schema": "EMS_PI_EV_CHARGE_NOW_V0.1", "authority": "PI",
           "requestId": command.get("requestId"), "valid": False, "active": False,
           "status": "UNVERIFIED", "maxA": 14}
    if (command.get("schema") != 2 or not out["requestId"] or command.get("active") is not False
            or command.get("maxA") != 14 or command.get("deadline") != ""
            or command.get("goalKWh") != 0 or command.get("currentSoc") is not None
            or command.get("targetSoc") is not None):
        return out
    try:
        state = load_json(EV_DEADLINE_STATE_FILE)
        manual = state.get("chargeNow") or {}
    except (OSError, ValueError, AttributeError):
        return out
    if (state.get("schema") != "EMS_PI_EV_DEADLINE_SHADOW_STATE_V0.2"
            or state.get("readOnly") is not True or state.get("controlWrites") is not False
            or state.get("active") is not False or state.get("requestId") != out["requestId"]
            or manual.get("requestId") != out["requestId"] or manual.get("maxA") != 14):
        return out
    if manual.get("status") in ("DISCONNECTED", "CONNECTION_UNVERIFIED", "INVALID_COMMAND") and manual.get("active") is False:
        out.update(valid=True, status=manual["status"])
        return out
    generated = parse_utc_timestamp(state.get("generatedAt"))
    sample = parse_utc_timestamp(manual.get("connectionSampleAt"))
    if (manual.get("status") == "ACTIVE" and manual.get("active") is True
            and generated and 0 <= (now - generated).total_seconds() <= 120
            and sample and 0 <= (now - sample).total_seconds() <= EV_DEADLINE_TELEMETRY_MAX_AGE_SECONDS):
        out.update(valid=True, active=True, status="ACTIVE")
    return out


def _suppress_ev_for_manual(command, manual):
    """Suppress planner EV target while an active or unverified manual command is pending."""
    command["chargeNow"] = manual
    if manual["active"] or not manual["valid"]:
        command["targets"]["ev"] = {"target_W": 0, "target_A": 0, "reason": "CHARGE_NOW_OWNS_EV"}
        command["realtime"]["ev"] = {
            "schema": "EMS_PI_EV_REALTIME_ENVELOPE_V0.4", "shadowOnly": False,
            "productionConsumerAllowed": False, "allowed": False, "mode": "DISABLED",
            "min_A": 0, "max_A": 0, "deadlineActive": False, "deadlineRequiredSlot": False,
            "blockReason": "CHARGE_NOW_OWNS_EV", "failClosed": True,
        }
    return command


def _planner_control_command(now, policy, deadline):
    """Build the existing planner command without changing healthy-plan semantics."""
    plan = load_json(DYNAMIC_PLAN_FILE)

    if plan.get("schema") != PI_PLAN_SCHEMA:
        raise ValueError("PLAN_SCHEMA_MISMATCH")
    if plan.get("plannerOwner") != "PI" or plan.get("readOnly") is not True or plan.get("control_writes") is not False:
        raise ValueError("PLAN_OWNERSHIP_BOUNDARY")
    contract = plan.get("contract") or {}
    if contract.get("mode") != "FIXED" or contract.get("id") != "ENGIE_3Y_2026_2029" or contract.get("dynamicPricingUsedForProduction") is not False:
        raise ValueError("PLAN_CONTRACT_MISMATCH")
    freshness = plan.get("inputFreshness") or {}
    if freshness.get("status") != "PASS" or freshness.get("failClosed") is not True:
        raise ValueError("PLAN_INPUT_FRESHNESS")

    valid_until = parse_utc_timestamp(plan.get("validUntil"))
    if valid_until is None or valid_until <= now:
        raise ValueError("PLAN_STALE")

    current = None
    current_start = None
    current_end = None
    for slot in plan.get("slots") or []:
        start, end = slot_bounds(slot)
        if start is not None and end is not None and start <= now < end:
            current = slot
            current_start = start
            current_end = end
            break
    if current is None:
        raise ValueError("NO_CURRENT_SLOT")

    command_valid_until = min(valid_until, current_end)
    ev_w = max(0, int(round(float(current.get("evPlanW") or 0))))
    ww_w = max(0, int(round(float(current.get("wwPlanW") or 0))))
    # A cached deadline-required slot must never resurrect a superseded/cancelled
    # deadline after a manual session ends. Other loads and PV slots are unchanged.
    stale_deadline_slot = (current.get("evDeadlineRequired") is True
                           or current.get("evAllocationReason") == "DEADLINE_REQUIRED") and not (
                               deadline.get("valid") is True and deadline.get("active") is True)
    if stale_deadline_slot:
        ev_w = 0
    quooker_mode = str(current.get("quookerMode") or "OFF").upper()
    if quooker_mode not in {"OPPORTUNITY", "FORCED_ON", "OFF"}:
        quooker_mode = "OFF"
    quooker_power_w = max(0, int(round(float(current.get("quookerModeledPowerW") or 1580))))
    quooker_start_export_w = max(0, int(round(float(current.get("quookerOpportunityStartExportW") or 1250))))
    quooker_stop_import_w = max(0, int(round(float(current.get("quookerOpportunityStopImportW") or 600))))
    return {
        "schema": "EMS_PI_CONTROL_COMMAND_V0.1",
        "executionMode": "PLANNER",
        "planner": {"valid": True, "reason": None},
        "status": "READY",
        "readyForCutover": True,
        "generatedAt": now.isoformat().replace("+00:00", "Z"),
        "validUntil": command_valid_until.isoformat().replace("+00:00", "Z"),
        "plannerOwner": "PI",
        "plannerSchema": plan.get("schema"),
        "plannerGeneratedAt": plan.get("generated_at"),
        "executor": "HOMEY",
        "contract": {"mode": "FIXED", "id": "ENGIE_3Y_2026_2029"},
        "slot": {
            "start": current_start.isoformat().replace("+00:00", "Z"),
            "end": current_end.isoformat().replace("+00:00", "Z")
        },
        "targets": {
            "ev": {
                "target_W": ev_w,
                "target_A": 0 if stale_deadline_slot else current.get("evPlanA"),
                "reason": "DEADLINE_SLOT_WITHOUT_CURRENT_AUTHORITY" if stale_deadline_slot else (current.get("evAllocationReason") or "PI_DYNAMIC_SLOT")
            },
            "ww": {
                "target_W": ww_w,
                "target_on": ww_w > 0,
                "reason": current.get("wwAllocationReason") or current.get("wwReason") or "PI_DYNAMIC_SLOT"
            },
            "quooker": {
                "mode": quooker_mode,
                "target_on": quooker_mode == "FORCED_ON",
                "opportunity_allowed": quooker_mode == "OPPORTUNITY",
                "modeled_power_W": quooker_power_w,
                "start_export_W": quooker_start_export_w,
                "stop_import_W": quooker_stop_import_w,
                "reason": "TIME_ENVELOPE_" + quooker_mode
            },
            "battery": {"target_W": 0}
        },
        "realtime": {
            "ev": ev_realtime_envelope(plan, current, ev_w, ww_w, deadline)
        },
        "deadline": deadline,
        "authority": {
            "enforcedBy": "HOMEY_SELECTOR",
            "piPolicyPlannerOwner": policy.get("plannerOwner"),
            "piPolicyCutoverState": policy.get("cutoverState")
        },
        "safety": {
            "failClosed": True,
            "stalePlanRejected": True,
            "plannerDoesNotWriteDevices": True,
            "singleAuthorityGate": "EM2_Planner_Authority"
        }
    }


def _deadline_only_control_command(now, policy, deadline, planner_reason):
    """Serve a fresh, Pi-authorized deadline when only the PV planner is unhealthy.

    This is a control-command fallback, not a second executor. Every non-EV
    target and realtime PV permission remains fail-closed.
    """
    deadline_at = parse_utc_timestamp(deadline.get("deadlineAt"))
    latest_start = parse_utc_timestamp(deadline.get("latestStartAt"))
    try:
        max_a = int(deadline.get("maxA"))
        remaining = float(deadline.get("remainingKWh"))
    except (TypeError, ValueError):
        raise ValueError("DEADLINE_ONLY_INVALID_DATA")

    if not (
        deadline.get("schema") == "EMS_PI_EV_DEADLINE_EXECUTION_V0.1"
        and deadline.get("authority") == "PI"
        and deadline.get("valid") is True
        and deadline.get("active") is True
        and deadline.get("status") == "TRACKING"
        and deadline_at is not None
        and deadline_at > now
        and latest_start is not None
        and EV_MIN_A <= max_a <= EV_MAX_A
        and remaining > 0
    ):
        raise ValueError("DEADLINE_ONLY_NOT_ELIGIBLE")

    valid_until = min(now + timedelta(seconds=90), deadline_at)
    return _isolated_ev_command(now, policy, deadline, planner_reason, valid_until,
                                "DEADLINE_ONLY", max_a)


def _isolated_ev_command(now, policy, deadline, planner_reason, valid_until, mode, max_a):
    iso = lambda t: t.isoformat().replace("+00:00", "Z")
    return {
        "schema": "EMS_PI_CONTROL_COMMAND_V0.1",
        "executionMode": mode,
        "planner": {"valid": False, "reason": planner_reason},
        "status": "READY",
        "readyForCutover": True,
        "generatedAt": iso(now),
        "validUntil": iso(valid_until),
        "plannerOwner": "PI",
        "plannerSchema": None,
        "plannerGeneratedAt": None,
        "executor": "HOMEY",
        "contract": {"mode": "FIXED", "id": "ENGIE_3Y_2026_2029"},
        "slot": None,
        "targets": {
            "ev": {"target_W": 0, "target_A": 0, "reason": mode + "_NO_PV_PLAN"},
            "ww": {"target_W": 0, "target_on": None, "reason": "PLANNER_UNAVAILABLE_HOLD"},
            "quooker": {
                "mode": "OFF", "target_on": False, "opportunity_allowed": False,
                "modeled_power_W": 1580, "start_export_W": 1250,
                "stop_import_W": 600, "reason": "PLANNER_UNAVAILABLE"
            },
            "battery": {"target_W": 0}
        },
        "realtime": {
            "ev": {
                "schema": "EMS_PI_EV_REALTIME_ENVELOPE_V0.4",
                "shadowOnly": False,
                "productionConsumerAllowed": False,
                "allowed": False,
                "mode": "DISABLED",
                "min_A": 0,
                "max_A": 0,
                "deadlineActive": True,
                "deadlineMax_A": max_a,
                "deadlineRequiredSlot": True,
                "blockReason": "PLANNER_UNAVAILABLE_" + mode,
                "failClosed": True,
            }
        },
        "deadline": deadline,
        "authority": {
            "enforcedBy": "HOMEY_SELECTOR",
            "piPolicyPlannerOwner": policy.get("plannerOwner"),
            "piPolicyCutoverState": policy.get("cutoverState"),
        },
        "safety": {
            "failClosed": True,
            "stalePlanRejected": True,
            "plannerDoesNotWriteDevices": True,
            "singleAuthorityGate": "EM2_Planner_Authority"
        }
    }


def current_control_command():
    """One control endpoint, independently validated planner and EV deadline.

    A planner failure can only yield an executable EV intent when the Pi's
    current deadline state is valid, active and unexpired. Global authority
    and contract policy remain unconditional fail-closed gates.
    """
    now = datetime.now(timezone.utc)
    policy = load_json(CONTROL_POLICY_FILE)
    if policy.get("schema") != CONTROL_POLICY_SCHEMA:
        raise ValueError("CONTROL_POLICY_SCHEMA")
    if policy.get("executor") != "HOMEY":
        raise ValueError("CONTROL_EXECUTOR_MISMATCH")
    if policy.get("executionEnabled") is not True:
        raise ValueError("CONTROL_EXECUTION_DISABLED")
    if policy.get("contractMode") != "FIXED" or policy.get("contractId") != "ENGIE_3Y_2026_2029":
        raise ValueError("CONTROL_POLICY_CONTRACT_MISMATCH")

    deadline = ev_deadline_execution_contract(now)
    manual = ev_charge_now_execution_contract(now)
    if manual is not None:
        # A newer manual request supersedes even a previously derived deadline.
        deadline = dict(deadline, active=False, valid=False, status="SUPERSEDED_BY_CHARGE_NOW")
    try:
        command = _planner_control_command(now, policy, deadline)
        return _suppress_ev_for_manual(command, manual) if manual is not None else command
    except (ValueError, TypeError, AttributeError, OSError) as planner_error:
        # Do not let a stale/missing/corrupt PV plan veto a valid deadline.
        # Never turn global authority failures into this fallback.
        if manual is not None and manual["valid"] and manual["active"]:
            command = _isolated_ev_command(now, policy, deadline, str(planner_error),
                                            now + timedelta(seconds=90), "CHARGE_NOW_ONLY", 14)
            return _suppress_ev_for_manual(command, manual)
        if deadline.get("valid") is not True or deadline.get("active") is not True:
            raise
        return _deadline_only_control_command(
            now, policy, deadline, str(planner_error)
        )


def control_health_snapshot():
    """Report planner health independently of command availability.

    A usable EV deadline can keep /control/current READY while PV planning is
    degraded. Keep the existing control_endpoint_status contract unchanged.
    """
    try:
        control = current_control_command()
    except Exception as exc:
        return {
            "control_endpoint_status": f"blocked:{exc}",
            "control_valid_until": None,
            "control_execution_mode": None,
            "control_planner_status": "blocked",
            "control_planner_reason": str(exc),
            "control_deadline_active": False,
            "control_deadline_valid": False,
        }

    mode = control.get("executionMode") or "PLANNER"
    planner = control.get("planner") or {}
    planner_valid = planner.get("valid") is True if planner else mode == "PLANNER"
    deadline = control.get("deadline") or {}
    return {
        "control_endpoint_status": "ready",
        "control_valid_until": control.get("validUntil"),
        "control_execution_mode": mode,
        "control_planner_status": "ready" if planner_valid else "degraded",
        "control_planner_reason": planner.get("reason"),
        "control_deadline_active": deadline.get("active") is True,
        "control_deadline_valid": deadline.get("valid") is True,
    }


def send_json(handler, status, payload):
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path == "/commands/tesla":
            handle_tesla_command(self, send_json)
            return
        if self.path == "/state/energy":
            handle_state_ingest(self, send_json)
            return
        if self.path == "/state/ev-control":
            handle_ev_control_ingest(self, send_json)
            return
        if self.path == "/state/quooker":
            handle_quooker_evidence_ingest(self, send_json)
            return
        send_json(self, 404, {"status": "REJECTED", "reason": "NOT_FOUND", "stateWritten": False})

    def do_GET(self):
        if self.path == "/control/current":
            try:
                send_json(self, 200, current_control_command())
            except Exception as exc:
                send_json(self, 503, {
                    "schema": "EMS_PI_CONTROL_COMMAND_V0.1",
                    "status": "FAIL_CLOSED",
                    "readyForCutover": False,
                    "reason": str(exc),
                    "plannerOwner": "PI",
                    "targets": {"ev": {"target_W": 0}, "ww": {"target_on": False}, "quooker": {"mode": "OFF", "target_on": False, "opportunity_allowed": False}, "battery": {"target_W": 0}},
                    "realtime": {
                        "ev": {
                            "schema": "EMS_PI_EV_REALTIME_ENVELOPE_V0.4",
                            "shadowOnly": False,
                            "productionConsumerAllowed": False,
                            "allowed": False,
                            "mode": "DISABLED",
                            "min_A": 0,
                            "max_A": 0,
                            "phasePolicy": {
                                "schema": "EMS_PI_EV_PHASE_POLICY_V0.1",
                                "shadowOnly": True,
                                "allowedModes": ["OFF"],
                                "min_A": 0,
                                "max_A": 0,
                                "physicalPhaseOwner": "EASEE_EQUALIZER",
                                "failClosed": True,
                            },
                            "failClosed": True,
                        }
                    }
                })
            return

        if self.path != "/health":
            self.send_response(404)
            self.end_headers()
            return

        pv = forecast_status(PV_FILE, "EMS_PI_PV_FORECAST_V0.2")
        weather = forecast_status(WEATHER_FILE, "EMS_PI_WEATHER_FORECAST_V0.2")
        quatt = forecast_status(QUATT_FILE, "EMS_PI_QUATT_FORECAST_V0.2")
        ww = ww_plan_status(WW_FILE)
        overall_status = "ok" if all(x["status"] == "ok" for x in (pv, weather, quatt, ww)) else "degraded"
        control_health = control_health_snapshot()

        send_json(self, 200, {
            "status": overall_status,
            "service": "ems-status-api",
            "mode": "pi-planner-command",
            "control_writes": False,
            "git_revision": git_revision(),
            "uptime_seconds": int(time.time() - START_TIME),
            "pv_forecast_status": pv["status"],
            "pv_forecast_age_seconds": pv["age_seconds"],
            "pv_forecast_generated_at": pv["generated_at"],
            "pv_forecast_slot_count": pv["slot_count"],
            "weather_forecast_status": weather["status"],
            "weather_forecast_age_seconds": weather["age_seconds"],
            "weather_forecast_generated_at": weather["generated_at"],
            "weather_forecast_slot_count": weather["slot_count"],
            "quatt_forecast_status": quatt["status"],
            "quatt_forecast_age_seconds": quatt["age_seconds"],
            "quatt_forecast_generated_at": quatt["generated_at"],
            "quatt_forecast_slot_count": quatt["slot_count"],
            "ww_plan_status": ww["status"],
            "ww_plan_age_seconds": ww["age_seconds"],
            "ww_plan_generated_at": ww["generated_at"],
            "ww_plan_slot_count": ww["slot_count"],
            "ww_planned_kwh": ww["planned_kwh"],
            "control_authority_gate": "HOMEY_SELECTOR",
            **control_health
        })

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    HTTPServer((HOST, PORT), Handler).serve_forever()
