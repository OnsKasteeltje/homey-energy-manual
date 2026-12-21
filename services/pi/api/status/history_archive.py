"""Local historical archive for accepted Homey Core state snapshots.

Runtime direction remains one-way for observed state:
Homey Core -> Pi status API -> local current state + local SQLite history.

This module performs no Homey calls, no GitHub calls and no device writes.
Archiving is intentionally idempotent on (timestamp, device, metric).
"""

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

HISTORY_DB = Path("/home/jeroen/ems/data/ems-history.sqlite")
DEFAULT_SOURCE_RESOLUTION_SECONDS = 300

POWER_DEVICES = {
    "grid_p1": {
        "source_device_id": "em2:p1",
        "name": "P1 Grid",
        "device_type": "grid_meter",
        "path": ("grid", "power_w"),
    },
    "pv_solaredge": {
        "source_device_id": "em2:solaredge",
        "name": "SolarEdge",
        "device_type": "pv_inverter",
        "path": ("pv", "solaredge_w"),
    },
    "pv_goodwe4200": {
        "source_device_id": "em2:goodwe4200",
        "name": "GoodWe 4200",
        "device_type": "pv_inverter",
        "path": ("pv", "goodwe_4200_w"),
    },
    "pv_goodwe2000": {
        "source_device_id": "em2:goodwe2000",
        "name": "GoodWe 2000",
        "device_type": "pv_inverter",
        "path": ("pv", "goodwe_2000_w"),
    },
    "tesla": {
        "source_device_id": "em2:tesla",
        "name": "Tesla charging",
        "device_type": "ev_charger",
        "path": ("tesla", "power_w"),
    },
    "boiler": {
        "source_device_id": "em2:boiler",
        "name": "Stiebel Eltron HSTP200",
        "device_type": "water_heater",
        "path": ("hot_water", "boiler_power_w"),
    },
    "quatt_cic": {
        "source_device_id": "em2:quatt",
        "name": "Quatt CIC",
        "device_type": "heatpump",
        "path": ("quatt", "power_w"),
    },
}

COUNTER_DEVICES = {
    "grid_p1": {
        "spec": POWER_DEVICES["grid_p1"],
        "metrics": {
            "energy_import_kwh": ("grid", "energy_import_kwh"),
            "energy_export_kwh": ("grid", "energy_export_kwh"),
            "gas_meter_m3": ("grid", "gas_meter_m3"),
        },
    },
    "pv_solaredge": {
        "spec": POWER_DEVICES["pv_solaredge"],
        "metrics": {
            "energy_produced_kwh": ("pv", "solaredge_energy_kwh"),
        },
    },
    "pv_goodwe4200": {
        "spec": POWER_DEVICES["pv_goodwe4200"],
        "metrics": {
            "energy_produced_kwh": ("pv", "goodwe_4200_energy_kwh"),
        },
    },
    "pv_goodwe2000": {
        "spec": POWER_DEVICES["pv_goodwe2000"],
        "metrics": {
            "energy_produced_kwh": ("pv", "goodwe_2000_energy_kwh"),
        },
    },
    "tesla": {
        "spec": POWER_DEVICES["tesla"],
        "metrics": {
            "energy_delivered_kwh": ("tesla", "meter_kwh"),
        },
    },
}

# Quatt CV request and burner are separate, observation-only signals.
# cv_requested is not proof of gas combustion; cv_flame may be unavailable.
QUATT_CV_METRICS = {
    "cv_requested": ("quatt", "cv_requested"),
    "cv_flame": ("quatt", "cv_flame"),
}

# Additional observation-only P1 phase evidence. Reuses canonical ingest and
# existing SQLite history; no extra Homey flow, no planner/control consumers.
P1_PHASE_METRICS = {
    "grid_l1_power_w": ("grid", "l1_w"),
    "grid_l2_power_w": ("grid", "l2_w"),
    "grid_l3_power_w": ("grid", "l3_w"),
}

STATE_DEVICES = {
    "washer": {
        "source_device_id": "em2:washer",
        "name": "Washing machine",
        "device_type": "appliance",
        "path": ("loads", "washer", "active"),
    },
    "dryer": {
        "source_device_id": "em2:dryer",
        "name": "Dryer",
        "device_type": "appliance",
        "path": ("loads", "dryer", "active"),
    },
}


EV_EVIDENCE_METRICS = {
    "ev_connected": ("boolean", None, ("tesla", "connected")),
    "ev_charging": ("boolean", None, ("tesla", "charging")),
    "ev_requested_a": ("number", "A", ("tesla", "requested_a")),
    "ev_offered_a": ("number", "A", ("tesla", "offered_a")),
    "ev_l1_a": ("number", "A", ("tesla", "l1_a")),
    "ev_l2_a": ("number", "A", ("tesla", "l2_a")),
    "ev_l3_a": ("number", "A", ("tesla", "l3_a")),
    "ev_deadline_active": ("boolean", None, ("tesla", "deadline_active")),
    "ev_deadline_max_a": ("number", "A", ("tesla", "deadline_max_a")),
    "ev_remaining_kwh": ("number", "kWh", ("tesla", "remaining_kwh")),
    "ev_charge_state": ("text", None, ("tesla", "charge_state")),
    "ev_need": ("text", None, ("tesla", "need")),
}

MANAGER_EVIDENCE_METRICS = {
    "manager_decision": ("text", None, ("manager", "decision")),
    "manager_reason": ("text", None, ("manager", "reason")),
    "manager_priority": ("text", None, ("manager", "priority")),
}

MANAGER_DEVICE = {
    "source_device_id": "em2:manager",
    "name": "EMS Manager",
    "device_type": "ems_manager",
}

PV_FRESHNESS_KEYS = {
    "pv_solaredge": "solarEdge",
    "pv_goodwe4200": "goodWe4200",
    "pv_goodwe2000": "goodWe2000",
}


def _value_at(payload, path):
    value = payload
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _gas_meter_observed_at(payload, push_at):
    """Use the gas capability's own update time, not the P1 power tick."""
    raw = _value_at(payload, ("grid", "gas_meter_sample_at"))
    if not isinstance(raw, str) or not raw:
        return None
    try:
        measured = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        pushed = datetime.fromisoformat(push_at.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if measured.tzinfo is None or pushed.tzinfo is None:
        return None
    if measured > pushed + timedelta(seconds=60):
        return None
    return measured.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _source_resolution(payload):
    value = (payload.get("meta") or {}).get("min_publish_interval_sec")
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_SOURCE_RESOLUTION_SECONDS
    if value <= 0 or value > 3600:
        return DEFAULT_SOURCE_RESOLUTION_SECONDS
    return value


def _ensure_metric(con, metric_key, value_type, unit=None):
    con.execute(
        """
        INSERT OR IGNORE INTO metrics
        (metric_key, unit, value_type, description)
        VALUES (?, ?, ?, ?)
        """,
        (metric_key, unit, value_type, "EMS analysis evidence"),
    )
    return con.execute(
        "SELECT id FROM metrics WHERE metric_key=?",
        (metric_key,),
    ).fetchone()[0]


def _ensure_device(con, device_key, spec):
    row = con.execute(
        "SELECT id FROM devices WHERE device_key=?",
        (device_key,),
    ).fetchone()
    if row:
        return row[0]

    con.execute(
        """
        INSERT INTO devices
        (source, source_device_id, device_key, name, device_type)
        VALUES ('homey_core_push', ?, ?, ?, ?)
        """,
        (
            spec["source_device_id"],
            device_key,
            spec["name"],
            spec["device_type"],
        ),
    )
    return con.execute(
        "SELECT id FROM devices WHERE device_key=?",
        (device_key,),
    ).fetchone()[0]


def _quality_for_power(payload, device_key):
    if device_key == "grid_p1":
        gate = _value_at(payload, ("balance", "control_gate", "grid_measurement_valid"))
        if gate is False:
            return None
        p1_fresh = _value_at(payload, ("balance", "source_timing", "p1Fresh"))
        return "observed" if p1_fresh is not False else "held"

    freshness_key = PV_FRESHNESS_KEYS.get(device_key)
    if freshness_key:
        fresh = _value_at(
            payload,
            ("balance", "source_timing", "freshness", freshness_key, "fresh"),
        )
        return "observed" if fresh is not False else "held"

    return "observed"


def archive_state_history(payload, db_path=HISTORY_DB):
    """Archive one already-validated Homey state snapshot in local SQLite.

    Duplicate source samples are ignored by the measurements uniqueness
    constraint, which also makes same-revision heartbeat pushes harmless.
    """
    meta = payload.get("meta") or {}
    ts = meta.get("source_sample_at")
    if not isinstance(ts, str) or not ts:
        raise ValueError("HISTORY_SOURCE_SAMPLE_AT_MISSING")

    resolution = _source_resolution(payload)
    con = sqlite3.connect(str(db_path), timeout=2.0)
    con.execute("PRAGMA busy_timeout=2000")

    try:
        power_metric = con.execute(
            "SELECT id FROM metrics WHERE metric_key='electrical_power_w'"
        ).fetchone()
        if not power_metric:
            raise RuntimeError("Metric electrical_power_w not found")
        power_metric_id = power_metric[0]

        con.execute(
            """
            INSERT OR IGNORE INTO metrics
            (metric_key, unit, value_type, description)
            VALUES ('active', NULL, 'boolean', 'Device active state')
            """
        )
        active_metric_id = con.execute(
            "SELECT id FROM metrics WHERE metric_key='active'"
        ).fetchone()[0]

        counter_metric_ids = {}
        for metric_key, unit, description in (
            ("energy_import_kwh", "kWh", "Cumulative lifetime grid import"),
            ("energy_export_kwh", "kWh", "Cumulative lifetime grid export"),
            ("energy_produced_kwh", "kWh", "Cumulative lifetime energy production"),
            ("energy_delivered_kwh", "kWh", "Cumulative Easee delivered energy"),
            ("gas_meter_m3", "m³", "Cumulative P1 gas meter; includes domestic hot water"),
        ):
            con.execute(
                """
                INSERT OR IGNORE INTO metrics
                (metric_key, unit, value_type, description)
                VALUES (?, ?, 'number', ?)
                """,
                (metric_key, unit, description),
            )
            counter_metric_ids[metric_key] = con.execute(
                "SELECT id FROM metrics WHERE metric_key=?",
                (metric_key,),
            ).fetchone()[0]

        inserted = 0
        skipped = 0

        for device_key, spec in POWER_DEVICES.items():
            value = _number(_value_at(payload, spec["path"]))
            quality = _quality_for_power(payload, device_key)
            if value is None or quality is None:
                skipped += 1
                continue

            device_id = _ensure_device(con, device_key, spec)
            cur = con.execute(
                """
                INSERT OR IGNORE INTO measurements
                (
                    ts_utc, device_id, metric_id, value_real,
                    quality, source_resolution_seconds
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (ts, device_id, power_metric_id, value, quality, resolution),
            )
            inserted += cur.rowcount

        # Persist P1 phase evidence when the canonical grid measurement is valid.
        # Do not inherit legacy source_timing.p1Fresh or any inverter freshness
        # here: the control gate is the established realtime P1 authority.
        if _value_at(payload, ("balance", "control_gate", "grid_measurement_valid")) is True:
            phase_device = _ensure_device(con, "grid_p1", POWER_DEVICES["grid_p1"])
            for key, path in P1_PHASE_METRICS.items():
                power = _number(_value_at(payload, path))
                if power is None:
                    skipped += 1
                    continue
                metric_id = _ensure_metric(con, key, "number", "W")
                cur = con.execute(
                    """
                    INSERT OR IGNORE INTO measurements
                    (ts_utc, device_id, metric_id, value_real, quality,
                     source_resolution_seconds)
                    VALUES (?, ?, ?, ?, 'observed', ?)
                    """,
                    (ts, phase_device, metric_id, power, resolution),
                )
                inserted += cur.rowcount

        for device_key, counter_spec in COUNTER_DEVICES.items():
            device_id = _ensure_device(con, device_key, counter_spec["spec"])
            quality = _quality_for_power(payload, device_key)
            if quality is None:
                skipped += len(counter_spec["metrics"])
                continue
            for metric_key, path in counter_spec["metrics"].items():
                value = _number(_value_at(payload, path))
                if value is None or value < 0:
                    skipped += 1
                    continue
                counter_ts = ts
                counter_resolution = resolution
                if metric_key == "gas_meter_m3":
                    # DSMR gas updates are not synchronized to electrical P1.
                    # No capability update timestamp -> no invented measurement.
                    if quality != "observed":
                        skipped += 1
                        continue
                    counter_ts = _gas_meter_observed_at(payload, ts)
                    if counter_ts is None:
                        skipped += 1
                        continue
                    counter_resolution = None  # actual meter update cadence is unknown
                cur = con.execute(
                    """
                    INSERT OR IGNORE INTO measurements
                    (
                        ts_utc, device_id, metric_id, value_real,
                        quality, source_resolution_seconds
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (counter_ts, device_id, counter_metric_ids[metric_key], value, quality, counter_resolution),
                )
                inserted += cur.rowcount
                # Epoch identifies the physical telemetry source, not freshness.
                # Write it only with the newly inserted lifetime counter at
                # the same timestamp; never relabel an existing legacy sample.
                if (cur.rowcount and device_key == "pv_solaredge"
                        and metric_key == "energy_produced_kwh"
                        and type(_value_at(payload, ("pv", "solaredge_source_epoch"))) is int
                        and _value_at(payload, ("pv", "solaredge_source_epoch")) == 2):
                    epoch_metric_id = _ensure_metric(
                        con, "solaredge_source_epoch", "number"
                    )
                    marker = con.execute("""
                        INSERT OR IGNORE INTO measurements
                        (ts_utc, device_id, metric_id, value_real, quality,
                         source_resolution_seconds)
                        VALUES (?, ?, ?, 2, 'observed', ?)
                    """, (counter_ts, device_id, epoch_metric_id, counter_resolution))
                    inserted += marker.rowcount

        # Existing Core push already includes Quatt request/flame. Do not infer
        # flame from request, operating mode, gas counter or missing values.
        for metric_key, path in QUATT_CV_METRICS.items():
            state = _value_at(payload, path)
            if not isinstance(state, bool):
                skipped += 1
                continue
            device_id = _ensure_device(con, "quatt_cic", POWER_DEVICES["quatt_cic"])
            metric_id = _ensure_metric(con, metric_key, "boolean")
            cur = con.execute(
                """
                INSERT OR IGNORE INTO measurements
                (ts_utc, device_id, metric_id, value_real, quality, source_resolution_seconds)
                VALUES (?, ?, ?, ?, 'observed', ?)
                """,
                (ts, device_id, metric_id, 1.0 if state else 0.0, resolution),
            )
            inserted += cur.rowcount

        for device_key, spec in STATE_DEVICES.items():
            value = _value_at(payload, spec["path"])
            if not isinstance(value, bool):
                skipped += 1
                continue

            device_id = _ensure_device(con, device_key, spec)
            cur = con.execute(
                """
                INSERT OR IGNORE INTO measurements
                (
                    ts_utc, device_id, metric_id, value_real,
                    quality, source_resolution_seconds
                )
                VALUES (?, ?, ?, ?, 'observed', ?)
                """,
                (ts, device_id, active_metric_id, 1.0 if value else 0.0, resolution),
            )
            inserted += cur.rowcount

        # Archive EV/manager observability already present in the canonical
        # Homey -> Pi state push. These rows are analysis evidence only; they
        # are never consumed by realtime control.
        tesla_spec = POWER_DEVICES["tesla"]
        tesla_device_id = _ensure_device(con, "tesla", tesla_spec)
        manager_device_id = _ensure_device(con, "ems_manager", MANAGER_DEVICE)

        for metric_key, (value_type, unit, path) in EV_EVIDENCE_METRICS.items():
            value = _value_at(payload, path)
            if value is None:
                continue
            metric_id = _ensure_metric(con, metric_key, value_type, unit)
            value_real = None
            value_text = None
            if value_type == "boolean":
                if not isinstance(value, bool):
                    continue
                value_real = 1.0 if value else 0.0
            elif value_type == "number":
                value_real = _number(value)
                if value_real is None:
                    continue
            else:
                value_text = str(value)
            cur = con.execute(
                """
                INSERT OR IGNORE INTO measurements
                (
                    ts_utc, device_id, metric_id, value_real, value_text,
                    quality, source_resolution_seconds
                )
                VALUES (?, ?, ?, ?, ?, 'observed', ?)
                """,
                (
                    ts, tesla_device_id, metric_id, value_real, value_text,
                    resolution,
                ),
            )
            inserted += cur.rowcount

        for metric_key, (value_type, unit, path) in MANAGER_EVIDENCE_METRICS.items():
            value = _value_at(payload, path)
            if value is None:
                continue
            metric_id = _ensure_metric(con, metric_key, value_type, unit)
            cur = con.execute(
                """
                INSERT OR IGNORE INTO measurements
                (
                    ts_utc, device_id, metric_id, value_real, value_text,
                    quality, source_resolution_seconds
                )
                VALUES (?, ?, ?, NULL, ?, 'observed', ?)
                """,
                (ts, manager_device_id, metric_id, str(value), resolution),
            )
            inserted += cur.rowcount

        con.commit()
        return {
            "archived": True,
            "inserted": inserted,
            "skipped": skipped,
            "source_sample_at": ts,
        }
    finally:
        con.close()
