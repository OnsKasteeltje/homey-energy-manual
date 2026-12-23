#!/usr/bin/env python3
"""Build household-energy intervals from cumulative Homey Core counters."""

import argparse
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

DB = Path("/home/jeroen/ems/data/ems-history.sqlite")
LOCAL_TZ = ZoneInfo("Europe/Amsterdam")
MAX_NORMAL_GAP_SECONDS = 900
COUNTER_DECREASE_EPSILON_KWH = 1e-6
GAP_MULTIPLIER = 1.5
# First verified SEMS+ day (25 Oct, Amsterdam); earlier intervals remain legacy.
SEMS_CUTOVER_UTC = datetime(2026, 10, 24, 22, tzinfo=timezone.utc)
# SHADOW needs 720 s; canonical balance requires a full 900 s.
SEMS_REQUIRED_SECONDS = 900
# Rounded site position; one decimal moves sunrise by less than a minute.
SITE_LAT, SITE_LON = 52.7, 5.1
# Official sunrise and sunset: centre of the sun, including refraction.
SUN_DOWN_ELEVATION_DEG = -0.833
# Last archived counter change before the old Homey SolarEdge API stopped.
SOLAREDGE_LEGACY_LAST_UTC = datetime(2026, 11, 3, 10, 18, 0, 52000, tzinfo=timezone.utc)
SOLAREDGE_OFFICIAL_EPOCH = 2

COUNTERS = (
    ("grid_p1", "energy_import_kwh", "import_kwh"),
    ("grid_p1", "energy_export_kwh", "export_kwh"),
    ("pv_solaredge", "energy_produced_kwh", "pv_solaredge_kwh"),
    ("pv_goodwe4200", "energy_produced_kwh", "pv_goodwe4200_kwh"),
    ("pv_goodwe2000", "energy_produced_kwh", "pv_goodwe2000_kwh"),
)

PV_COUNTERS = COUNTERS[2:]


def _counter_rows(con):
    value_parts = []
    quality_parts = []
    args = []

    for device_key, metric_key, alias in COUNTERS:
        value_parts.append(
            """MAX(CASE WHEN d.device_key=? AND m.metric_key=?
                     THEN x.value_real END) AS %s""" % alias
        )
        args.extend((device_key, metric_key))

    for device_key, metric_key, alias in PV_COUNTERS:
        quality_parts.append(
            """MAX(CASE WHEN d.device_key=? AND m.metric_key=?
                     THEN CASE WHEN x.quality='held' THEN 1 ELSE 0 END END)
               AS %s_held""" % alias
        )
        args.extend((device_key, metric_key))

    sql = f"""
        SELECT x.ts_utc,
               MAX(x.source_resolution_seconds),
               MAX(CASE WHEN x.quality='held' THEN 1 ELSE 0 END) AS has_held_input,
               {", ".join(value_parts)},
               {", ".join(quality_parts)},
               MAX(CASE WHEN x.quality='held'
                        AND d.device_key NOT IN ('pv_goodwe4200','pv_goodwe2000')
                        THEN 1 ELSE 0 END) AS core_held_input,
               MAX(CASE WHEN d.device_key='pv_solaredge'
                        AND m.metric_key='solaredge_source_epoch'
                        THEN x.value_real END) AS se_source_epoch
        FROM measurements x
        JOIN devices d ON d.id=x.device_id
        JOIN metrics m ON m.id=x.metric_id
        WHERE x.value_real IS NOT NULL
          AND x.quality IN ('observed','held')
          AND (
            {" OR ".join("(d.device_key=? AND m.metric_key=?)" for _ in COUNTERS)}
            OR (d.device_key='pv_solaredge' AND m.metric_key='solaredge_source_epoch')
          )
        GROUP BY x.ts_utc
        ORDER BY julianday(x.ts_utc), x.ts_utc
    """
    for device_key, metric_key, _ in COUNTERS:
        args.extend((device_key, metric_key))
    return con.execute(sql, args).fetchall()


def _parse_utc(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _prepare_counter_rows(rows):
    """Normalize complete counter snapshots and redistribute PV plateaus.

    For each inverter independently, repeated identical cumulative readings
    followed by a positive counter step are treated as delayed counter timing.
    The exact energy delta is preserved and spread linearly over the existing
    timestamps of that plateau. This applies regardless of whether the repeated
    source samples were labelled observed or held.

    Redistribution never crosses an Amsterdam calendar-day boundary. That keeps
    a genuine overnight zero-production plateau from smearing the next morning's
    first production backward into the night.
    """
    value_count = len(COUNTERS)
    pv_count = len(PV_COUNTERS)
    prepared = []

    for row in rows:
        ts, source_resolution_seconds, has_held_input, *rest = row
        values = rest[:value_count]
        pv_held = rest[value_count:value_count + pv_count]
        stamp = _parse_utc(ts)
        epoch = rest[value_count + pv_count + 1]
        if stamp > SOLAREDGE_LEGACY_LAST_UTC:
            # Unknown or rolled-back legacy source is missing, not zero.
            # Keep P1 and complete SEMS quarters independently available.
            if epoch != SOLAREDGE_OFFICIAL_EPOCH:
                values[2] = None
        elif values[2] is not None and epoch is None:
            epoch = 1  # verified legacy history
        required = 2 if stamp > SOLAREDGE_LEGACY_LAST_UTC else 3
        if any(value is None for value in values[:required]):
            continue
        if stamp < SEMS_CUTOVER_UTC and any(value is None for value in values):
            continue

        prepared.append({
            "ts": ts,
            "source_resolution_seconds": source_resolution_seconds,
            "has_held_input": bool(has_held_input),
            "values": [float(value) if value is not None else None
                       for value in values],
            "pv_held": [bool(value) for value in pv_held],
            "has_held_core": bool(rest[value_count + pv_count]),
            "se_epoch": epoch if values[2] is not None else None,
            "pv_estimated_interval": False,
        })

    # Values 0..1 are P1 import/export; PV values start at index 2.
    for pv_offset in range(pv_count):
        value_index = 2 + pv_offset
        raw_values = [item["values"][value_index] for item in prepared]

        for index in range(1, len(prepared)):
            previous_value = raw_values[index - 1]
            current_value = raw_values[index]
            if current_value is None or previous_value is None:
                continue
            if pv_offset == 0 and prepared[index]["se_epoch"] != prepared[index - 1]["se_epoch"]:
                continue
            if pv_offset and _parse_utc(prepared[index]["ts"]) >= SEMS_CUTOVER_UTC:
                continue
            delta = current_value - previous_value

            if delta <= COUNTER_DECREASE_EPSILON_KWH:
                continue

            # Walk back over the unchanged cumulative plateau immediately
            # preceding this positive step.
            plateau_start = index - 1
            while plateau_start > 0:
                left, right = raw_values[plateau_start - 1:plateau_start + 1]
                same_value = (left is not None and right is not None
                              and abs(right - left) <= COUNTER_DECREASE_EPSILON_KWH)
                sample_gap = (
                    _parse_utc(prepared[plateau_start]["ts"])
                    - _parse_utc(prepared[plateau_start - 1]["ts"])
                ).total_seconds()
                # Sub-second duplicate snapshots are coalesced later by the
                # interval builder and must not turn a normal next-sample
                # counter increment into an estimated plateau.
                if (not same_value or sample_gap < 1.0
                        or (pv_offset == 0 and prepared[plateau_start - 1]["se_epoch"]
                            != prepared[plateau_start]["se_epoch"])):
                    break
                plateau_start -= 1

            # A direct next-sample increment already has precise interval timing.
            if index <= plateau_start + 1:
                continue

            first = prepared[plateau_start]
            last = prepared[index]
            start_time = _parse_utc(first["ts"])
            end_time = _parse_utc(last["ts"])

            # Do not smear sunrise production backward across an overnight
            # constant counter plateau.
            if (
                start_time.astimezone(LOCAL_TZ).date()
                != end_time.astimezone(LOCAL_TZ).date()
            ):
                continue

            if pv_offset and start_time < SEMS_CUTOVER_UTC <= end_time:
                continue
            elapsed = (end_time - start_time).total_seconds()
            if elapsed <= 0:
                continue

            start_value = raw_values[plateau_start]
            end_value = current_value
            total_delta = end_value - start_value

            for fill_index in range(plateau_start + 1, index + 1):
                fill = prepared[fill_index]
                fraction = (
                    (_parse_utc(fill["ts"]) - start_time).total_seconds()
                    / elapsed
                )
                fill["values"][value_index] = (
                    start_value + total_delta * fraction
                )
                fill["pv_estimated_interval"] = True

    return prepared



def _sems_quarters(con):
    """Eligible fully observed station PV quarters in the existing database."""
    exists = con.execute("""
        SELECT 1 FROM sqlite_master WHERE type='table'
        AND name='goodwe_sems_curve_15m'
    """).fetchone()
    if not exists:
        return {}
    quarters = {}
    for stamp, value, coverage in con.execute("""
        SELECT slot_start_utc, energy_kwh, coverage_seconds
        FROM goodwe_sems_curve_15m
    """):
        try:
            start = _parse_utc(stamp)
            energy = float(value)
            if (start < SEMS_CUTOVER_UTC or start.minute % 15
                    or start.second or start.microsecond
                    or type(coverage) is not int or coverage != SEMS_REQUIRED_SECONDS
                    or not math.isfinite(energy) or energy < 0):
                continue
            quarters[start] = energy
        except (TypeError, ValueError, OverflowError):
            continue
    return quarters


def _sun_elevation_deg(at):
    """Solar elevation at the site (NOAA low-accuracy formula, about 0.1 degree)."""
    days = (at - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds() / 86400
    mean = math.radians((357.529 + 0.98560028 * days) % 360)
    lon = math.radians(
        280.459 + 0.98564736 * days + 1.915 * math.sin(mean) + 0.020 * math.sin(2 * mean)
    )
    tilt = math.radians(23.439 - 0.00000036 * days)
    right_ascension = math.degrees(math.atan2(math.cos(tilt) * math.sin(lon), math.cos(lon)))
    declination = math.asin(math.sin(tilt) * math.sin(lon))
    sidereal = 280.46061837 + 360.98564736629 * days
    hour_angle = math.radians(sidereal + SITE_LON - right_ascension)
    lat = math.radians(SITE_LAT)
    return math.degrees(math.asin(
        math.sin(lat) * math.sin(declination)
        + math.cos(lat) * math.cos(declination) * math.cos(hour_angle)
    ))


@lru_cache(maxsize=None)
def _sun_is_down(quarter):
    """True when the sun stays below the horizon for this whole UTC quarter."""
    return all(
        _sun_elevation_deg(at) < SUN_DOWN_ELEVATION_DEG
        for at in (quarter, quarter + timedelta(minutes=15))
    )


def _sems_interval_energy(start, end, quarters):
    """Split trusted 15m energy across shorter P1 intervals (estimated)."""
    if start < SEMS_CUTOVER_UTC or end <= start:
        return None
    total = 0.0
    cursor = start
    while cursor < end:
        quarter = cursor.replace(minute=cursor.minute // 15 * 15,
                                 second=0, microsecond=0)
        energy = quarters.get(quarter)
        if energy is None:
            # SEMS+ sends nothing while the inverters sleep. Only then is a
            # missing quarter known to be zero; missing daylight stays unknown.
            if not _sun_is_down(quarter):
                return None
            energy = 0.0
        limit = min(end, quarter + timedelta(minutes=15))
        total += energy * (limit - cursor).total_seconds() / 900.0
        cursor = limit
    return total


def build(db_path=DB):
    con = sqlite3.connect(str(db_path), timeout=2.0)
    con.execute("PRAGMA busy_timeout=2000")
    try:
        con.execute("""
            CREATE TABLE IF NOT EXISTS house_energy_intervals (
                start_ts_utc TEXT NOT NULL,
                end_ts_utc TEXT NOT NULL PRIMARY KEY,
                duration_seconds INTEGER NOT NULL,
                import_kwh REAL,
                export_kwh REAL,
                pv_solaredge_kwh REAL,
                pv_goodwe4200_kwh REAL,
                pv_goodwe2000_kwh REAL,
                pv_goodwe_sems_kwh REAL,
                pv_total_kwh REAL,
                house_kwh REAL,
                quality TEXT NOT NULL,
                p1_quality TEXT NOT NULL DEFAULT 'unknown',
                pv_quality TEXT NOT NULL DEFAULT 'unknown',
                discontinuity_reason TEXT,
                updated_at_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Preserve the existing read-only PV/Flex source quality contract.
        cols = {r[1] for r in con.execute("PRAGMA table_info(house_energy_intervals)")}
        for column in ("p1_quality", "pv_quality", "pv_goodwe_sems_kwh"):
            if column not in cols:
                definition = ("REAL" if column == "pv_goodwe_sems_kwh"
                              else "TEXT NOT NULL DEFAULT 'unknown'")
                con.execute(f"ALTER TABLE house_energy_intervals ADD COLUMN {column} {definition}")
        con.execute("""
            CREATE INDEX IF NOT EXISTS idx_house_energy_intervals_start
            ON house_energy_intervals(start_ts_utc)
        """)

        rows = _counter_rows(con)
        prepared_rows = _prepare_counter_rows(rows)
        sems_quarters = _sems_quarters(con)
        # Fully derived: rebuild transactionally so obsolete intervals from
        # older derivation semantics cannot survive a corrected rebuild.
        con.execute("DELETE FROM house_energy_intervals")
        written = 0
        previous = None

        for row in prepared_rows:
            ts = row["ts"]
            source_resolution_seconds = row["source_resolution_seconds"]
            has_held_input = row["has_held_input"]
            has_held_core = row["has_held_core"]
            values = tuple(row["values"])
            pv_estimated_interval = row["pv_estimated_interval"]

            if previous is None:
                previous = (
                    ts,
                    source_resolution_seconds,
                    bool(has_held_input),
                    bool(has_held_core),
                    values,
                    row["se_epoch"],
                )
                continue

            prev_ts, prev_resolution, prev_has_held_input, prev_held_core, prev_values, prev_se_epoch = previous
            begin, end = _parse_utc(prev_ts), _parse_utc(ts)
            elapsed_seconds = (end - begin).total_seconds()
            deltas = tuple(cur - old if cur is not None and old is not None else None
                           for cur, old in zip(values, prev_values))
            if prev_se_epoch != row["se_epoch"]:
                # First reading from a different source is a baseline only.
                deltas = deltas[:2] + (None,) + deltas[3:]
            sems_mode = begin >= SEMS_CUTOVER_UTC
            active_deltas = deltas[:3] if sems_mode else deltas

            reason = None
            quality = "observed"
            output = deltas
            if elapsed_seconds <= 0:
                reason = "NON_FORWARD_TIME"
                seconds = 0
            elif elapsed_seconds < 1:
                # Preserve cumulative energy without inventing a one-second
                # interval: keep the earlier baseline. The next representable
                # interval absorbs any counter delta from this source sample.
                continue
            else:
                seconds = int(elapsed_seconds)

            if reason is None and begin < SEMS_CUTOVER_UTC < end:
                reason = "GOODWE_SOURCE_CUTOVER"
            if reason is None and any(
                delta is not None and delta < -COUNTER_DECREASE_EPSILON_KWH
                for delta in active_deltas
            ):
                reason = "COUNTER_DECREASE"
            elif reason is None:
                expected_resolution = max(MAX_NORMAL_GAP_SECONDS, int(source_resolution_seconds or prev_resolution or MAX_NORMAL_GAP_SECONDS))
                if elapsed_seconds > expected_resolution * GAP_MULTIPLIER:
                    quality = "gap"
                elif pv_estimated_interval:
                    # At least one inverter had a repeated cumulative plateau
                    # whose next positive counter step was redistributed.
                    # Energy is known, exact intra-plateau timing is estimated.
                    quality = "estimated"
                elif ((prev_held_core or bool(has_held_core)) if sems_mode
                      else (prev_has_held_input or bool(has_held_input))):
                    # Tail held values without a later observed endpoint cannot
                    # be redistributed yet. Preserve them without inventing data.
                    quality = "held"

            if reason:
                quality = "discontinuity"
                output = (None,) * len(deltas)

            # The Homey/P1 snapshot cadence is independent of UTC quarter
            # boundaries. Split only post-cutover, non-gap intervals: an
            # available 12:30-12:45 SEMS+ quarter must not depend on 12:45-13:00.
            # P1 and SolarEdge deltas are time-apportioned without duplication.
            segments = [(begin, end, prev_ts, ts)]
            if sems_mode and not reason and quality != "gap":
                segments = []
                cursor = begin
                while cursor < end:
                    quarter_end = (
                        cursor.replace(minute=(cursor.minute // 15) * 15,
                                       second=0, microsecond=0)
                        + timedelta(minutes=15)
                    )
                    finish = min(end, quarter_end)
                    # Retain original source timestamps at interval edges.
                    # Synthetic boundaries use API-compatible millisecond Z.
                    start_text = (prev_ts if cursor == begin else
                                  cursor.isoformat(timespec="milliseconds")
                                  .replace("+00:00", "Z"))
                    end_text = (ts if finish == end else
                                finish.isoformat(timespec="milliseconds")
                                .replace("+00:00", "Z"))
                    segments.append((cursor, finish, start_text, end_text))
                    cursor = finish

            for seg_start, seg_end, start_text, end_text in segments:
                fraction = (
                    (seg_end - seg_start).total_seconds() / elapsed_seconds
                    if elapsed_seconds > 0 else 1.0
                )
                imp, exp, se, gw42, gw20 = (
                    None if value is None else value * fraction
                    for value in output
                )
                segment_quality = quality
                p1_quality = (
                    "discontinuity" if reason else
                    "gap" if quality == "gap" else "observed"
                )
                pv_quality = (
                    "discontinuity" if reason else
                    "gap" if quality == "gap" else
                    "estimated" if quality == "estimated" else
                    "held" if quality == "held" else "observed"
                )
                gw_sems = None
                if sems_mode or begin < SEMS_CUTOVER_UTC < end:
                    # No Homey GoodWe fallback, including for unavailable
                    # next-quarter cloud evidence.
                    gw42 = gw20 = None
                    if not reason and quality != "gap":
                        gw_sems = _sems_interval_energy(
                            seg_start, seg_end, sems_quarters
                        )
                    if reason:
                        pv_quality = "discontinuity"
                    elif gw_sems is None or se is None:
                        pv_quality = "gap"
                    else:
                        pv_quality = "estimated"
                        if segment_quality == "observed":
                            segment_quality = "estimated"
                pv_total = (
                    se + gw_sems
                    if se is not None and gw_sems is not None else
                    se + gw42 + gw20
                    if not sems_mode and gw42 is not None
                    and gw20 is not None and se is not None else None
                )
                house = (
                    None if imp is None or exp is None or pv_total is None
                    else imp + pv_total - exp
                )
                seg_seconds = (
                    int((seg_end - seg_start).total_seconds())
                    if elapsed_seconds > 0 else seconds
                )
                con.execute("""
                    INSERT INTO house_energy_intervals (
                        start_ts_utc, end_ts_utc, duration_seconds,
                        import_kwh, export_kwh,
                        pv_solaredge_kwh, pv_goodwe4200_kwh, pv_goodwe2000_kwh,
                        pv_goodwe_sems_kwh, pv_total_kwh, house_kwh,
                        quality, p1_quality, pv_quality, discontinuity_reason
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(end_ts_utc) DO UPDATE SET
                        start_ts_utc=excluded.start_ts_utc,
                        duration_seconds=excluded.duration_seconds,
                        import_kwh=excluded.import_kwh,
                        export_kwh=excluded.export_kwh,
                        pv_solaredge_kwh=excluded.pv_solaredge_kwh,
                        pv_goodwe4200_kwh=excluded.pv_goodwe4200_kwh,
                        pv_goodwe2000_kwh=excluded.pv_goodwe2000_kwh,
                        pv_goodwe_sems_kwh=excluded.pv_goodwe_sems_kwh,
                        pv_total_kwh=excluded.pv_total_kwh,
                        house_kwh=excluded.house_kwh,
                        quality=excluded.quality,
                        p1_quality=excluded.p1_quality,
                        pv_quality=excluded.pv_quality,
                        discontinuity_reason=excluded.discontinuity_reason,
                        updated_at_utc=CURRENT_TIMESTAMP
                """, (start_text, end_text, seg_seconds, imp, exp, se, gw42, gw20,
                      gw_sems, pv_total, house, segment_quality, p1_quality,
                      pv_quality, reason))
                written += 1
            previous = (ts, source_resolution_seconds, bool(has_held_input),
                        bool(has_held_core), values, row["se_epoch"])

        con.commit()
        estimated_intervals = sum(
            1 for row in prepared_rows if row["pv_estimated_interval"]
        )
        return {
            "rows": written,
            "counter_snapshots": len(rows),
            "pv_estimated_intervals": estimated_intervals,
        }
    finally:
        con.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(DB))
    args = parser.parse_args()
    result = build(Path(args.db))
    print(
        "PASS: "
        f"house_energy_intervals={result['rows']} "
        f"counter_snapshots={result['counter_snapshots']} "
        f"pv_estimated_intervals={result['pv_estimated_intervals']}"
    )


if __name__ == "__main__":
    main()
