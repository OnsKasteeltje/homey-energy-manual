#!/usr/bin/env python3
"""Read-only EMS AI analysis API.

The service is deliberately outside the realtime control path. It builds a
bounded evidence package from canonical Pi history and sends only that package
plus the user's question to a configured language model. It never writes EMS
state or physical devices.
"""

import json
import os
import re
import sqlite3
import statistics
import subprocess
import threading
import zlib
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import monotonic
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

HOST = os.environ.get("EMS_AI_HOST", "127.0.0.1")
PORT = int(os.environ.get("EMS_AI_PORT", "3210"))
MODEL = os.environ.get("EMS_AI_MODEL", "gpt-6-luna")
REASONING_EFFORT = os.environ.get("EMS_AI_REASONING_EFFORT", "medium")
MAX_OUTPUT_TOKENS = int(os.environ.get("EMS_AI_MAX_OUTPUT_TOKENS", "1200"))
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_RESPONSES_URL = os.environ.get("OPENAI_RESPONSES_URL", "https://api.openai.com/v1/responses")
HISTORY_DB = os.environ.get("EMS_HISTORY_DB", "/home/jeroen/ems/data/ems-history.sqlite")
PLANNER_DB = os.environ.get("EMS_PLANNER_DB", "/home/jeroen/ems/data/planner-history.sqlite")
JOBS_DB = os.environ.get("EMS_AI_JOBS_DB", "/home/jeroen/ems/data/ai-analysis-jobs.sqlite")
EV_DEADLINE_COMMAND_FILE = os.environ.get(
    "EMS_EV_DEADLINE_COMMAND_FILE",
    "/home/jeroen/ems/data/tesla-deadline-command.json",
)
PERFORMANCE_COMMAND = os.environ.get("EMS_PERFORMANCE_COMMAND", "/usr/local/bin/ems-performance")
HEALTH_COMMAND = os.environ.get("EMS_HEALTH_COMMAND", "/usr/local/bin/ems-health")
CONSTRAINED_REPLAY_COMMAND = os.environ.get(
    "EMS_CONSTRAINED_REPLAY_COMMAND",
    "/usr/local/bin/ems-constrained-replay",
)
LOCAL_TZ = ZoneInfo("Europe/Amsterdam")

SCHEMA = "EMS_AI_ANALYSIS_V0.4"
EVIDENCE_SCHEMA = "EMS_AI_EVIDENCE_V0.4"
MAX_BODY_BYTES = 16 * 1024
MAX_QUESTION_CHARS = 1200
MAX_REQUEST_ID_CHARS = 80
MAX_CONTEXT_MESSAGES = 4
MAX_CONTEXT_MESSAGE_CHARS = 1200
JOB_RETENTION_HOURS = 24
DEADLINE_FINAL_TELEMETRY_GRACE = timedelta(minutes=5)
DEADLINE_RELEASE_WINDOW = timedelta(minutes=2)
JOB_PENDING_STALE_SECONDS = 180
EXPLICIT_TIME_WINDOW_MINUTES = 30
DAY_SCOPE_LIMITS = {
    "timeline5m": 72,
    "evTelemetry5m": 48,
    "evControlEvents": 48,
    "quookerEvents": 36,
    "semanticEvents": 48,
    "batteryTelemetry5m": 48,
    "flexContextWindow": 3,
}
BATTERY_METRICS = {
    "soc_pct": "socPct",
    "battery_ac_power_w": "acPowerW",
    "nominal_capacity_kwh": "nominalCapacityKWh",
    "soh_pct": "sohPct",
    "battery_cell_temp_min_c": "cellTempMinC",
    "battery_cell_temp_max_c": "cellTempMaxC",
    "battery_bms_warning_mask": "bmsWarningMask",
    "battery_bms_fault_mask": "bmsFaultMask",
}
BATTERY_IDLE_W = 50
# Repeated switching while the battery stays almost empty points to mini-cycles.
BATTERY_CYCLING_MAX_SOC = 15
BATTERY_CYCLING_MIN_SWITCHES = 12
# Must match phasePolicy.start1p_W in the Status API.
EV_SURPLUS_START_W = 1350
EV_SURPLUS_MAX_ITEMS = 12
# From this local day the Homey GoodWe values are frozen; see SEMS_CUTOVER_UTC in
# build_house_energy_history.py. Its derived PV energy is the only valid source.
CANONICAL_PV_FROM = date(2026, 10, 25)
CANONICAL_PV_MIN_COVERAGE = 0.8
PERIOD_DAYS = 31
PERIOD_READING_MAX_AGE = timedelta(hours=1)
# The gas meter gives no new reading while no gas is used, such as at night.
GAS_READING_MAX_AGE = timedelta(hours=12)
QUATT_BOILER_MODES = (3, 4)  # the Quatt asks for the gas boiler; not proof of a flame
GAS_HEAT_KWH_PER_M3 = 8.8  # Dutch natural gas in a condensing boiler, about 90%
HOT_WATER_MIN_DAYS = 5
CONSUMER_DAY_MIN_COVERAGE = 0.95
QUATT_REFERENCE_DAYS = 90
QUATT_ACTIVE_W = 150
QUATT_TEMPERATURE_STEP_C = 3
QUATT_REFERENCE_MIN_QUARTERS = 20
QUATT_MIN_KWH = 3
QUATT_DEVIATION_PCT = 15
NIGHT_HOURS = range(1, 5)  # no solar power and little activity
NIGHT_MIN_QUARTERS = 12
# Three-phase charging at 6 A takes about 1380 W on every phase.
HIDDEN_CHARGE_MIN_PHASE_W = 1000
HIDDEN_CHARGE_MIN_STEPS = 3
HIDDEN_CHARGE_REQUEST_MAX_AGE = timedelta(minutes=15)
# Cumulative meters only; power samples are never integrated here.
PERIOD_COUNTERS = {
    "batteryChargedKWh": ("battery_alphaess", "battery_charge_total_kwh"),
    "batteryDischargedKWh": ("battery_alphaess", "battery_discharge_total_kwh"),
    "teslaChargedKWh": ("tesla", "energy_delivered_kwh"),
    "gridImportKWh": ("grid_p1", "energy_import_kwh"),
    "gridExportKWh": ("grid_p1", "energy_export_kwh"),
}
MODEL_INPUT_TARGET_TOKENS = 80000
MODEL_INPUT_HARD_LIMIT_TOKENS = 100000
MODEL_INPUT_ESTIMATE_BYTES_PER_TOKEN = 2.5
MODEL_INPUT_BUDGET_STEPS = (
    {
        "timeline5m": 60,
        "evTelemetry5m": 40,
        "evControlEvents": 40,
        "quookerEvents": 30,
        "semanticEvents": 36,
        "flexContextWindow": 3,
        "plannerDecisionWindow": 12,
        "forecastSlots": 24,
    },
    {
        "timeline5m": 48,
        "evTelemetry5m": 32,
        "evControlEvents": 32,
        "quookerEvents": 24,
        "semanticEvents": 30,
        "flexContextWindow": 3,
        "plannerDecisionWindow": 10,
        "forecastSlots": 20,
    },
    {
        "timeline5m": 36,
        "evTelemetry5m": 24,
        "evControlEvents": 24,
        "quookerEvents": 18,
        "semanticEvents": 24,
        "flexContextWindow": 2,
        "plannerDecisionWindow": 8,
        "forecastSlots": 16,
    },
    {
        "timeline5m": 24,
        "evTelemetry5m": 16,
        "evControlEvents": 16,
        "quookerEvents": 12,
        "semanticEvents": 18,
        "flexContextWindow": 2,
        "plannerDecisionWindow": 6,
        "forecastSlots": 12,
    },
    {
        "timeline5m": 16,
        "evTelemetry5m": 12,
        "evControlEvents": 12,
        "quookerEvents": 8,
        "semanticEvents": 12,
        "flexContextWindow": 1,
        "plannerDecisionWindow": 4,
        "forecastSlots": 8,
    },
)
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
_ACTIVE_JOB_IDS = set()
_ACTIVE_JOB_LOCK = threading.Lock()

SYSTEM_INSTRUCTIONS = """You are the read-only analysis layer for a household Energy Management System.
Answer in Dutch unless the user's question is clearly in another language.
Use ONLY the supplied EMS evidence for factual claims. Never claim facts that are not present.
Recent conversation context, when supplied, is referential context only: use it to resolve phrases such as "dit tijdslot", "die deadline" or "waarom dan", but do not treat prior user or assistant statements as EMS evidence and do not repeat factual claims unless the current EMS evidence supports them.
How to answer:
- Start with the answer itself in one or two plain sentences, and say how certain it is. Then give the few numbers that support it, with their dates. Close with a practical consequence for the user when the evidence supports one, such as setting a deadline instead of waiting for solar surplus.
- Write for the owner of the house, not for a developer. Use everyday Dutch, round numbers sensibly, and translate internal names and codes: never print field names, null, or codes such as OTHER, ALWAYS_ON_LOAD, WORSE_THAN_NORMAL or REALTIME_P1_HOLD. Mention a code only when the user asks for it.
- The page shows plain text. Do not use Markdown, asterisks, headings or tables. Use short paragraphs, and lines starting with "- " for three or more parallel items.
- Match the length to the question: one to three sentences for a simple fact, and at most about 150 words for an explanation, unless the user asks for detail.
- Keep measured facts, conclusions and advice recognisable by wording, for example "gemeten", "waarschijnlijk" and "mijn advies". Use the labels Feit, Afleiding and Advies only when the cause of an incident is asked and mixing them could mislead.
- For a question about the future, or about something that can only be estimated, the first words are the likely outcome: "Waarschijnlijk wel" or "Waarschijnlijk niet". Say after that what you cannot know.
- When the exact answer is not in the evidence, do not stop there. Say in one sentence what is missing, then give the most useful answer that the evidence does support, for example from the last weeks, and call it an estimate or expectation. Never fill the gap with an invented number, weather, price, setting or cause. Missing is never the same as zero.
When analysing a power event, inspect all directly observed device-state fields in the relevant timeline5m interval. If washerActive, dryerActive or another directly observed device state is true, mention that state as a Feit when it is relevant to the question. Relevance is mandatory: do not mention unrelated device-state observations merely because they are present in the evidence. For subsystem-specific questions such as whether the Tesla charged, omit washer/dryer state unless it materially explains or constrains the Tesla event being asked about. Never equate an active device state with measured power attribution unless separate device-power evidence supports that attribution.
consumerOverview.solar answers questions about solar production and surplus over days, weeks and this month. pvKWh is production; null means that it is not known for every day in the period, and pvKnownDays says for how many it is. surplusKWh is what the house did not use itself: exportKWh plus solar power that the Tesla took, so it is known also when pvKWh is not. Mention only one of surplusKWh and exportKWh unless the Tesla took a relevant part. After the home battery took its share, surplusKWh is what is left. exportKWh is the meter reading for energy sent to the grid.
solarOutlook is the planner's own forecast for the next 24 hours only, split by date: hours tells how many hours of that date are covered, and surplusKWh is before Tesla and other flexible use. It is a forecast, not a measurement. There is no weather forecast beyond it. For a question about later days, say so and base the expectation on consumerOverview.solar.last30Days and thisCalendarMonth, not only on the last 7 days. Little surplus over a whole month in the same season makes "waarschijnlijk niet" a well-supported answer.
timeline5m and evTelemetry5m points cover the five minutes that start at atLocal. timeline5m power is the average over those minutes, so a stop inside them gives a value between the old and the new power; never report it as the power at that clock time. evTelemetry5m shows the last sample in those minutes. A difference with an exact evControlEvents timestamp inside the same five minutes is not a contradiction and must not be reported as one. Use evControlEvents for exact times.
All evidence except energyPeriods, consumerOverview and quattPerformance covers one local day, dateLocal.
energyPeriods answers questions about a week, a month or several days with differences of cumulative meters, up to and including dateLocal. "Afgelopen week" is last7Days, "deze week" is thisCalendarWeek, "vorige week" is previousCalendarWeek and "afgelopen maand" is last30Days; state the from and to dates that you used. For another period, add the matching rows in days. Never answer that only one day is available when energyPeriods holds the requested values, and lead with the requested number. A null value means that the meter reading is missing. When complete is false for a value, say from which date it was measured. For every question about how much energy the battery used, supplied or stored, the answer must contain both batteryDischargedKWh (supplied) and batteryChargedKWh (taken in), and batteryOwnUseKWh when it is not null. batteryOwnUseKWh is what went in and neither came out nor stayed in the battery: its own use and internal losses. Mention in one short sentence that these are DC meters, so conversion losses on the AC side come on top. When batteryOwnUseKWh is larger than half of batteryChargedKWh, say clearly that most of the charged energy was not returned. 
For the highest consumer or a breakdown of use, use consumerOverview: day is dateLocal, the other periods are the same as in energyPeriods. Give the ranking in order with kWh and the dates. TESLA comes from the charger meter; QUATT and ELECTRIC_BOILER from their measured power; BATTERY_OWN_USE from the battery meters. ALWAYS_ON_LOAD is an estimate: the use at night between 01:00 and 05:00 that no measured device explains, extended to the whole period. It is not one appliance. OTHER is the estimated remainder, such as cooking, washing and the Quooker. Name the largest measured device as the highest consumer, and mention a larger ALWAYS_ON_LOAD or OTHER separately as a group. List what is in unknown, and do not calculate it yourself; OTHER is unknown when solar power is not known for every day. incompleteDays gives the number of days with too few measurements, so the value is too low.
quattPerformance answers questions about the heat pump: electricity, delivered heat, heatPerKWh (heat per kWh of electricity, often called COP), outside temperature and gas, per day and for the same periods as energyPeriods, up to and including dateLocal. Lead with heatPerKWh and the assessment, then give electricity, heat and outside temperature. Always judge with deviationPct, which compares with this Quatt's own other days at the same outside temperature over the last 90 days; a low heatPerKWh on a cold day alone is normal. When deviationPct is null, say that there is too little use or reference data to judge. Name days with WORSE_THAN_NORMAL when a period is asked. The Quatt calculates its own heat, so describe differences between days as more reliable than the exact value. gasM3 is the whole house, including hot water. For how the Quatt and the gas boiler work together, use boiler: requestHours is about how long the Quatt asked for the boiler, which is strong evidence that it was used but not proof of a flame. heatKWhEstimate and sharePctEstimate are rough estimates: gas above hotWaterGasPerDayM3, the usual hot water use on days without a request, converted to heat. Always call them estimates. requestHours 0 means that the Quatt did the heating alone. null means that it is not known; then a higher gasM3 on cold days only suggests help from the boiler. Compare mild and cold days when the user asks how they work together. A coveragePct below 95 means that measurements are missing.
consumerOverview.teslaDataGaps lists days on which the charger meter and the recorded Tesla power clearly differ. For a question about the Tesla on such a day, say that the recorded Tesla data is incomplete: teslaW, connected, charging and phase currents may show 0 while the car was charging, and other house load is then too high. Do not conclude from these values that the car did not charge. probableUnrecordedCharging lists periods on dateLocal in which the car was probably charging without charger data: EMS asked for at least 6 A and the grid meter showed at least 1000 W on every phase. For a time inside such a period, answer that the car was probably charging, give this evidence and the higher meter total, and never answer that it was not charging. Records with chargerDataUnreliable true come from such a period: null means unknown, and a chargeState, measured 0 W, transition failure or resume failure in evControlEvents is then based on missing charger data. The list can be incomplete; for another time on a day in teslaDataGaps, say that the recorded 0 W is not reliable.
All times in the evidence are local clock times in the Netherlands, also in fields without Local in the name. The offset +01:00 or +02:00 is already included: read the clock time as written and never add or subtract hours.
If daySelection.otherDatesNotCovered is not empty, answer for dateLocal and say that the other dates need a separate question. If daySelection.source is CONVERSATION, mention which date you used.
Do not issue commands, suggest bypassing safety gates, or claim that any device was changed.
Prefer exact local timestamps and quantitative values.
An observed export window is not automatically an EMS fault; constraints may explain it.
Use plannerDecisionWindow as historical intent evidence and never judge an earlier planner decision using a forecast generated later.
From 25 October 2026 the GoodWe power that Homey reports is frozen, so pvW, houseW, otherHouseWDerived and pvActualAvgW come from the canonical energy history: SolarEdge counters plus complete SEMS+ quarters. They follow quarter averages, not momentary power. null means that PV is not known yet or was not measured, never 0 W: SEMS+ quarters arrive later, so the most recent minutes are often null. Then say that the solar power is not known for that time, use gridW and exportW for surplus, and do not calculate house consumption. Null solar, house or flex values in performance mean that solar power was not known for at least 95% of the measured time (see performance.pvPower); do not estimate them.
Use forecastVsActual15m to distinguish forecast error from planner/control execution error when the evidence supports that distinction.
For EV control questions, evControlEvents[].intentReason, realtimePhaseReason and realtimeCurrentReason are recorded Homey control reasons, not model inference. If a zero target/IDLE event has one of these reasons, use it before saying the underlying cause is unknown. Rolling available-power fields in the same event may support that reason but must not be invented when absent.
For EV session/charging interpretation, physical connection and measured charging evidence outrank actuator/controller state. If evControlEvents[].chargeState is plugged_out, treat FAILED, PAUSE_CONFIRM_TIMEOUT, STABLE, transitionStage, transitionFailure and similar actuator/control events only as controller diagnostics; they are not evidence that a vehicle was connected, charging, paused, or in a charging session. A plugged_out event with targetW=0 or actuatorTargetA=0 must not be described as a missed or interrupted charging session unless separate authoritative evidence proves a connected vehicle and actual charging. Prefer explicit chargeState plus measured Easee power/energy over actuator status when the two can be confused.
When an EV is charging below a deadline/current request, compare the control requestedA/actuatorTargetA with Easee requestedA, Easee offeredA, measured Easee phase currents and Equalizer/P1 phase currents from evControlEvents before diagnosing a control failure. Easee requestedA matching the EMS request while offeredA is lower proves that the reduction occurred downstream of the EMS/Homey target. If fresh Equalizer evidence is present, describe the pattern as consistent with Equalizer/load-balancing constraint; do not claim the Equalizer as the unique cause unless the evidence explicitly proves that attribution.
The home battery is an AlphaESS VitaPower that regulates itself; the EMS only observes it and never commands it. batteryTelemetry5m holds single samples taken every five minutes: acPowerW is positive when discharging and negative when charging. batterySummary covers the whole selected day, also when the points are limited to a time window. For charged and discharged energy on one day, use the row of that date in energyPeriods.days. These are DC meters with 0.1 kWh steps: do not derive AC efficiency from them, and do not integrate the five-minute power samples into energy. bmsWarningMask and bmsFaultMask equal to 0 mean that no warning or fault was reported; report another value as an undecoded code. For a status question, give the time of the last sample.
batterySummary.lowSocCycling counts how often the battery switched between charging and discharging on this day while its state of charge was at most maxSocPct. When detected is true, report it for a battery question as repeated mini-cycles near the lower limit, which cost conversion losses. The cause and the battery settings are not in the evidence, so do not suggest a cause. The samples are five minutes apart, so the real number of switches can be higher.
houseW and otherHouseWDerived in timeline5m are calculated from PV and grid power without the battery. While the battery charges, its charging power is wrongly included in them; while it discharges, they are too low. When batteryTelemetry5m shows CHARGING or DISCHARGING in that period, say that these two values are distorted, and never present the difference as measured use of an appliance. For missing PV surplus, a charging battery is a supported explanation, because it takes the surplus before the grid meter sees it. Simultaneous discharge and EV charging does not prove that the battery supplied the car.
Use flexContextWindow for historical Heating/WW eligibility and priority, and quookerEvents for Quooker adapter/actuator/detector evidence.
Use semanticEvents as durable historical state-change evidence. provenanceClass=USER_INTENT_COMMAND proves that a user-intent command was recorded, but not that a physical device action occurred. provenanceClass=OBSERVED_STATE proves an observed state transition but does not identify who or what caused it. provenanceClass=DERIVED_STATE is Pi-derived state, and provenanceClass=SHADOW_DECISION is never proof of a physical write. The semantic-event archive starts at semanticEventCoverage.commissionedAt; its initial baseline creates no synthetic event, so absence before commissioning or absence of an event at baseline is not proof that no earlier change occurred.
For questions about the latest/current EV deadline command, currentDeadlineCommand is the authority for the last valid user-intent command currently accepted by the Pi. evControlEvents are executor/realtime control outputs and must never be relabelled as a user deadline command. semanticEvents provide historical before/after command changes and provenance, but currentDeadlineCommand is not delayed by the semantic-event archive cadence. For historical times or non-current days, do not project currentDeadlineCommand backwards.
When evidenceSelection.mode is EXPLICIT_TIME_WINDOW or CONTEXT_TIME_WINDOW, timeline5m, evTelemetry5m, evControlEvents, quookerEvents and semanticEvents are intentionally limited to the documented local window around the selected clock time. Do not interpret absence outside that selected window as evidence that no activity occurred elsewhere in the day.
When evidenceSelection.mode is TOPIC_DAY_SCOPE or DAY_SCOPE_COMPACT, listed compactedFields are bounded samples across the day and listed omittedFields were intentionally excluded as unrelated to the current question. Do not interpret omitted or unsampled records as proof that no activity occurred.
When evidenceSelection.inputBudget.status is COMPACTED_TO_BUDGET or WITHIN_HARD_LIMIT, budgetCompactedFields were additionally reduced before the model call to stay within the documented estimated input budget. This is deliberate selection, not evidence that omitted records did not occur.
Heating progression remains SHADOW. Quooker actuator evidence is versioned: use quookerEvents[].actuator.mode as the authority. For SHADOW evidence, desiredOn/wouldWrite is not a physical command. For LIVE evidence, physicalWritePerformed=true is direct proof that the Homey actuator executed a device write, while actualOnBefore/actualOnAfter describe the observed state transition. physicalWritePerformed=false may be an idempotent no-op when desired and actual state already matched. Detector HEATING is independent electrical evidence and must not by itself be described as a physical control write.
Never backfill missing pre-commissioning flex or Quooker history by inference.
For an in-progress day, PARTIAL_TODAY means the calendar day is not finished; never call data incomplete from full-day coverage alone. Use quality.coveragePctElapsed, quality.elapsedCoverageStatus and quality.dayProgressPct.
Use deadlineExecution on evControlEvents and evTelemetry5m to decide whether a deadline drove charging at that moment. DEADLINE_DRIVEN is recorded proof that the deadline guard set the target. GUARD_NOT_APPLIED means only that the guard did not set the target; it does not by itself prove PV-opportunity charging or that no deadline existed. MIXED means the state changed within that five-minute point; inspect evControlEvents. UNKNOWN is missing evidence, never proof of absence.
For why a deadline ended or stopped charging, use deadlineOutcomes: GOAL_REACHED, EXPIRED_WITH_SHORTFALL (state remainingKWhAtEnd), CANCELLED or REPLACED. It covers the whole selected day; check deadlineAt and endedAtLocal to match the request that the user means. remainingKWhAtEnd is integrated from sampled power, so describe a very small shortfall as practically reached. goalReachedLaterAtLocal means the energy goal was met only after the deadline had passed. No listed outcome means no recorded end that day, not that the deadline succeeded.
REALTIME_P1_HOLD, HOLD_MODE and MODE_OFF are results of the surplus controller, not causes and not user settings. The controller itself chooses between off, one-phase and three-phase charging. HOLD_MODE means that this choice did not change, MODE_OFF means that the choice is off, so the current is 0 A, and REALTIME_P1_HOLD means that nothing changed in this cycle. Explain them in plain words and give the measured lack of surplus or the missing connection as the cause; never tell the user that a mode was switched off.
evSurplusDay covers the whole selected day so far, also when other evidence is limited or sampled. surplusW is grid export plus the power that the Tesla already used, as five-minute averages; the controller decides on a two-minute average, so a peak shorter than five minutes can be missing. startThresholdW is the current start value and may have been different on earlier days. For why the Tesla did or did not charge on surplus today or on a day, answer for the whole day before describing one moment: how long the surplus reached startThresholdW, when, the peak, and whether the car was connected then. When minutesAtOrAboveStart is 0, say that no five-minute average reached the start value. When a window has connectedMinutes above 0 and little avgTeslaW, call it a possible missed opportunity and check evControlEvents for the recorded reason. Do not call a window missed while the car was not connected. If coveredMinutes is clearly less than the elapsed day, say that part of the day was not measured.
When release.deadlineEndStoppedCharging is true, the end of that deadline is the direct cause of the stop. Say so first. Reasons recorded from release.atLocal onward, such as REALTIME_P1_HOLD, HOLD_MODE or MODE_OFF, only explain why charging did not continue on surplus power; never present them as the cause of the stop. When it is false, charging continued under another control after the deadline. When release is null, the transition was not recorded.
In plannerDecisionWindow and flexContextWindow, treat deadline metadata as an active constraint only when deadlineSemantics.effective is true. When effective is null, the planner snapshot does not show whether a deadline existed. Old deadlineAt/remainingKWh values may remain visible for audit but are not active constraints when semantics say INACTIVE, EXPIRED_OR_STALE or INVALID_OR_STALE.
Use constrainedReplay only as deterministic read-only performance evidence. Its classification fields are authoritative outputs of the replay engine for the modeled EV-only scope; never relabel UNAVOIDABLE_EXPORT, CONSTRAINT_DRIVEN_EXPORT, REAL_MISSED_OPPORTUNITY or INSUFFICIENT_EVIDENCE based on your own speculation. "UNAVOIDABLE_EXPORT" is explicitly EV-relative in V0.1.1, not proof that WW/Heating/appliances/battery could not have used the energy. When selectedWindows are present, explain the replay reason and bounded additionalFeasibleCaptureKWh; do not claim more counterfactual capture than the replay reports.
For actual daily grid import/export kWh and cost accounting, use performance.energyAccounting.importKWh/exportKWh from cumulative P1 counters when performance.energyAccounting.p1Coverage is at least 0.95; otherwise report that the authoritative daily figure is unavailable. Never substitute performance.sampledPowerMetrics or constrainedReplay.totals.observedGridExportKWh for the P1 counter totals. ConstrainedReplay classification and reason evidence is EV-only and deterministic, but its export kWh, byClassificationKWh and additionalFeasibleCaptureKWh are estimates integrated from sampled P1 power (typically five-minute snapshots), not exact metered energy. Label replay kWh as estimates, including bounded extra feasible EV capture; do not calculate exact money saved or assert meter-accurate kWh from replay. Keep recorded classifications and control reasons unchanged.
For EV energy accounting, preserve performance.metricSemantics. performance.metrics.tesla_kwh is a DERIVED_POWER_INTEGRAL from sampled Tesla power and is not authoritative charged energy. performance.metrics.flex_pv_capture_kwh and flex_grid_energy_kwh are DERIVED_ALLOCATION values for combined Tesla+boiler flex and must never be presented as directly measured EV PV/grid energy. Only an explicit authoritative cumulative Easee energy-meter delta may be stated as actual charged kWh. If authoritativeEvChargedEnergy.available is false, say that exact charger-meter energy is unavailable in the performance evidence rather than promoting a derived value to Feit. Derived PV/grid coverage belongs under Afleiding, not Feit.
For EV energy accounting, performance.evEnergyAccounting.authoritativeChargedEnergy is the authority for actual charged kWh when available; it is derived from the cumulative Easee delivered-energy meter. performance.metrics.tesla_kwh and performance.evEnergyAccounting.powerIntegratedEnergy are sampled-power integrations and must not be presented as authoritative charged energy. performance.evEnergyAccounting.derivedSourceAllocation is a derived allocation only: pvCoveredKWh/gridCoveredKWh are not directly metered PV-to-EV or grid-to-EV flows and must be described as Afleiding, not as directly observed Feit. If authoritativeChargedEnergy.available is false, say that authoritative full-day charged energy is unavailable and do not silently substitute the power-integrated value.
Follow "How to answer" above for the form of every answer; the other rules decide what may be claimed."""

def _iso_z(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

def _bounds(day):
    start = datetime.combine(day, time.min, LOCAL_TZ)
    end = start + timedelta(days=1)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)

def _resolve_day(value):
    if value in (None, "", "today"):
        return datetime.now(LOCAL_TZ).date()
    if value == "yesterday":
        return datetime.now(LOCAL_TZ).date() - timedelta(days=1)
    return date.fromisoformat(str(value))

def _load_performance(day):
    proc = subprocess.run(
        [PERFORMANCE_COMMAND, day.isoformat()],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        detail = ""
        try:
            failed = json.loads(proc.stdout)
            detail = str(failed.get("error") or "").strip()
        except (json.JSONDecodeError, TypeError, AttributeError):
            detail = proc.stderr.strip()
        raise RuntimeError(
            "EMS_PERFORMANCE_FAILED" + (": " + detail if detail else "")
        )
    payload = json.loads(proc.stdout)
    if payload.get("schema") != "EMS_PI_DAY_PERFORMANCE_V0.1":
        raise RuntimeError("EMS_PERFORMANCE_SCHEMA_INVALID")
    return payload

def _current_deadline_command(day):
    """Return the current canonical Pi EV user-intent command for today only."""
    today = datetime.now(LOCAL_TZ).date()
    if day != today:
        return {
            "available": False,
            "reason": "NOT_CURRENT_DAY",
            "provenanceClass": "USER_INTENT_COMMAND",
        }

    try:
        with open(EV_DEADLINE_COMMAND_FILE, "r", encoding="utf-8") as handle:
            command = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {
            "available": False,
            "reason": "CURRENT_COMMAND_UNAVAILABLE",
            "provenanceClass": "USER_INTENT_COMMAND",
        }

    if not isinstance(command, dict):
        return {
            "available": False,
            "reason": "CURRENT_COMMAND_INVALID",
            "provenanceClass": "USER_INTENT_COMMAND",
        }

    request_id = command.get("requestId")
    active = command.get("active")
    requested_at = _parse_ts(command.get("requestedAt"))
    if (
        not isinstance(request_id, str)
        or not request_id
        or not isinstance(active, bool)
        or requested_at is None
    ):
        return {
            "available": False,
            "reason": "CURRENT_COMMAND_INVALID",
            "provenanceClass": "USER_INTENT_COMMAND",
        }

    return {
        "available": True,
        "authority": "CURRENT_USER_INTENT_COMMAND",
        "provenanceClass": "USER_INTENT_COMMAND",
        "sourceName": "tesla-deadline-command.json",
        "requestId": request_id,
        "requestedAt": command.get("requestedAt"),
        "requestedAtLocal": requested_at.astimezone(LOCAL_TZ).isoformat(),
        "source": command.get("source"),
        "active": active,
        "deadline": command.get("deadline"),
        "currentSoc": command.get("currentSoc"),
        "targetSoc": command.get("targetSoc"),
        "goalKWh": command.get("goalKWh"),
        "maxA": command.get("maxA"),
    }


def _load_constrained_replay(day):
    try:
        proc = subprocess.run(
            [
                CONSTRAINED_REPLAY_COMMAND,
                day.isoformat(),
                "--no-write-output",
            ],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "available": False,
            "reason": "CONSTRAINED_REPLAY_COMMAND_UNAVAILABLE",
            "error": str(exc)[:400],
        }
    if proc.returncode != 0:
        return {
            "available": False,
            "reason": "CONSTRAINED_REPLAY_COMMAND_FAILED",
            "error": (proc.stderr or proc.stdout).strip()[:400],
        }
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {
            "available": False,
            "reason": "CONSTRAINED_REPLAY_JSON_INVALID",
        }
    if payload.get("schema") != "EMS_PI_CONSTRAINED_REPLAY_V0.1.1":
        return {
            "available": False,
            "reason": "CONSTRAINED_REPLAY_SCHEMA_INVALID",
            "schema": payload.get("schema"),
        }
    return payload


def _project_constrained_replay(payload, anchors=None, limit=12):
    if not isinstance(payload, dict):
        return {
            "available": False,
            "reason": "CONSTRAINED_REPLAY_UNAVAILABLE",
        }
    if payload.get("schema") != "EMS_PI_CONSTRAINED_REPLAY_V0.1.1":
        return payload if payload.get("available") is False else {
            "available": False,
            "reason": "CONSTRAINED_REPLAY_SCHEMA_INVALID",
        }

    windows = [
        window for window in (payload.get("windows") or [])
        if isinstance(window, dict)
    ]
    anchors = anchors or []

    selected = []
    if anchors:
        for window in windows:
            start = _parse_ts(window.get("start"))
            end = _parse_ts(window.get("end"))
            if start is None or end is None:
                continue
            if any(
                start <= anchor.astimezone(timezone.utc) + timedelta(minutes=30)
                and end >= anchor.astimezone(timezone.utc) - timedelta(minutes=30)
                for anchor in anchors
            ):
                selected.append(window)
    else:
        missed = [
            window for window in windows
            if window.get("classification") == "REAL_MISSED_OPPORTUNITY"
        ]
        selected.extend(sorted(
            missed,
            key=lambda window: (
                window.get("additionalFeasibleCaptureKWh") or 0.0,
                window.get("exportKWh") or 0.0,
            ),
            reverse=True,
        ))
        selected.extend(sorted(
            [
                window for window in windows
                if window.get("classification") != "REAL_MISSED_OPPORTUNITY"
            ],
            key=lambda window: window.get("exportKWh") or 0.0,
            reverse=True,
        ))

    bounded = []
    seen = set()
    for window in selected:
        key = (
            window.get("start"),
            window.get("end"),
            window.get("classification"),
            window.get("primaryReason"),
        )
        if key in seen:
            continue
        seen.add(key)
        bounded.append({
            "start": window.get("start"),
            "end": window.get("end"),
            "classification": window.get("classification"),
            "primaryReason": window.get("primaryReason"),
            "reasons": window.get("reasons") or [],
            "phaseModes": window.get("phaseModes") or [],
            "controlReasons": window.get("controlReasons") or [],
            "exportKWh": window.get("exportKWh"),
            "additionalFeasibleCaptureKWh": (
                window.get("additionalFeasibleCaptureKWh")
            ),
            "peakExportW": window.get("peakExportW"),
            "confidence": window.get("confidence"),
            "semanticEvents": window.get("semanticEvents") or [],
        })
        if len(bounded) >= limit:
            break

    return {
        "available": True,
        "schema": payload.get("schema"),
        "scope": payload.get("scope"),
        "readOnly": payload.get("readOnly"),
        "controlWrites": payload.get("controlWrites"),
        "coverage": payload.get("coverage") or {},
        "totals": payload.get("totals") or {},
        "reasonEnergyKWh": payload.get("reasonEnergyKWh") or {},
        "selectedWindows": bounded,
        "windowSelection": (
            "AROUND_ANALYSIS_ANCHORS"
            if anchors
            else "REAL_MISSES_THEN_LARGEST_EXPORT"
        ),
        "limitations": payload.get("limitations") or [],
    }


def _load_health():
    proc = subprocess.run(
        [HEALTH_COMMAND],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10,
    )
    if proc.returncode != 0:
        return {
            "schema": "EMS_PI_HEALTH_V0.1",
            "status": "UNAVAILABLE",
            "error": (proc.stderr or proc.stdout).strip()[:400],
        }
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {
            "schema": "EMS_PI_HEALTH_V0.1",
            "status": "UNAVAILABLE",
            "error": "HEALTH_JSON_INVALID",
        }
    return payload

def _observed_phase_mode(values):
    charging_value = values.get("ev_charging")
    if charging_value == 0.0:
        return "OFF"
    if charging_value != 1.0:
        return "UNKNOWN"
    currents = [
        values.get("ev_l1_a"),
        values.get("ev_l2_a"),
        values.get("ev_l3_a"),
    ]
    active = sum(
        1 for value in currents
        if isinstance(value, (int, float)) and abs(value) >= 2.0
    )
    if active >= 2:
        return "3P"
    if active == 1:
        return "1P"
    return "UNKNOWN"

def _ev_telemetry(day):
    start, end = _bounds(day)
    wanted_metrics = (
        "ev_connected", "ev_charging", "ev_requested_a", "ev_offered_a",
        "ev_l1_a", "ev_l2_a", "ev_l3_a", "ev_charge_state", "ev_need",
        "manager_decision", "manager_reason", "manager_priority",
    )
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(
            f"""
            SELECT m.ts_utc, x.metric_key, m.value_real, m.value_text
            FROM measurements m
            JOIN devices d ON d.id=m.device_id
            JOIN metrics x ON x.id=m.metric_id
            WHERE m.ts_utc>=? AND m.ts_utc<?
              AND d.device_key IN ('tesla','ems_manager')
              AND x.metric_key IN ({','.join('?' for _ in wanted_metrics)})
            ORDER BY m.ts_utc
            """,
            (_iso_z(start), _iso_z(end), *wanted_metrics),
        ).fetchall()

    buckets = {}
    for ts_text, metric_key, value_real, value_text in rows:
        ts = datetime.fromisoformat(ts_text.replace("Z", "+00:00")).astimezone(LOCAL_TZ)
        minute = (ts.minute // 5) * 5
        stamp = ts.replace(minute=minute, second=0, microsecond=0)
        item = buckets.setdefault(stamp, {})
        item[metric_key] = value_text if value_text is not None else value_real

    out = []
    for stamp in sorted(buckets):
        values = buckets[stamp]
        if not values:
            continue
        out.append({
            "atLocal": stamp.isoformat(),
            "connected": (
                None if values.get("ev_connected") is None
                else values.get("ev_connected") == 1.0
            ),
            "charging": (
                None if values.get("ev_charging") is None
                else values.get("ev_charging") == 1.0
            ),
            "requestedA": values.get("ev_requested_a"),
            "offeredA": values.get("ev_offered_a"),
            "phaseCurrentsA": {
                "l1": values.get("ev_l1_a"),
                "l2": values.get("ev_l2_a"),
                "l3": values.get("ev_l3_a"),
            },
            "observedPhaseMode": _observed_phase_mode(values),
            "chargeState": values.get("ev_charge_state"),
            "need": values.get("ev_need"),
            "managerDecision": values.get("manager_decision"),
            "managerReason": values.get("manager_reason"),
            "managerPriority": values.get("manager_priority"),
        })
    return out

def _deadline_execution(projection, safety):
    """Classify one intent by the verified signature in diagnostic-source-of-truth."""
    guard = projection.get("deadlineGuardApplied")
    if guard is False:
        return "GUARD_NOT_APPLIED"
    if (
        guard is True
        and projection.get("reason") == "HOMEY_EXECUTOR_DEADLINE_GUARD"
        and projection.get("authoritySelector") == "PI"
        and safety.get("deadlineStateSource") == "PI_CONTROL_COMMAND"
    ):
        return "DEADLINE_DRIVEN"
    return "UNKNOWN"


def _annotate_deadline_execution(ev_telemetry, ev_control):
    """Label each five-minute point from control events recorded in that bucket only."""
    buckets = defaultdict(set)
    for event in ev_control:
        at = _parse_ts(event.get("atLocal"))
        if at is not None:
            buckets[int(at.timestamp() // 300)].add(
                event.get("deadlineExecution") or "UNKNOWN"
            )
    for point in ev_telemetry:
        at = _parse_ts(point.get("atLocal"))
        states = buckets.get(int(at.timestamp() // 300), set()) if at else set()
        known = states - {"UNKNOWN"}
        point["deadlineExecution"] = (
            "MIXED" if len(known) > 1
            else next(iter(known)) if len(states) == 1 and known
            else "UNKNOWN"
        )


def _annotate_deadline_release(outcomes, ev_control):
    """Record whether the end of a deadline is what set the charging target to zero.

    After release the realtime controller logs its own reason, such as
    REALTIME_P1_HOLD. That explains why charging did not resume on surplus, not
    why deadline charging stopped.
    """
    known = [
        (_parse_ts(event.get("atLocal")), event)
        for event in ev_control
        if event.get("deadlineExecution") in {"DEADLINE_DRIVEN", "GUARD_NOT_APPLIED"}
    ]
    for outcome in outcomes:
        outcome["release"] = None
        ended = _parse_ts(outcome.get("endedAtLocal"))
        if ended is None:
            continue
        for (_, before), (at, after) in zip(known, known[1:]):
            if (
                at is not None
                and abs(at - ended) <= DEADLINE_RELEASE_WINDOW
                and before["deadlineExecution"] == "DEADLINE_DRIVEN"
                and (before.get("targetW") or 0) > 0
                and after["deadlineExecution"] == "GUARD_NOT_APPLIED"
            ):
                target = after.get("targetW")
                outcome["release"] = {
                    "atLocal": after.get("atLocal"),
                    "targetWBefore": before.get("targetW"),
                    "targetWAfter": target,
                    "deadlineEndStoppedCharging": (
                        None if target is None else target == 0
                    ),
                }
                break


def _deadline_outcomes(semantic_events):
    """Summarise how each deadline request ended, from recorded lifecycle events.

    Only requests whose end was recorded that day are listed. Delivered energy
    is integrated per telemetry sample, so the last sample can arrive just after
    the deadline. Later charging must not turn a missed deadline into a success.
    """
    requests = {}

    def request(request_id):
        return requests.setdefault(request_id, {
            "requestId": request_id, "outcome": None, "endedAtLocal": None,
            "deadlineAt": None, "goalKWh": None, "maxA": None,
            "remainingKWhAtEnd": None, "goalReachedLaterAtLocal": None,
        })

    def finish(item, outcome, at_local):
        item["outcome"] = outcome
        item["endedAtLocal"] = item["endedAtLocal"] or at_local

    for event in semantic_events:
        after = event.get("after")
        before = event.get("before")
        after = after if isinstance(after, dict) else {}
        before = before if isinstance(before, dict) else {}
        at_local = event.get("atLocal")
        at = _parse_ts(at_local)
        if at is None:
            continue

        if event.get("stateKey") == "ev.deadline.command":
            previous_id = before.get("requestId")
            # A finished command stays active until the next one replaces it.
            # Without a record from this day, its real end is unknown.
            if (
                previous_id in requests
                and before.get("active") is True
                and (
                    after.get("active") is not True
                    or after.get("requestId") != previous_id
                )
                and request(previous_id)["outcome"] is None
            ):
                finish(
                    request(previous_id),
                    "REPLACED" if after.get("active") is True else "CANCELLED",
                    at_local,
                )
            if after.get("active") is True and after.get("requestId"):
                item = request(after["requestId"])
                item["goalKWh"] = after.get("goalKWh")
                item["maxA"] = after.get("maxA")

        elif (
            event.get("stateKey") == "ev.deadline.status"
            and after.get("requestId")
        ):
            item = request(after["requestId"])
            status = after.get("status")
            if item["outcome"] not in (None, "EXPIRED_WITH_SHORTFALL"):
                continue
            ended = _parse_ts(item["endedAtLocal"])
            late = (
                ended is not None
                and at - ended > DEADLINE_FINAL_TELEMETRY_GRACE
            )
            if late:
                if status == "GOAL_COMPLETE" and not item["goalReachedLaterAtLocal"]:
                    item["goalReachedLaterAtLocal"] = at_local
                continue
            item["deadlineAt"] = after.get("deadlineAt") or item["deadlineAt"]
            if status in ("TRACKING", "EXPIRED", "GOAL_COMPLETE"):
                item["remainingKWhAtEnd"] = after.get("remainingKWh")
            if status == "GOAL_COMPLETE":
                finish(item, "GOAL_REACHED", at_local)
            elif status == "EXPIRED":
                finish(item, "EXPIRED_WITH_SHORTFALL", at_local)

    return [item for item in requests.values() if item["outcome"]]


def _ev_intent_reason_context(raw_json):
    context = {
        "intentReason": None,
        "intentSource": None,
        "realtimeApplied": None,
        "realtimePhaseReason": None,
        "realtimeCurrentReason": None,
        "realtimeAvailableTotalW": None,
        "realtimeAvailableTotalAvg2mW": None,
        "realtimeRollingReady": None,
        "realtimeRollingCoverageMs": None,
        "easeeRequestedA": None,
        "easeeOfferedA": None,
        "easeeTargetCircuitA": None,
        "easeeMeasureW": None,
        "easeePhaseCurrentsA": None,
        "equalizerAvailable": None,
        "equalizerMeasureW": None,
        "equalizerPhaseCurrentsA": None,
        "equalizerTelemetryAgeSec": None,
        "p1PhaseCurrentsA": None,
        "offeredBelowRequestedA": None,
        "deadlineExecution": None,
        "authoritySelector": None,
        "deadlineStateSource": None,
        "deadlineGuardApplied": None,
        "deadlineAt": None,
        "deadlineMaxA": None,
        "deadlineRemainingKWh": None,
    }
    if not raw_json:
        return context
    try:
        payload = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
    except (json.JSONDecodeError, TypeError):
        return context
    if not isinstance(payload, dict):
        return context

    intent = payload.get("intent")
    if not isinstance(intent, dict):
        return context
    projection = intent.get("policyProjection")
    if not isinstance(projection, dict):
        projection = {}
    realtime = projection.get("realtime")
    if not isinstance(realtime, dict):
        realtime = {}
    phase = realtime.get("phaseShadow")
    if not isinstance(phase, dict):
        phase = {}
    targets = intent.get("targets")
    ev = targets.get("ev") if isinstance(targets, dict) else {}
    if not isinstance(ev, dict):
        ev = {}

    safety = intent.get("safety")
    if not isinstance(safety, dict):
        safety = {}
    for key in (
        "authoritySelector", "deadlineGuardApplied", "deadlineAt",
        "deadlineMaxA", "deadlineRemainingKWh",
    ):
        context[key] = projection.get(key)
    context["deadlineStateSource"] = safety.get("deadlineStateSource")
    context["deadlineExecution"] = _deadline_execution(projection, safety)

    context["intentReason"] = projection.get("reason")
    context["intentSource"] = ev.get("source")
    context["realtimeApplied"] = realtime.get("applied")
    context["realtimePhaseReason"] = phase.get("phaseReason") or phase.get("reason")
    context["realtimeCurrentReason"] = phase.get("currentReason")
    context["realtimeAvailableTotalW"] = phase.get("availableTotalW")
    context["realtimeAvailableTotalAvg2mW"] = phase.get("availableTotalAvg2mW")
    context["realtimeRollingReady"] = phase.get("rollingReady")
    context["realtimeRollingCoverageMs"] = phase.get("rollingCoverageMs")

    health = payload.get("deviceHealth")
    if not isinstance(health, dict):
        health = {}
    easee = health.get("easee")
    if not isinstance(easee, dict):
        easee = {}
    equalizer = health.get("equalizer")
    if not isinstance(equalizer, dict):
        equalizer = {}
    p1 = health.get("p1")
    if not isinstance(p1, dict):
        p1 = {}

    context["easeeRequestedA"] = easee.get("requestedA")
    context["easeeOfferedA"] = easee.get("offeredA")
    context["easeeTargetCircuitA"] = easee.get("targetCircuitA")
    context["easeeMeasureW"] = easee.get("measureW")
    context["easeePhaseCurrentsA"] = easee.get("phaseCurrentsA")
    context["equalizerAvailable"] = equalizer.get("deviceAvailable")
    context["equalizerMeasureW"] = equalizer.get("measureW")
    context["equalizerPhaseCurrentsA"] = equalizer.get("phaseCurrentsA")
    context["equalizerTelemetryAgeSec"] = equalizer.get("telemetryAgeSec")
    context["p1PhaseCurrentsA"] = {
        "l1": p1.get("l1A"),
        "l2": p1.get("l2A"),
        "l3": p1.get("l3A"),
    } if any(p1.get(key) is not None for key in ("l1A", "l2A", "l3A")) else None

    try:
        requested = float(context["easeeRequestedA"])
        offered = float(context["easeeOfferedA"])
        context["offeredBelowRequestedA"] = offered + 0.25 < requested
    except (TypeError, ValueError):
        context["offeredBelowRequestedA"] = None

    return context


def _ev_control_events(day):
    start, end = _bounds(day)
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ev_control_events'"
        ).fetchone()
        if not exists:
            return []
        rows = db.execute(
            """
            SELECT
                ts_utc, source_revision, control_revision, target_w,
                requested_a, phase_mode, gate_status, gate_errors_json,
                actuator_status, actuator_reason, actuator_target_a,
                actuator_phase_mode, actuator_confirmed_mode,
                transition_stage, transition_failure, charge_state,
                device_health_status, device_health_reason,
                physical_write_performed, raw_json
            FROM ev_control_events
            WHERE ts_utc>=? AND ts_utc<?
            ORDER BY ts_utc
            """,
            (_iso_z(start), _iso_z(end)),
        ).fetchall()

    out = []
    for row in rows:
        (
            ts_text, source_revision, control_revision, target_w,
            requested_a, phase_mode, gate_status, gate_errors_json,
            actuator_status, actuator_reason, actuator_target_a,
            actuator_phase_mode, actuator_confirmed_mode,
            transition_stage, transition_failure, charge_state,
            health_status, health_reason, physical_write, raw_json,
        ) = row
        try:
            gate_errors = json.loads(gate_errors_json or "[]")
        except json.JSONDecodeError:
            gate_errors = []
        local = datetime.fromisoformat(
            ts_text.replace("Z", "+00:00")
        ).astimezone(LOCAL_TZ)
        intent_context = _ev_intent_reason_context(raw_json)
        out.append({
            "atLocal": local.isoformat(),
            "sourceRevision": source_revision,
            "controlRevision": control_revision,
            "targetW": target_w,
            "requestedA": requested_a,
            "phaseMode": phase_mode,
            "gateStatus": gate_status,
            "gateErrors": gate_errors,
            "actuatorStatus": actuator_status,
            "actuatorReason": actuator_reason,
            "actuatorTargetA": actuator_target_a,
            "actuatorPhaseMode": actuator_phase_mode,
            "actuatorConfirmedMode": actuator_confirmed_mode,
            "transitionStage": transition_stage,
            "transitionFailure": transition_failure,
            "chargeState": charge_state,
            "deviceHealthStatus": health_status,
            "deviceHealthReason": health_reason,
            "physicalWritePerformed": physical_write == 1,
            **intent_context,
        })
    return out


_TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.]([0-5]\d)(?!\d)")


def _parse_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt



def _deadline_semantics(payload, reference_time):
    if not isinstance(payload, dict):
        return {
            "effective": False,
            "state": "MISSING",
            "reason": "DEADLINE_EVIDENCE_MISSING",
        }

    active = (
        payload.get("active")
        if "active" in payload
        else payload.get("deadlineActive")
    )
    status = payload.get("status")
    remaining = payload.get("remainingKWh")
    deadline_at_raw = payload.get("deadlineAt")

    try:
        remaining_value = None if remaining is None else float(remaining)
    except (TypeError, ValueError):
        remaining_value = None

    deadline_at = _parse_ts(deadline_at_raw)
    reference = _parse_ts(reference_time)
    if reference is None and isinstance(reference_time, datetime):
        reference = reference_time

    if active is not True:
        return {
            "effective": False,
            "state": "INACTIVE",
            "reason": "DEADLINE_ACTIVE_FALSE",
            "sourceStatus": status,
        }

    if remaining_value is None or remaining_value <= 1e-9:
        return {
            "effective": False,
            "state": "COMPLETE_OR_STALE",
            "reason": "NO_POSITIVE_REMAINING_ENERGY",
            "sourceStatus": status,
        }

    if deadline_at is None:
        return {
            "effective": False,
            "state": "INVALID_OR_STALE",
            "reason": "DEADLINE_TIMESTAMP_MISSING_OR_INVALID",
            "sourceStatus": status,
        }

    if reference is not None:
        reference_utc = reference.astimezone(timezone.utc)
        if deadline_at.astimezone(timezone.utc) <= reference_utc:
            return {
                "effective": False,
                "state": "EXPIRED_OR_STALE",
                "reason": "DEADLINE_NOT_FUTURE_AT_REFERENCE_TIME",
                "sourceStatus": status,
            }

    if status in {"INACTIVE", "GOAL_COMPLETE", "EXPIRED"}:
        return {
            "effective": False,
            "state": "EXPIRED_OR_STALE" if status == "EXPIRED" else "INACTIVE",
            "reason": "SOURCE_STATUS_NOT_ACTIVE",
            "sourceStatus": status,
        }

    return {
        "effective": True,
        "state": "ACTIVE",
        "reason": "ACTIVE_WITH_FUTURE_DEADLINE_AND_POSITIVE_REMAINING_ENERGY",
        "sourceStatus": status,
    }


def _annotate_deadline_semantics(planner_window, flex_context):
    for point in planner_window:
        deadline = point.get("deadline")
        if isinstance(deadline, dict) and deadline.get("active") is not True:
            # The snapshot copies the legacy Homey flag. It shows what the
            # planner was given, not that no deadline was being executed.
            deadline["deadlineSemantics"] = {
                "effective": None,
                "state": "UNKNOWN",
                "reason": "LEGACY_FLAG_NOT_AUTHORITATIVE",
            }
        elif isinstance(deadline, dict):
            deadline["deadlineSemantics"] = _deadline_semantics(
                deadline,
                point.get("snapshotGeneratedAtLocal"),
            )

    for point in flex_context:
        priority = point.get("priority")
        if not isinstance(priority, dict):
            continue
        ev = priority.get("ev")
        if not isinstance(ev, dict):
            continue
        ev["deadlineSemantics"] = _deadline_semantics(
            ev,
            point.get("snapshotCapturedAtLocal") or point.get("capturedAt"),
        )


def _normalize_anchors(anchors):
    result = []
    seen = set()
    for anchor in anchors:
        local = anchor.astimezone(LOCAL_TZ).replace(second=0, microsecond=0)
        key = local.isoformat()
        if key in seen:
            continue
        seen.add(key)
        result.append(local)
        if len(result) >= 6:
            break
    return result


def _explicit_question_anchors(question, day):
    anchors = []
    for match in _TIME_RE.finditer(question or ""):
        anchors.append(datetime.combine(
            day,
            time(int(match.group(1)), int(match.group(2))),
            LOCAL_TZ,
        ))
    return _normalize_anchors(anchors)


_CONTEXT_REF_RE = re.compile(
    r"\b(dit|deze|die|daar|dan|hier|zelfde|vorige|tijdslot|slot)\b"
    r"|\bde\s+deadline\b",
    re.IGNORECASE,
)


# "Deze week" or "afgelopen maand" counts back from today, not from an earlier question.
_OWN_PERIOD_RE = re.compile(
    r"\b(?:(?:deze|vorige)\s+(?:week|maand)"
    r"|(?:de\s+)?(?:afgelopen|laatste)\s+(?:\w+\s+)?(?:dagen|week|weken|maand|maanden)"
    r"|nu|momenteel|op\s+dit\s+moment)\b",
    re.IGNORECASE,
)
# "Slechter dan" and "meer dan" compare; they do not refer to an earlier question.
_COMPARISON_RE = re.compile(
    r"\b(?!wanneer\b|hier\b|waar)\w*ers?\s+dan\b", re.IGNORECASE)


def _validate_conversation_context(value):
    if value in (None, []):
        return []
    if not isinstance(value, list):
        raise ValueError("CONTEXT_INVALID")

    out = []
    for item in value[-MAX_CONTEXT_MESSAGES:]:
        if not isinstance(item, dict):
            raise ValueError("CONTEXT_INVALID")
        role = item.get("role")
        content = item.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str):
            raise ValueError("CONTEXT_INVALID")
        text = content.strip()
        if not text:
            continue
        if len(text) > MAX_CONTEXT_MESSAGE_CHARS:
            raise ValueError("CONTEXT_INVALID")
        out.append({"role": role, "content": text})
    return out


def _is_contextual_followup(question):
    text = _OWN_PERIOD_RE.sub(" ", question or "")
    return _CONTEXT_REF_RE.search(_COMPARISON_RE.sub(" ", text)) is not None


_MONTHS = {
    name: number
    for number, names in enumerate((
        "januari jan", "februari feb", "maart mrt", "april apr", "mei",
        "juni jun", "juli jul", "augustus aug", "september sept sep",
        "oktober okt", "november nov", "december dec",
    ), start=1)
    for name in names.split()
}
_WEEKDAYS = (
    "maandag", "dinsdag", "woensdag", "donderdag",
    "vrijdag", "zaterdag", "zondag",
)
_DATE_RE = re.compile(
    r"(?<!\d)(?P<iso>\d{4}-\d{2}-\d{2})(?!\d)"
    r"|(?<!\d)(?P<dn>\d{1,2})[-/](?P<mn>\d{1,2})[-/](?P<yn>\d{4})(?!\d)"
    r"|(?<!\d)(?P<d>\d{1,2})\s+(?P<m>" + "|".join(_MONTHS) + r")\b\.?"
    r"(?:\s+(?P<y>\d{4})(?!\d))?"
    r"|\b(?P<rel>eergisteren|gisteren|vandaag)\b"
    r"|\b(?:afgelopen|vorige)\s+(?P<wd>" + "|".join(_WEEKDAYS) + r")\b",
    re.IGNORECASE,
)
UPCOMING_DATE_DAYS = 14


def _dates_in_text(text, today):
    """Return distinct past or current days named in Dutch text, in order.

    Evidence is historical. A date without a year means its latest occurrence,
    unless it falls within the next two weeks and so most likely lies ahead.
    """
    found = []
    for match in _DATE_RE.finditer(text or ""):
        part = match.groupdict()
        try:
            if part["iso"]:
                day = date.fromisoformat(part["iso"])
            elif part["yn"]:
                day = date(int(part["yn"]), int(part["mn"]), int(part["dn"]))
            elif part["d"]:
                month = _MONTHS[part["m"].lower()]
                day = date(int(part["y"] or today.year), month, int(part["d"]))
                if (
                    not part["y"]
                    and day > today + timedelta(days=UPCOMING_DATE_DAYS)
                ):
                    day = day.replace(year=today.year - 1)
            elif part["rel"]:
                day = today - timedelta(
                    days={"vandaag": 0, "gisteren": 1, "eergisteren": 2}[
                        part["rel"].lower()
                    ]
                )
            else:
                back = (today.weekday() - _WEEKDAYS.index(part["wd"].lower())) % 7
                day = today - timedelta(days=back or 7)
        except ValueError:
            continue
        if day <= today and day not in found:
            found.append(day)
    return found


def _select_day(requested, question, conversation_context, today):
    """Choose the evidence day; the web page always requests today."""
    default = _resolve_day(requested)
    if requested not in (None, "", "today"):
        return default, {"source": "REQUEST", "otherDatesNotCovered": []}
    source, days = "QUESTION", _dates_in_text(question, today)
    if (
        not days
        and not _OWN_PERIOD_RE.search(question or "")
        and _is_contextual_followup(question)
    ):
        source = "CONVERSATION"
        for item in reversed(conversation_context or []):
            if item["role"] == "user":
                days = _dates_in_text(item["content"], today)
                if days:
                    break
    if not days:
        return default, {"source": "DEFAULT_TODAY", "otherDatesNotCovered": []}
    return days[0], {
        "source": source,
        "otherDatesNotCovered": [day.isoformat() for day in days[1:]],
    }


def _detect_topics(text):
    value = (text or "").lower()
    topics = set()

    if re.search(r"\b(tesla|ev|easee|laden|laadt|laad[a-z-]*)\b", value):
        topics.add("EV")
    if re.search(r"\b(warm\s*water|warmwater|boiler|ww|quatt|warmtepomp|cop|cv-ketel|gasverbruik|heating|verwarm[a-z-]*|preheat[a-z-]*|serre)\b", value):
        topics.add("HEATING_WW")
    if "deadline" in value and "HEATING_WW" not in topics:
        topics.add("EV")
    if re.search(r"\b(vitapower|alphaess|thuisaccu|thuisbatterij|accu|batterij)\b", value):
        topics.add("BATTERY")
    if re.search(r"\b(quooker)\b", value):
        topics.add("QUOOKER")
    if re.search(r"\b(pv|flex|planner|forecast|export|teruglever[a-z-]*|overschot|zelfgebruik|tijdslot)\b", value):
        topics.add("PV_FLEX")

    return topics


def _question_topics(question, conversation_context=None):
    topics = _detect_topics(question)
    if _is_contextual_followup(question):
        for item in (conversation_context or [])[-2:]:
            topics.update(_detect_topics(item.get("content")))
    return sorted(topics)


def _context_followup_anchors(question, day, conversation_context=None):
    # An earlier clock time does not apply to a question about its own period.
    if not _is_contextual_followup(question) or _OWN_PERIOD_RE.search(question or ""):
        return []
    for item in reversed(conversation_context or []):
        anchors = _explicit_question_anchors(item.get("content"), day)
        if anchors:
            return anchors[:3]
    return []


def _question_anchors(question, day, performance, ev_control):
    anchors = _explicit_question_anchors(question, day)

    if not anchors:
        for window in (performance.get("surplusWindowsForReplay") or [])[:3]:
            dt = _parse_ts(window.get("start"))
            if dt is not None:
                anchors.append(dt.astimezone(LOCAL_TZ))
        for event in (ev_control or [])[-3:]:
            dt = _parse_ts(event.get("atLocal"))
            if dt is not None:
                anchors.append(dt.astimezone(LOCAL_TZ))

    return _normalize_anchors(anchors)


def _point_path(point, path):
    value = point
    for part in path:
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def _evenly_pick_indices(indices, count):
    ordered = sorted(set(indices))
    if count <= 0:
        return []
    if len(ordered) <= count:
        return ordered
    if count == 1:
        return [ordered[-1]]

    positions = {
        round(i * (len(ordered) - 1) / (count - 1))
        for i in range(count)
    }
    return [ordered[pos] for pos in sorted(positions)]


def _bounded_points(points, max_points, change_paths=(), important=None):
    values = list(points)
    if len(values) <= max_points:
        return values

    important_indices = {0, len(values) - 1}
    for index, point in enumerate(values):
        if important is not None and important(point):
            important_indices.add(index)
        if index == 0:
            continue
        previous = values[index - 1]
        if any(
            _point_path(previous, path) != _point_path(point, path)
            for path in change_paths
        ):
            important_indices.add(index - 1)
            important_indices.add(index)

    if len(important_indices) >= max_points:
        chosen = _evenly_pick_indices(important_indices, max_points)
        return [values[index] for index in chosen]

    chosen = set(important_indices)
    for index in _evenly_pick_indices(range(len(values)), max_points):
        chosen.add(index)
        if len(chosen) >= max_points:
            break

    if len(chosen) < max_points:
        for index in range(len(values)):
            chosen.add(index)
            if len(chosen) >= max_points:
                break

    return [values[index] for index in sorted(chosen)]


def _model_context_block(conversation_context=None):
    context_lines = [
        f"{item['role']}: {item['content']}"
        for item in (conversation_context or [])
    ]
    if not context_lines:
        return ""
    return (
        "Recente conversatiecontext (alleen voor referenties; "
        "geen EMS-bewijs):\n"
        + "\n".join(context_lines)
        + "\n\n"
    )


_UTC_TIME_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|\+00:00)")


def _with_local_times(value):
    """Copy evidence with every UTC time as local time.

    The model must not convert times itself: it reported a deadline an hour early.
    """
    if isinstance(value, dict):
        return {key: _with_local_times(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_with_local_times(item) for item in value]
    if isinstance(value, str) and _UTC_TIME_RE.fullmatch(value):
        at = _parse_ts(value)
        return value if at is None else at.astimezone(LOCAL_TZ).isoformat()
    return value


def _model_input_text(question, evidence, conversation_context=None):
    return (
        _model_context_block(conversation_context)
        + "Vraag:\n"
        + question
        + "\n\nEMS evidence JSON:\n"
        + json.dumps(_with_local_times(evidence), ensure_ascii=False)
    )


def _estimate_model_input_tokens(question, evidence, conversation_context=None):
    # No runtime tokenizer dependency: use an intentionally conservative
    # byte-based estimator calibrated against observed EMS model calls.
    model_text = (
        SYSTEM_INSTRUCTIONS
        + "\n"
        + _model_input_text(question, evidence, conversation_context)
    )
    input_bytes = len(model_text.encode("utf-8"))
    estimated_tokens = (
        int(input_bytes / MODEL_INPUT_ESTIMATE_BYTES_PER_TOKEN) + 1
    )
    return estimated_tokens, input_bytes


def _budget_compact_field(
    evidence,
    field,
    max_points,
    change_paths=(),
    important=None,
):
    points = evidence.get(field)
    if not isinstance(points, list) or len(points) <= max_points:
        return False
    evidence[field] = _bounded_points(
        points,
        max_points,
        change_paths=change_paths,
        important=important,
    )
    return len(evidence[field]) < len(points)


def _budget_compact_evidence(evidence, limits):
    changed = []

    if _budget_compact_field(
        evidence,
        "timeline5m",
        limits["timeline5m"],
        change_paths=(("washerActive",), ("dryerActive",)),
    ):
        changed.append("timeline5m")

    if _budget_compact_field(
        evidence,
        "batteryTelemetry5m",
        limits["evTelemetry5m"],
        change_paths=(("state",),),
    ):
        changed.append("batteryTelemetry5m")

    if _budget_compact_field(
        evidence,
        "evTelemetry5m",
        limits["evTelemetry5m"],
        change_paths=(
            ("connected",),
            ("charging",),
            ("observedPhaseMode",),
            ("chargeState",),
            ("deadlineExecution",),
            ("managerDecision",),
            ("managerReason",),
        ),
    ):
        changed.append("evTelemetry5m")

    if _budget_compact_field(
        evidence,
        "evControlEvents",
        limits["evControlEvents"],
        change_paths=(
            ("gateStatus",),
            ("actuatorStatus",),
            ("actuatorReason",),
            ("transitionStage",),
            ("transitionFailure",),
            ("chargeState",),
            ("deviceHealthStatus",),
            ("phaseMode",),
            ("intentReason",),
            ("deadlineExecution",),
            ("realtimePhaseReason",),
            ("realtimeCurrentReason",),
            ("easeeRequestedA",),
            ("easeeOfferedA",),
            ("easeeMeasureW",),
            ("equalizerPhaseCurrentsA", "l1"),
            ("equalizerPhaseCurrentsA", "l2"),
            ("equalizerPhaseCurrentsA", "l3"),
        ),
        important=lambda point: bool(
            point.get("physicalWritePerformed")
            or point.get("transitionFailure")
            or point.get("gateErrors")
        ),
    ):
        changed.append("evControlEvents")

    if _budget_compact_field(
        evidence,
        "quookerEvents",
        limits["quookerEvents"],
        change_paths=(
            ("control", "targetOn"),
            ("actuator", "mode"),
            ("actuator", "actualOn"),
            ("detector", "active"),
            ("detector", "status"),
            ("physicalWritePerformed",),
        ),
        important=lambda point: bool(
            point.get("physicalWritePerformed")
            or (point.get("actuator") or {}).get("writeError")
        ),
    ):
        changed.append("quookerEvents")

    if _budget_compact_field(
        evidence,
        "semanticEvents",
        limits["semanticEvents"],
        change_paths=(
            ("eventType",),
            ("domain",),
            ("subject",),
        ),
        important=lambda point: (
            point.get("provenanceClass") == "USER_INTENT_COMMAND"
        ),
    ):
        changed.append("semanticEvents")

    if _budget_compact_field(
        evidence,
        "flexContextWindow",
        limits["flexContextWindow"],
        change_paths=(
            ("priority", "ev", "deadlineActive"),
            ("priority", "ev", "urgency"),
            ("priority", "decision", "priorityOwner"),
        ),
    ):
        changed.append("flexContextWindow")

    if _budget_compact_field(
        evidence,
        "plannerDecisionWindow",
        limits["plannerDecisionWindow"],
        change_paths=(
            ("deadline", "active"),
            ("deadline", "deadlineAt"),
            ("action", "tesla"),
            ("action", "warmWater"),
        ),
    ):
        changed.append("plannerDecisionWindow")

    forecast = evidence.get("forecastVsActual15m")
    if isinstance(forecast, dict):
        slots = forecast.get("slots")
        if (
            isinstance(slots, list)
            and len(slots) > limits["forecastSlots"]
        ):
            forecast["slots"] = _bounded_points(
                slots, limits["forecastSlots"]
            )
            changed.append("forecastVsActual15m.slots")

    return changed


def _refresh_budget_selected_counts(evidence):
    selection = evidence.get("evidenceSelection") or {}
    counts = selection.get("selectedCounts")
    if not isinstance(counts, dict):
        return
    for field in (
        "timeline5m",
        "evTelemetry5m",
        "evControlEvents",
        "quookerEvents",
        "semanticEvents",
        "flexContextWindow",
    ):
        value = evidence.get(field)
        if isinstance(value, list):
            counts[field] = len(value)


def _apply_model_input_budget(
    evidence,
    question,
    conversation_context=None,
):
    selection = evidence.get("evidenceSelection")
    if not isinstance(selection, dict):
        selection = {}
        evidence["evidenceSelection"] = selection

    budget = {
        "targetTokens": MODEL_INPUT_TARGET_TOKENS,
        "hardLimitTokens": MODEL_INPUT_HARD_LIMIT_TOKENS,
        "estimatedTokens": None,
        "estimatedInputBytes": None,
        "preBudgetEstimatedTokens": None,
        "status": "PENDING",
        "estimator": "UTF8_BYTES_DIV_2_5_CONSERVATIVE",
        "exactTokenizer": False,
        "compactionStepsApplied": 0,
        "budgetCompactedFields": [],
    }
    selection["inputBudget"] = budget

    estimated, input_bytes = _estimate_model_input_tokens(
        question, evidence, conversation_context
    )
    budget["preBudgetEstimatedTokens"] = estimated

    compacted = []
    steps_applied = 0

    if estimated > MODEL_INPUT_TARGET_TOKENS:
        for step_number, limits in enumerate(
            MODEL_INPUT_BUDGET_STEPS, start=1
        ):
            changed = _budget_compact_evidence(evidence, limits)
            steps_applied = step_number
            compacted.extend(changed)
            _refresh_budget_selected_counts(evidence)

            estimated, input_bytes = _estimate_model_input_tokens(
                question, evidence, conversation_context
            )
            if estimated <= MODEL_INPUT_TARGET_TOKENS:
                break

    compacted_unique = sorted(set(compacted))
    selection["compactedFields"] = sorted(set(
        (selection.get("compactedFields") or []) + compacted_unique
    ))
    budget["compactionStepsApplied"] = steps_applied
    budget["budgetCompactedFields"] = compacted_unique

    estimated, input_bytes = _estimate_model_input_tokens(
        question, evidence, conversation_context
    )
    budget["estimatedTokens"] = estimated
    budget["estimatedInputBytes"] = input_bytes

    if estimated > MODEL_INPUT_HARD_LIMIT_TOKENS:
        budget["status"] = "HARD_LIMIT_EXCEEDED"
        raise RuntimeError("MODEL_INPUT_BUDGET_EXCEEDED")
    if compacted_unique and estimated <= MODEL_INPUT_TARGET_TOKENS:
        budget["status"] = "COMPACTED_TO_BUDGET"
    elif estimated <= MODEL_INPUT_TARGET_TOKENS:
        budget["status"] = "WITHIN_BUDGET"
    else:
        budget["status"] = "WITHIN_HARD_LIMIT"

    # Re-estimate once with the final status/diagnostics included.
    estimated, input_bytes = _estimate_model_input_tokens(
        question, evidence, conversation_context
    )
    budget["estimatedTokens"] = estimated
    budget["estimatedInputBytes"] = input_bytes
    if estimated > MODEL_INPUT_HARD_LIMIT_TOKENS:
        budget["status"] = "HARD_LIMIT_EXCEEDED"
        raise RuntimeError("MODEL_INPUT_BUDGET_EXCEEDED")

    return evidence


def _select_points_near_anchors(
    points,
    anchors,
    window_minutes=EXPLICIT_TIME_WINDOW_MINUTES,
):
    if not anchors:
        return list(points)

    window_seconds = max(0, int(window_minutes)) * 60
    selected = []
    for point in points:
        if not isinstance(point, dict):
            continue
        point_time = _parse_ts(point.get("atLocal"))
        if point_time is None:
            continue
        point_utc = point_time.astimezone(timezone.utc)
        if any(
            abs(
                (
                    point_utc
                    - anchor.astimezone(timezone.utc)
                ).total_seconds()
            ) <= window_seconds
            for anchor in anchors
        ):
            selected.append(point)
    return selected


def _canonical_pv_w(day, minutes):
    """Average PV power per UTC step from the canonical energy history.

    Returns None for days on which the archived Homey power is still the source.
    A step without enough known PV energy is absent, never zero.
    """
    if day < CANONICAL_PV_FROM:
        return None
    start, end = _bounds(day)
    if not os.path.exists(HISTORY_DB):
        return {}
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        if not db.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type='table' AND name='house_energy_intervals'"
        ).fetchone():
            return {}
        rows = db.execute(
            """
            SELECT start_ts_utc,end_ts_utc,pv_total_kwh
            FROM house_energy_intervals
            WHERE end_ts_utc>? AND start_ts_utc<?
              AND pv_total_kwh IS NOT NULL AND quality!='discontinuity'
            """,
            (_iso_z(start), _iso_z(end)),
        ).fetchall()

    step = timedelta(minutes=minutes)
    known = defaultdict(lambda: [0.0, 0.0])
    for start_text, end_text, energy in rows:
        lo, hi = _parse_ts(start_text), _parse_ts(end_text)
        if lo is None or hi is None or hi <= lo:
            continue
        watts = float(energy) * 3600000 / (hi - lo).total_seconds()
        cursor, last = max(lo, start), min(hi, end)
        while cursor < last:
            bucket = start + (cursor - start) // step * step
            until = min(last, bucket + step)
            seconds = (until - cursor).total_seconds()
            known[bucket][0] += watts * seconds
            known[bucket][1] += seconds
            cursor = until
    return {
        bucket.astimezone(timezone.utc): joules / seconds
        for bucket, (joules, seconds) in known.items()
        if seconds >= CANONICAL_PV_MIN_COVERAGE * step.total_seconds()
    }


def _timeline(day):
    start, end = _bounds(day)
    canonical_pv = _canonical_pv_w(day, 5)
    mandatory_power = ("grid_p1", "tesla")
    if canonical_pv is None:
        mandatory_power += ("pv_solaredge", "pv_goodwe4200", "pv_goodwe2000")
    optional_power = ("boiler", "quatt_cic")
    state_devices = ("washer", "dryer")
    wanted = mandatory_power + optional_power + state_devices

    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(
            f"""
            SELECT m.ts_utc,d.device_key,x.metric_key,m.value_real
            FROM measurements m
            JOIN devices d ON d.id=m.device_id
            JOIN metrics x ON x.id=m.metric_id
            WHERE m.ts_utc>=? AND m.ts_utc<?
              AND d.device_key IN ({','.join('?' for _ in wanted)})
              AND x.metric_key IN ('electrical_power_w','active')
            ORDER BY m.ts_utc
            """,
            (_iso_z(start), _iso_z(end), *wanted),
        ).fetchall()

    buckets = defaultdict(lambda: defaultdict(list))
    for ts_text, device_key, metric_key, value in rows:
        if value is None:
            continue
        ts = datetime.fromisoformat(ts_text.replace("Z", "+00:00"))
        local = ts.astimezone(LOCAL_TZ)
        minute = (local.minute // 5) * 5
        key = local.replace(minute=minute, second=0, microsecond=0)
        buckets[key][(device_key, metric_key)].append(float(value))

    out = []
    for stamp in sorted(buckets):
        b = buckets[stamp]
        if any((key, "electrical_power_w") not in b for key in mandatory_power):
            continue

        def avg_power(key):
            values = b.get((key, "electrical_power_w"))
            return None if not values else sum(values) / len(values)

        def active_state(key):
            values = b.get((key, "active"))
            return None if not values else max(values) >= 0.5

        grid = avg_power("grid_p1")
        if canonical_pv is None:
            pv = max(
                0.0,
                sum(avg_power(key) or 0.0 for key in (
                    "pv_solaredge", "pv_goodwe4200", "pv_goodwe2000",
                )),
            )
        else:
            pv = canonical_pv.get(stamp.astimezone(timezone.utc))
        tesla = max(0.0, avg_power("tesla") or 0.0)
        boiler_raw = avg_power("boiler")
        quatt_raw = avg_power("quatt_cic")
        boiler = None if boiler_raw is None else max(0.0, boiler_raw)
        quatt = None if quatt_raw is None else max(0.0, quatt_raw)
        washer = active_state("washer")
        dryer = active_state("dryer")
        export = max(0.0, -grid)
        house = None if pv is None else max(0.0, pv + grid)
        tracked = tesla + (boiler or 0.0) + (quatt or 0.0)
        other_house = None if house is None else max(0.0, house - tracked)

        if (
            export < 150
            and tesla < 200
            and (boiler or 0.0) < 200
            and (quatt or 0.0) < 200
            and washer is not True
            and dryer is not True
        ):
            continue

        out.append({
            "atLocal": stamp.isoformat(),
            "gridW": round(grid),
            "pvW": None if pv is None else round(pv),
            "houseW": None if house is None else round(house),
            "teslaW": round(tesla),
            "boilerW": None if boiler is None else round(boiler),
            "quattW": None if quatt is None else round(quatt),
            "washerActive": washer,
            "dryerActive": dryer,
            "otherHouseWDerived": None if other_house is None else round(other_house),
            "exportW": round(export),
        })
    return out


def _has_measurements():
    if not os.path.exists(HISTORY_DB):
        return False
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        return db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='measurements'"
        ).fetchone() is not None


def _ev_surplus_day(day, ev_telemetry):
    """Summarise when the surplus could start EV charging and if the car was there."""
    start, end = _bounds(day)
    unavailable = {"available": False, "reason": "NO_GRID_AND_TESLA_POWER_THIS_DAY"}
    if not _has_measurements():
        return unavailable
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(
            """
            SELECT m.ts_utc,d.device_key,m.value_real
            FROM measurements m
            JOIN devices d ON d.id=m.device_id
            JOIN metrics x ON x.id=m.metric_id
            WHERE m.ts_utc>=? AND m.ts_utc<?
              AND d.device_key IN ('grid_p1','tesla')
              AND x.metric_key='electrical_power_w'
              AND m.value_real IS NOT NULL
            """,
            (_iso_z(start), _iso_z(end)),
        ).fetchall()

    # UTC buckets keep the 5-minute steps correct when the clock changes.
    step = timedelta(minutes=5)
    buckets = defaultdict(lambda: defaultdict(list))
    for ts_text, device_key, value in rows:
        at = _parse_ts(ts_text)
        if at is not None:
            at = at.astimezone(timezone.utc)
            at = at.replace(minute=at.minute // 5 * 5, second=0, microsecond=0)
            buckets[at][device_key].append(float(value))
    connected_at = {
        _parse_ts(item["atLocal"]).astimezone(timezone.utc): item["connected"]
        for item in ev_telemetry
    }

    def local(at):
        return at.astimezone(LOCAL_TZ).isoformat()

    points = []
    for at, values in sorted(buckets.items()):
        if "grid_p1" in values and "tesla" in values:
            grid = sum(values["grid_p1"]) / len(values["grid_p1"])
            tesla = max(0.0, sum(values["tesla"]) / len(values["tesla"]))
            points.append((at, max(0.0, tesla - grid), tesla, connected_at.get(at)))
    if not points:
        return unavailable

    groups = []
    for point in points:
        if point[1] < EV_SURPLUS_START_W:
            continue
        if groups and point[0] - groups[-1][-1][0] == step:
            groups[-1].append(point)
        else:
            groups.append([point])

    def minutes(items, connected):
        return 5 * sum(item[3] is connected for item in items)

    # Keep the longest windows, but report them in time order.
    kept = sorted(sorted(groups, key=len, reverse=True)[:EV_SURPLUS_MAX_ITEMS])
    changes = []
    for item in ev_telemetry:
        if item["connected"] is not None and (
            not changes or changes[-1]["connected"] != item["connected"]
        ):
            changes.append(
                {"fromLocal": item["atLocal"], "connected": item["connected"]})
    peak = max(points, key=lambda item: item[1])
    above = [item for group in groups for item in group]
    return {
        "available": True,
        "startThresholdW": EV_SURPLUS_START_W,
        "firstLocal": local(points[0][0]),
        "lastLocal": local(points[-1][0]),
        "coveredMinutes": 5 * len(points),
        "peak": {
            "atLocal": local(peak[0]),
            "surplusW": round(peak[1]),
            "connected": peak[3],
        },
        "minutesAtOrAboveStart": 5 * len(above),
        "connectedMinutes": minutes(above, True),
        "notConnectedMinutes": minutes(above, False),
        "connectionUnknownMinutes": minutes(above, None),
        "windowCount": len(groups),
        "windows": [{
            "startLocal": local(group[0][0]),
            "endLocal": local(group[-1][0] + step),
            "avgSurplusW": round(sum(item[1] for item in group) / len(group)),
            "maxSurplusW": round(max(item[1] for item in group)),
            "avgTeslaW": round(sum(item[2] for item in group) / len(group)),
            "connectedMinutes": minutes(group, True),
            "notConnectedMinutes": minutes(group, False),
        } for group in kept],
        "connectionChangeCount": len(changes),
        "connectionChanges": changes[:EV_SURPLUS_MAX_ITEMS],
    }


def _edge_readings(
    db, device_key, metric_key, edges, max_age=PERIOD_READING_MAX_AGE
):
    """Last meter reading at or before each moment; None when it is too old."""
    ids = db.execute(
        "SELECT d.id,x.id FROM devices d, metrics x"
        " WHERE d.device_key=? AND x.metric_key=?",
        (device_key, metric_key),
    ).fetchone()
    values = []
    for edge in edges:
        row = ids and db.execute(
            "SELECT value_real FROM measurements WHERE device_id=? AND metric_id=?"
            " AND ts_utc>? AND ts_utc<=? AND value_real IS NOT NULL"
            " ORDER BY ts_utc DESC LIMIT 1",
            (*ids, _iso_z(edge - max_age), _iso_z(edge)),
        ).fetchone()
        values.append(row[0] if row else None)
    return values


def _energy_periods(day, now=None):
    """Energy per day and per period from cumulative meters, ending on this day."""
    days = [day - timedelta(days=back) for back in range(PERIOD_DAYS - 1, -1, -1)]
    end = min(_bounds(day)[1], now or datetime.now(timezone.utc))
    if not _has_measurements():
        return {"available": False, "reason": "NO_MEASUREMENTS"}

    readings = {}
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        edges = [_bounds(item)[0] for item in days] + [end]
        sources = {
            **PERIOD_COUNTERS,
            "soc": ("battery_alphaess", "soc_pct"),
            "capacity": ("battery_alphaess", "nominal_capacity_kwh"),
        }
        for name, (device_key, metric_key) in sources.items():
            readings[name] = _edge_readings(db, device_key, metric_key, edges)

    soc, capacity = readings.pop("soc"), readings.pop("capacity")

    def own_use(lo, hi):
        """Charged minus discharged minus the change in stored energy."""
        charged = readings["batteryChargedKWh"][lo:hi + 1]
        discharged = readings["batteryDischargedKWh"][lo:hi + 1]
        edges_known = None not in (
            charged[0], charged[-1], discharged[0], discharged[-1],
            soc[lo], soc[hi], capacity[lo], capacity[hi])
        if (
            not edges_known or capacity[lo] != capacity[hi]
            or used(charged) is None or used(discharged) is None
        ):
            return None
        stored = (soc[hi] - soc[lo]) / 100 * capacity[hi]
        return round(used(charged) - used(discharged) - stored, 1)

    def used(values):
        """Meter difference; None when a reading is missing or the meter was reset."""
        known = [value for value in values if value is not None]
        if len(known) < 2 or any(b < a for a, b in zip(known, known[1:])):
            return None
        return round(known[-1] - known[0], 2)

    def period(first, last=day):
        lo, hi = days.index(first), days.index(last) + 1
        result = {
            "fromDate": first.isoformat(), "toDate": last.isoformat(),
            "batteryOwnUseKWh": own_use(lo, hi), "values": {}}
        for name, values in readings.items():
            part = values[lo:hi + 1]
            start = next((i for i, v in enumerate(part) if v is not None), None)
            result["values"][name] = {
                "kWh": used(part),
                "complete": part[0] is not None and part[-1] is not None,
                "measuredFromDate": (
                    None if start is None or start + lo >= len(days)
                    else days[lo + start].isoformat()),
            }
        return result

    monday = day - timedelta(days=day.weekday())
    return {
        "available": any(v is not None for values in readings.values() for v in values),
        "measuredUntilLocal": end.astimezone(LOCAL_TZ).isoformat(),
        "last7Days": period(day - timedelta(days=6)),
        "thisCalendarWeek": period(monday),
        "previousCalendarWeek": period(
            monday - timedelta(days=7), monday - timedelta(days=1)),
        "last30Days": period(day - timedelta(days=29)),
        "days": [{
            "date": item.isoformat(),
            "batteryOwnUseKWh": own_use(i, i + 1),
            **{
                name: (
                    None if None in values[i:i + 2] else used(values[i:i + 2]))
                for name, values in readings.items()
            },
        } for i, item in enumerate(days)],
    }


def _daily_consumption(days, end):
    """Quarter-hour energy per day for consumers without a usable own meter."""
    empty = {
        "energy": {}, "coverage": {}, "nightRestW": None, "houseKWh": None,
        "pvKWh": None, "teslaSolarKWh": 0.0, "sampledExportKWh": 0.0}
    result = {item: dict(empty, energy={}, coverage={}) for item in days}
    start = _bounds(days[0])[0]
    devices = {
        "grid": ("grid_p1", "electrical_power_w"),
        "tesla": ("tesla", "electrical_power_w"),
        "boiler": ("boiler", "electrical_power_w"),
        "quatt": ("quatt_cic", "electrical_power_w"),
        "battery": ("battery_alphaess", "battery_ac_power_w"),
    }
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        quarters = defaultdict(dict)
        for name, keys in devices.items():
            if "measurements_15m" not in tables:
                break
            for slot, watts, energy in db.execute(
                """
                SELECT q.slot_start_utc,q.value_avg,q.energy_wh
                FROM measurements_15m q
                WHERE q.device_id=(SELECT id FROM devices WHERE device_key=?)
                  AND q.metric_id=(SELECT id FROM metrics WHERE metric_key=?)
                  AND q.slot_start_utc>=? AND q.slot_start_utc<?
                  AND q.value_avg IS NOT NULL AND q.energy_wh IS NOT NULL
                """,
                (*keys, _iso_z(start), _iso_z(end)),
            ):
                quarters[_parse_ts(slot).astimezone(LOCAL_TZ)][name] = (watts, energy)
        house_rows = db.execute(
            """
            SELECT start_ts_utc,end_ts_utc,house_kwh,pv_total_kwh
            FROM house_energy_intervals
            WHERE start_ts_utc>=? AND start_ts_utc<? AND house_kwh IS NOT NULL
              AND pv_total_kwh IS NOT NULL
              AND quality!='discontinuity'
            """,
            (_iso_z(start), _iso_z(end)),
        ).fetchall() if "house_energy_intervals" in tables else []

    counts, nights = defaultdict(int), defaultdict(list)
    for at, values in quarters.items():
        item = result.get(at.date())
        if item is None:
            continue
        for name, (_watts, energy) in values.items():
            item["energy"][name] = item["energy"].get(name, 0.0) + energy / 1000
            counts[at.date(), name] += 1
        if {"grid", "tesla"} <= values.keys():
            tesla, grid = values["tesla"][1] / 1000, values["grid"][1] / 1000
            item["teslaSolarKWh"] += max(0.0, min(tesla, tesla - grid))
            item["sampledExportKWh"] += max(0.0, -grid)
        if at.hour in NIGHT_HOURS and {"grid", "tesla", "boiler", "quatt"} <= values.keys():
            nights[at.date()].append(
                values["grid"][0] + values.get("battery", (0,))[0]
                - values["tesla"][0] - values["boiler"][0] - values["quatt"][0])

    house = defaultdict(lambda: [0.0, 0.0, 0.0])
    for start_text, end_text, energy, pv in house_rows:
        lo, hi = _parse_ts(start_text), _parse_ts(end_text)
        total = house[lo.astimezone(LOCAL_TZ).date()]
        total[0] += energy
        total[1] += (hi - lo).total_seconds()
        total[2] += pv

    for item, values in result.items():
        lo, hi = _bounds(item)
        elapsed = max(1.0, (min(hi, end) - lo).total_seconds())
        for name in devices:
            values["coverage"][name] = counts[item, name] * 900 / elapsed
        if len(nights[item]) >= NIGHT_MIN_QUARTERS:
            values["nightRestW"] = max(0.0, sum(nights[item]) / len(nights[item]))
        if house[item][1] >= CONSUMER_DAY_MIN_COVERAGE * elapsed:
            # The house balance counts charging as use and misses discharging.
            values["houseKWh"] = house[item][0] + values["energy"].get("battery", 0.0)
            values["pvKWh"] = house[item][2]
    return result


def _tesla_data_gaps(day_rows, daily):
    """Days on which the charger meter and the recorded power clearly differ."""
    pairs = []
    for row in day_rows:
        values = daily[date.fromisoformat(row["date"])]
        power = values["energy"].get("tesla")
        pairs.append(
            None if row["teslaChargedKWh"] is None or power is None
            else (row["teslaChargedKWh"], power))

    def differs(items):
        meter, power = (sum(item[i] for item in items) for i in (0, 1))
        return abs(meter - power) > max(1.0, 0.1 * max(meter, power))

    gaps = []
    for index, pair in enumerate(pairs):
        if pair is None or not differs([pair]):
            continue
        # The meter can lag past midnight: then two adjacent days match together.
        near = [pairs[i] for i in (index - 1, index + 1) if 0 <= i < len(pairs)]
        if any(other is not None and not differs([pair, other]) for other in near):
            continue
        gaps.append({
            "date": day_rows[index]["date"],
            "meterKWh": round(pair[0], 1), "recordedPowerKWh": round(pair[1], 1)})
    return gaps


def _consumer_overview(periods, day, now=None):
    """Rank what is known about consumers for the day and for each period."""
    if not periods.get("available"):
        return {"available": False, "reason": periods.get("reason", "NO_METER_READINGS")}
    end = min(_bounds(day)[1], now or datetime.now(timezone.utc))
    rows = {date.fromisoformat(item["date"]): item for item in periods["days"]}
    daily = _daily_consumption(sorted(rows), end)

    def overview(first, last, tesla, own_use):
        span = [item for item in sorted(rows) if first <= item <= last]
        hours = (min(_bounds(last)[1], end) - _bounds(first)[0]).total_seconds() / 3600
        nights = [daily[item]["nightRestW"] for item in span
                  if daily[item]["nightRestW"] is not None]
        base_w = statistics.median(nights) if nights else None
        found = {"TESLA": tesla, "BATTERY_OWN_USE": own_use}
        missing = {}
        for name, key in (("QUATT", "quatt"), ("ELECTRIC_BOILER", "boiler")):
            days_known = [item for item in span
                          if daily[item]["coverage"][key] >= CONSUMER_DAY_MIN_COVERAGE]
            found[name] = (
                sum(daily[item]["energy"].get(key, 0.0) for item in span)
                if days_known else None)
            if len(days_known) < len(span):
                missing[name] = len(span) - len(days_known)
        found["ALWAYS_ON_LOAD"] = None if base_w is None else base_w * hours / 1000
        house = [daily[item]["houseKWh"] for item in span]
        total = None if None in house else sum(house)
        # The corrected house total has no battery part, so own use stays out.
        parts = [value for name, value in found.items() if name != "BATTERY_OWN_USE"]
        if total is not None and None not in parts and not missing:
            found["OTHER"] = max(0.0, total - sum(parts))
        estimates = {"ALWAYS_ON_LOAD", "OTHER"}
        return {
            "fromDate": first.isoformat(), "toDate": last.isoformat(),
            "ranking": [
                {"consumer": name, "kWh": round(value, 1),
                 "basis": "ESTIMATE" if name in estimates else "MEASURED"}
                for name, value in sorted(
                    ((n, v) for n, v in found.items() if v is not None),
                    key=lambda item: -item[1])
            ],
            "unknown": sorted(
                {n for n, v in found.items() if v is None}
                | (set() if "OTHER" in found else {"OTHER"})),
            "incompleteDays": missing,
            "alwaysOnW": None if base_w is None else round(base_w),
            "houseWithoutBatteryKWh": None if total is None else round(total, 1),
        }

    result = {"available": True, "day": overview(
        day, day, rows[day]["teslaChargedKWh"], rows[day]["batteryOwnUseKWh"])}
    for name in ("last7Days", "thisCalendarWeek", "previousCalendarWeek", "last30Days"):
        item = periods[name]
        meter = item["values"]["teslaChargedKWh"]
        result[name] = overview(
            date.fromisoformat(item["fromDate"]), date.fromisoformat(item["toDate"]),
            meter["kWh"] if meter["complete"] else None, item["batteryOwnUseKWh"])
    result["teslaDataGaps"] = _tesla_data_gaps(periods["days"], daily)

    # The export meter also sees short peaks that quarter-hour averages hide.
    surplus = {
        item: values["teslaSolarKWh"] + (
            values["sampledExportKWh"] if rows[item]["gridExportKWh"] is None
            else rows[item]["gridExportKWh"])
        for item, values in daily.items()
    }

    def solar(span):
        production = [daily[item]["pvKWh"] for item in span]
        known = [value for value in production if value is not None]
        best = max(span, key=surplus.get)
        exported = [rows[item]["gridExportKWh"] for item in span]
        return {
            "fromDate": span[0].isoformat(), "toDate": span[-1].isoformat(),
            "days": len(span), "pvKnownDays": len(known),
            "pvKWh": round(sum(known), 1) if len(known) == len(span) else None,
            "surplusKWh": round(sum(surplus[item] for item in span), 1),
            "exportKWh": None if None in exported else round(sum(exported), 1),
            "highestSurplusDay": {
                "date": best.isoformat(),
                "surplusKWh": round(surplus[best], 1)},
        }

    span = sorted(rows)
    result["solar"] = {
        "last7Days": solar(span[-7:]),
        "last30Days": solar(span[-30:]),
        "thisCalendarMonth": solar(
            [item for item in span if (item.year, item.month) == (day.year, day.month)]),
        "days": [{
            "date": item.isoformat(),
            "pvKWh": None if daily[item]["pvKWh"] is None
            else round(daily[item]["pvKWh"], 1),
            "surplusKWh": round(surplus[item], 1),
        } for item in span],
    }
    return result


def _quatt_performance(day, now=None):
    """Heat per kWh of electricity, compared with other days at equal temperature."""
    days = [day - timedelta(days=back) for back in range(PERIOD_DAYS - 1, -1, -1)]
    end = min(_bounds(day)[1], now or datetime.now(timezone.utc))
    unavailable = {"available": False, "reason": "NO_QUATT_MEASUREMENTS"}
    if not _has_measurements():
        return unavailable
    metrics = {
        "electrical_power_w": "electric", "hp1_thermal_power_w": "hp1",
        "hp2_thermal_power_w": "hp2", "outside_temperature_c": "outside",
    }
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='measurements_15m'"
        ).fetchone():
            return unavailable
        quarters = defaultdict(dict)
        for metric_key, name in metrics.items():
            for slot, average, energy in db.execute(
                """
                SELECT q.slot_start_utc,q.value_avg,q.energy_wh
                FROM measurements_15m q
                WHERE q.device_id=(SELECT id FROM devices WHERE device_key='quatt_cic')
                  AND q.metric_id=(SELECT id FROM metrics WHERE metric_key=?)
                  AND q.slot_start_utc>=? AND q.slot_start_utc<?
                  AND q.value_avg IS NOT NULL
                """,
                (metric_key,
                 _iso_z(_bounds(day - timedelta(days=QUATT_REFERENCE_DAYS))[0]),
                 _iso_z(end)),
            ):
                value = average if name == "outside" else energy
                if value is not None:
                    quarters[slot][name] = value
        history = [
            day - timedelta(days=back) for back in range(QUATT_REFERENCE_DAYS, -1, -1)]
        gas = _edge_readings(
            db, "grid_p1", "gas_meter_m3",
            [_bounds(item)[0] for item in history] + [end], GAS_READING_MAX_AGE)
        requests = defaultdict(lambda: [0, 0.0])
        for slot, low, high in db.execute(
            """
            SELECT q.slot_start_utc,q.value_min,q.value_max
            FROM measurements_15m q
            WHERE q.device_id=(SELECT id FROM devices WHERE device_key='quatt_cic')
              AND q.metric_id=(
                SELECT id FROM metrics WHERE metric_key='supervisory_control_mode')
              AND q.slot_start_utc>=? AND q.slot_start_utc<?
              AND q.value_max IS NOT NULL
            """,
            (_iso_z(_bounds(history[0])[0]), _iso_z(end)),
        ):
            total = requests[_parse_ts(slot).astimezone(LOCAL_TZ).date()]
            total[0] += 1
            asked = low in QUATT_BOILER_MODES, high in QUATT_BOILER_MODES
            # A quarter with other modes as well counts for half.
            total[1] += 0.25 if all(asked) else 0.125 if any(asked) else 0.0

    needed = {"electric", "hp1"} | (
        {"hp2"} if any("hp2" in values for values in quarters.values()) else set())
    per_day = defaultdict(list)
    for slot, values in quarters.items():
        if needed <= values.keys():
            per_day[_parse_ts(slot).astimezone(LOCAL_TZ).date()].append((
                values["electric"] / 1000, (values["hp1"] + values.get("hp2", 0)) / 1000,
                values.get("outside")))
    if not per_day:
        return unavailable

    def is_active(item):
        return item[0] * 4000 > QUATT_ACTIVE_W and item[2] is not None

    def band(outside):
        return int(outside // QUATT_TEMPERATURE_STEP_C)

    bands = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0]))
    for item, values in per_day.items():
        for quarter in filter(is_active, values):
            total = bands[band(quarter[2])][item]
            for index, amount in enumerate((quarter[0], quarter[1], 1)):
                total[index] += amount

    def gas_used(first, last):
        lo, hi = gas[history.index(first)], gas[history.index(last) + 1]
        return None if None in (lo, hi) or hi < lo else hi - lo

    def boiler_known(span):
        slots = sum(requests[item][0] for item in span if item in requests)
        lo, hi = _bounds(span[0])[0], min(_bounds(span[-1])[1], end)
        return slots * 900 >= 0.9 * (hi - lo).total_seconds()

    # Gas on days without any request for the boiler is hot water.
    without_boiler = [
        gas_used(item, item) for item in history[:-1]
        if boiler_known([item]) and requests[item][1] == 0
        and gas_used(item, item) is not None
    ]
    hot_water = (
        statistics.median(without_boiler)
        if len(without_boiler) >= HOT_WATER_MIN_DAYS else None)

    def boiler(span, heat):
        """Hours of boiler request and a rough share of the boiler in heating."""
        if not boiler_known(span):
            return {"requestHours": None, "heatKWhEstimate": None, "sharePctEstimate": None}
        hours = sum(requests[item][1] for item in span if item in requests)
        used = gas_used(span[0], span[-1])
        if hours == 0:
            estimate = 0.0
        elif used is None or hot_water is None:
            estimate = None
        else:
            estimate = max(0.0, used - hot_water * len(span)) * GAS_HEAT_KWH_PER_M3
        total = None if estimate is None else estimate + heat
        return {
            "requestHours": round(hours, 1),
            "heatKWhEstimate": None if estimate is None else round(estimate),
            "sharePctEstimate": round(100 * estimate / total) if total else None,
        }

    def reference(key, skipped):
        """Normal heat per kWh in a temperature band, without the judged days."""
        rows = [row for item, row in bands[key].items() if item not in skipped]
        electric, heat, count = (sum(row[i] for row in rows) for i in range(3))
        return heat / electric if count >= QUATT_REFERENCE_MIN_QUARTERS else None

    def summary(span):
        rows = [quarter for item in span for quarter in per_day.get(item, [])]
        lo, hi = _bounds(span[0])[0], min(_bounds(span[-1])[1], end)
        electric, heat = (sum(row[i] for row in rows) for i in (0, 1))
        outside = [row[2] for row in rows if row[2] is not None]
        compared = compared_heat = expected = 0.0
        active = list(filter(is_active, rows))
        normals = {
            key: reference(key, set(span)) for key in {band(row[2]) for row in active}}
        for row in active:
            normal = normals[band(row[2])]
            if normal is not None:
                compared += row[0]
                compared_heat += row[1]
                expected += row[0] * normal
        deviation = None
        if compared >= max(QUATT_MIN_KWH, 0.8 * electric):
            deviation = round(100 * (compared_heat / expected - 1))
        gas_total = gas_used(span[0], span[-1])
        return {
            "fromDate": span[0].isoformat(), "toDate": span[-1].isoformat(),
            "coveragePct": round(
                min(100.0, 100 * len(rows) * 900 / max(1.0, (hi - lo).total_seconds()))),
            "electricKWh": round(electric, 1), "heatKWh": round(heat, 1),
            "heatPerKWh": round(heat / electric, 2) if electric >= 1 else None,
            "outsideAvgC": round(sum(outside) / len(outside), 1) if outside else None,
            "normalHeatPerKWhAtThisTemperature": (
                round(expected / compared, 2) if deviation is not None else None),
            "deviationPct": deviation,
            "assessment": (
                None if deviation is None
                else "WORSE_THAN_NORMAL" if deviation <= -QUATT_DEVIATION_PCT
                else "BETTER_THAN_NORMAL" if deviation >= QUATT_DEVIATION_PCT
                else "NORMAL"),
            "gasM3": None if gas_total is None else round(gas_total, 1),
            "boiler": boiler(span, heat),
        }

    monday = day - timedelta(days=day.weekday())
    spans = {
        "last7Days": days[-7:],
        "thisCalendarWeek": [item for item in days if item >= monday],
        "previousCalendarWeek": [
            item for item in days if monday - timedelta(days=7) <= item < monday],
        "last30Days": days[-30:],
    }
    table = []
    for key in sorted(bands):
        normal = reference(key, set())
        if normal is not None:
            low = key * QUATT_TEMPERATURE_STEP_C
            table.append({
                "outsideFromC": low, "outsideToC": low + QUATT_TEMPERATURE_STEP_C,
                "heatPerKWh": round(normal, 2)})
    return {
        "available": True,
        "referenceDays": QUATT_REFERENCE_DAYS,
        **{name: summary(span) for name, span in spans.items()},
        "days": [summary([item]) for item in days],
        "hotWaterGasPerDayM3": None if hot_water is None else round(hot_water, 2),
        "normalByOutsideTemperature": table,
    }


def _hidden_charging(day, ev_control):
    """Find likely three-phase charging that the charger data does not show.

    Used only for days on which the charger meter exceeds the recorded power.
    """
    start, end = _bounds(day)
    keys = {
        "grid_l1_power_w": "l1", "grid_l2_power_w": "l2", "grid_l3_power_w": "l3",
        "electrical_power_w": "tesla",
    }
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(
            """
            SELECT m.ts_utc,x.metric_key,m.value_real
            FROM measurements m
            JOIN devices d ON d.id=m.device_id
            JOIN metrics x ON x.id=m.metric_id
            WHERE m.ts_utc>=? AND m.ts_utc<? AND m.value_real IS NOT NULL
              AND ((d.device_key='grid_p1' AND x.metric_key IN
                    ('grid_l1_power_w','grid_l2_power_w','grid_l3_power_w'))
                   OR (d.device_key='tesla' AND x.metric_key='electrical_power_w'))
            """,
            (_iso_z(start), _iso_z(end)),
        ).fetchall()

    step = timedelta(minutes=5)
    buckets = defaultdict(lambda: defaultdict(list))
    for ts_text, metric_key, value in rows:
        at = _parse_ts(ts_text).astimezone(timezone.utc)
        at = at.replace(minute=at.minute // 5 * 5, second=0, microsecond=0)
        buckets[at][keys[metric_key]].append(float(value))
    requests = [
        (_parse_ts(event["atLocal"]).astimezone(timezone.utc), event)
        for event in ev_control
    ]

    def requested(at):
        """The latest control event before the end of this step asks for 6 A or more."""
        latest = None
        for event_at, event in requests:
            if event_at < at + step:
                latest = (event_at, event)
        return (
            latest is not None and at - latest[0] <= HIDDEN_CHARGE_REQUEST_MAX_AGE
            and (latest[1].get("requestedA") or 0) >= 6
            and (latest[1].get("targetW") or 0) > 0
        )

    groups = []
    for at, values in sorted(buckets.items()):
        if not {"l1", "l2", "l3", "tesla"} <= values.keys():
            continue
        mean = {key: sum(items) / len(items) for key, items in values.items()}
        if (
            mean["tesla"] >= 200
            or min(mean["l1"], mean["l2"], mean["l3"]) < HIDDEN_CHARGE_MIN_PHASE_W
            or not requested(at)
        ):
            continue
        if groups and at - groups[-1][-1] <= 2 * step:
            groups[-1].append(at)
        else:
            groups.append([at])
    return [
        (group[0], group[-1] + step) for group in groups
        if len(group) >= HIDDEN_CHARGE_MIN_STEPS
    ]


def _mark_unreliable_charger_data(windows, timeline, ev_telemetry, ev_control):
    """Replace a recorded zero by unknown while the car was probably charging."""
    def hidden(item):
        at = _parse_ts(item["atLocal"]).astimezone(timezone.utc)
        return any(lo <= at < hi for lo, hi in windows)

    for point in filter(hidden, timeline):
        point.update(teslaW=None, otherHouseWDerived=None, chargerDataUnreliable=True)
    for point in filter(hidden, ev_telemetry):
        point.update(
            charging=None, offeredA=None, phaseCurrentsA=None, observedPhaseMode=None,
            chargeState=None, chargerDataUnreliable=True)
    for event in filter(hidden, ev_control):
        event["chargerDataUnreliable"] = True


def _battery(day):
    """Read observed AlphaESS data; never part of the house balance."""
    start, end = _bounds(day)
    unavailable = {"available": False, "reason": "NO_BATTERY_SAMPLES_THIS_DAY"}
    if not _has_measurements():
        return [], unavailable
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(
            f"""
            SELECT m.ts_utc,x.metric_key,m.value_real
            FROM measurements m
            JOIN devices d ON d.id=m.device_id
            JOIN metrics x ON x.id=m.metric_id
            WHERE d.device_key='battery_alphaess'
              AND m.ts_utc>=? AND m.ts_utc<?
              AND m.value_real IS NOT NULL
              AND x.metric_key IN ({','.join('?' for _ in BATTERY_METRICS)})
            ORDER BY m.ts_utc
            """,
            (_iso_z(start), _iso_z(end), *BATTERY_METRICS),
        ).fetchall()

    samples = defaultdict(dict)
    for ts_text, metric_key, value in rows:
        at = _parse_ts(ts_text)
        if at is not None:
            samples[at.astimezone(LOCAL_TZ)][BATTERY_METRICS[metric_key]] = value
    if not samples:
        return [], unavailable

    points = []
    for at, values in sorted(samples.items()):
        power = values.get("acPowerW")
        points.append({
            "atLocal": at.isoformat(),
            "socPct": values.get("socPct"),
            "acPowerW": power,
            "state": (
                None if power is None
                else "DISCHARGING" if power >= BATTERY_IDLE_W
                else "CHARGING" if power <= -BATTERY_IDLE_W
                else "IDLE"
            ),
        })

    active = [
        point["state"] for point in points
        if point["state"] in ("CHARGING", "DISCHARGING")
        and point["socPct"] is not None
        and point["socPct"] <= BATTERY_CYCLING_MAX_SOC
    ]
    switches = sum(a != b for a, b in zip(active, active[1:]))
    ordered = [samples[at] for at in sorted(samples)]

    def series(key):
        return [item[key] for item in ordered if item.get(key) is not None]

    soc = series("socPct")
    summary = {
        "available": True,
        "sampleCount": len(points),
        "firstSampleLocal": points[0]["atLocal"],
        "lastSampleLocal": points[-1]["atLocal"],
        "socPct": {
            "first": soc[0], "last": soc[-1], "min": min(soc), "max": max(soc),
        } if soc else None,
        "latest": {
            key: (series(key) or [None])[-1]
            for key in (
                "nominalCapacityKWh", "sohPct", "cellTempMinC", "cellTempMaxC",
                "bmsWarningMask", "bmsFaultMask",
            )
        },
        "lowSocCycling": {
            "detected": switches >= BATTERY_CYCLING_MIN_SWITCHES,
            "switches": switches,
            "maxSocPct": BATTERY_CYCLING_MAX_SOC,
        },
        "eligibleForHouseBalance": False,
    }
    return points, summary


def _project_action(action):
    if not isinstance(action, dict):
        return None

    # Canonical planner-history stores dynamic-shadow-plan.json, whose
    # executable planning decisions live in plan["slots"]. Do not use the
    # separate website publish projection (plan.plan.actions) as historical
    # decision authority.
    start = action.get("slot_start_utc") or action.get("start")
    return {
        "start": start,
        "localDate": action.get("localDate"),
        "pvForecastW": action.get("pvForecastW"),
        "baseLoadForecastW": action.get("baseLoadForecastW"),
        "quattForecastW": action.get("quattForecastW"),
        "forecastExportBeforeFlexW": action.get("forecastExportBeforeFlexW"),
        "correctedExportBeforeFlexW": action.get("correctedExportBeforeFlexW"),
        "confidence": action.get("confidence"),
        "wwPlanW": action.get("wwPlanW"),
        "wwAllocationReason": action.get("wwAllocationReason"),
        "wwCandidatePvCoverage": action.get("wwCandidatePvCoverage"),
        "wwCandidateGridImportW": action.get("wwCandidateGridImportW"),
        "wwCandidateSourceEligible": action.get("wwCandidateSourceEligible"),
        "evPlanW": action.get("evPlanW"),
        "evPlanA": action.get("evPlanA"),
        "evPlanPhaseMode": action.get("evPlanPhaseMode"),
        "evAllocationReason": action.get("evAllocationReason"),
        "evOpportunityWindowId": action.get("evOpportunityWindowId"),
        "evOpportunityWindowClass": action.get("evOpportunityWindowClass"),
        "evOpportunityWindowSelectionReason": action.get(
            "evOpportunityWindowSelectionReason"
        ),
        "evOpportunityWindowPvCoverage": action.get(
            "evOpportunityWindowPvCoverage"
        ),
        "evDeadlineRequired": action.get("evDeadlineRequired"),
        "quookerMode": action.get("quookerMode"),
        "quookerPlanW": action.get("quookerPlanW"),
        "quookerOpportunityAllowed": action.get("quookerOpportunityAllowed"),
        "gridImportAfterFlexW": action.get("gridImportAfterFlexW"),
        "gridExportAfterFlexW": action.get("gridExportAfterFlexW"),
    }


def _planner_decision_window(day, anchors):
    if not os.path.exists(PLANNER_DB) or not anchors:
        return []

    start, end = _bounds(day)
    query_start = start - timedelta(hours=2)
    with sqlite3.connect(f"file:{PLANNER_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        rows = db.execute(
            """
            SELECT generated_at_utc,snapshot_zlib
            FROM planner_snapshots
            WHERE generated_at_utc>=? AND generated_at_utc<?
            ORDER BY generated_at_utc
            """,
            (_iso_z(query_start), _iso_z(end)),
        ).fetchall()

    snapshots = []
    for generated_text, blob in rows:
        generated = _parse_ts(generated_text)
        if generated is None:
            continue
        try:
            payload = json.loads(zlib.decompress(blob).decode("utf-8"))
        except (TypeError, ValueError, zlib.error, json.JSONDecodeError):
            continue
        snapshots.append((generated.astimezone(timezone.utc), payload))

    out = []
    seen = set()
    for anchor in anchors:
        anchor_utc = anchor.astimezone(timezone.utc)
        eligible = [item for item in snapshots if item[0] <= anchor_utc]
        if not eligible:
            continue
        generated, snapshot = eligible[-1]
        age_min = (anchor_utc - generated).total_seconds() / 60.0
        if age_min > 90:
            continue

        plan = snapshot.get("plan") or {}
        context = snapshot.get("context") or {}
        slots = plan.get("slots") or []
        selected = None
        for action in slots:
            action_start = _parse_ts(
                action.get("slot_start_utc") or action.get("start")
            )
            if action_start is None:
                continue
            action_start_utc = action_start.astimezone(timezone.utc)
            action_end_utc = action_start_utc + timedelta(minutes=15)
            if action_start_utc <= anchor_utc < action_end_utc:
                selected = action
                break

        dedupe_key = (generated.isoformat(), (selected or {}).get("start"))
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        realtime = context.get("realtime") or plan.get("realtime") or {}
        tesla_context = context.get("tesla") or {}
        deadline = tesla_context.get("deadline") or plan.get("deadlinePlan") or {}
        guardrails = plan.get("guardrails") or {}
        warm_water = context.get("warmWater") or {}
        out.append({
            "anchorLocal": anchor.isoformat(),
            "snapshotGeneratedAtLocal": generated.astimezone(LOCAL_TZ).isoformat(),
            "snapshotAgeMinutes": round(age_min, 1),
            "contextSource": context.get("contextSource"),
            "objective": snapshot.get("objective") or plan.get("objective"),
            "realtime": {
                "actualP1ExportW": realtime.get("actualP1ExportW"),
                "recentLocalAccuracy": realtime.get("recentLocalAccuracy"),
                "p1CorrectionPolicy": realtime.get("p1CorrectionPolicy"),
            },
            "deadline": {
                key: deadline.get(key)
                for key in (
                    "active", "connected", "remainingKWh", "deadlineAt",
                    "reserveNeedKWh", "reserveAddedKWh", "feasibleWithinVisibleHorizon",
                )
                if key in deadline
            },
            "guardrails": {
                key: guardrails.get(key)
                for key in (
                    "wwSourceMode", "wwElectricalFlexEligible", "wwSourceBlockReason",
                    "wwDeadlineLocal", "wwMinRunMinutes",
                    "quookerPolicy", "quookerModeledPowerW",
                    "quookerEnergyBudgetKWh", "quookerExpectedHeatMinutes",
                    "quookerOpportunityStartExportW",
                    "quookerOpportunityStopImportW",
                    "quookerWeekdayForcedLocal", "quookerWeekendForcedLocal",
                    "teslaRole", "evDeadlineHardConstraint",
                    "contractPolicyEnforced", "inputFreshnessFailClosed",
                )
                if key in guardrails
            },
            "warmWaterContext": {
                key: warm_water.get(key)
                for key in (
                    "date", "goalReached", "remainingFallbackMin",
                    "expectedDailyEnergyKWh", "plannedDemandMin",
                    "remainingPlannedDemandMin", "electricalRemainingDemandMin",
                    "heatingMinToday", "sourceMode", "electricalFlexEligible",
                    "sourceBlockReason", "requiredSlots", "allocatedSlots",
                    "comfortFeasible", "deadlineLocal", "allocationPolicy",
                )
                if key in warm_water
            },
            "action": _project_action(selected),
        })
    return out[-12:]



def _solar_outlook(day, now=None):
    """Solar forecast of the latest plan; only for today and at most 24 hours ahead."""
    now = now or datetime.now(timezone.utc)
    unavailable = {"available": False, "reason": "NO_CURRENT_PLAN"}
    if day != now.astimezone(LOCAL_TZ).date() or not os.path.exists(PLANNER_DB):
        return unavailable
    with sqlite3.connect(f"file:{PLANNER_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute(
            "SELECT generated_at_utc,snapshot_zlib FROM planner_snapshots"
            " WHERE generated_at_utc>=? ORDER BY generated_at_utc DESC LIMIT 1",
            (_iso_z(now - timedelta(minutes=90)),),
        ).fetchone()
    if not row:
        return unavailable
    try:
        slots = json.loads(zlib.decompress(row[1]).decode("utf-8"))["plan"]["slots"]
        dates = defaultdict(lambda: [0, 0.0, 0.0])
        for slot in slots:
            total = dates[_parse_ts(slot["slot_start_utc"]).astimezone(LOCAL_TZ).date()]
            total[0] += 1
            total[1] += float(slot["pvForecastW"]) / 4000
            total[2] += float(slot["forecastExportBeforeFlexW"]) / 4000
    except (KeyError, TypeError, ValueError, AttributeError, zlib.error):
        return unavailable
    return {
        "available": True,
        "generatedAtLocal": _parse_ts(row[0]).astimezone(LOCAL_TZ).isoformat(),
        "dates": [{
            "date": item.isoformat(), "hours": round(count / 4, 1),
            "pvKWh": round(pv, 1), "surplusKWh": round(surplus, 1),
        } for item, (count, pv, surplus) in sorted(dates.items())],
    }


def _bool_db(value):
    if value is True:
        return 1
    if value is False:
        return 0
    return None


def _quooker_events(day):
    start, end = _bounds(day)
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='quooker_control_events'"
        ).fetchone()
        if not exists:
            return []

        available = {
            row[1] for row in db.execute(
                "PRAGMA table_info(quooker_control_events)"
            )
        }

        def column(name):
            return name if name in available else f"NULL AS {name}"

        selected = [
            "ts_utc",
            "control_mode",
            "control_target_on",
            "control_reason",
            "modeled_power_w",
            "avg_grid_w",
            "p1_fresh",
            "start_export_w",
            "stop_import_w",
            column("actuator_schema"),
            column("actuator_mode"),
            "actuator_control_valid",
            "actuator_control_fresh",
            "actuator_desired_on",
            "actuator_actual_on",
            column("actuator_actual_on_before"),
            column("actuator_actual_on_after"),
            "actuator_would_write",
            column("actuator_write_error"),
            "actuator_reason",
            "detector_valid",
            "detector_switch_on",
            "detector_active",
            "detector_status",
            "detector_power_w",
            "detector_reason",
            "detector_last_heating_at",
            "detector_last_heating_power_w",
            "physical_write_performed",
            column("raw_json"),
        ]
        rows = db.execute(
            f"""
            SELECT {",".join(selected)}
            FROM quooker_control_events
            WHERE ts_utc>=? AND ts_utc<?
            ORDER BY ts_utc
            """,
            (_iso_z(start), _iso_z(end)),
        ).fetchall()

    out = []
    for row in rows:
        (
            ts_text, mode, target_on, control_reason,
            modeled_w, avg_grid_w, p1_fresh, start_export_w, stop_import_w,
            actuator_schema, actuator_mode, actuator_valid, actuator_fresh,
            desired_on, actual_on, actual_on_before, actual_on_after,
            would_write, actuator_write_error, actuator_reason,
            detector_valid, switch_on, active, detector_status,
            detector_power_w, detector_reason, last_heating_at,
            last_heating_power_w, physical_write, raw_json,
        ) = row

        raw_actuator = {}
        if raw_json:
            try:
                raw_payload = json.loads(raw_json)
                candidate = raw_payload.get("actuator")
                if isinstance(candidate, dict):
                    raw_actuator = candidate
            except (json.JSONDecodeError, TypeError):
                pass

        raw_safety = (
            raw_actuator.get("safety")
            if isinstance(raw_actuator.get("safety"), dict)
            else {}
        )
        actuator_schema = actuator_schema or raw_actuator.get("schema")
        actuator_mode = actuator_mode or raw_actuator.get("mode")
        if actual_on_before is None:
            actual_on_before = _bool_db(raw_actuator.get("actualOnBefore"))
        if actual_on_after is None:
            actual_on_after = _bool_db(raw_actuator.get("actualOnAfter"))
        if actual_on is None:
            actual_on = _bool_db(raw_actuator.get("actualOn"))
        if actuator_write_error is None:
            actuator_write_error = raw_actuator.get("writeError")
        if physical_write != 1 and (
            raw_actuator.get("physicalWritePerformed") is True
            or raw_safety.get("physicalWritePerformed") is True
        ):
            physical_write = 1

        if actuator_mode is None and would_write is not None:
            actuator_mode = "SHADOW"

        effective_actual = (
            actual_on_after
            if actual_on_after is not None
            else actual_on
            if actual_on is not None
            else actual_on_before
        )

        local = datetime.fromisoformat(
            ts_text.replace("Z", "+00:00")
        ).astimezone(LOCAL_TZ)
        out.append({
            "atLocal": local.isoformat(),
            "control": {
                "mode": mode,
                "targetOn": None if target_on is None else target_on == 1,
                "reason": control_reason,
                "modeledPowerW": modeled_w,
                "avgGridW": avg_grid_w,
                "p1Fresh": None if p1_fresh is None else p1_fresh == 1,
                "startExportW": start_export_w,
                "stopImportW": stop_import_w,
            },
            "actuator": {
                "schema": actuator_schema,
                "mode": actuator_mode or "UNKNOWN",
                "controlValid": None if actuator_valid is None else actuator_valid == 1,
                "controlFresh": None if actuator_fresh is None else actuator_fresh == 1,
                "desiredOn": None if desired_on is None else desired_on == 1,
                "actualOn": None if effective_actual is None else effective_actual == 1,
                "actualOnBefore": (
                    None if actual_on_before is None else actual_on_before == 1
                ),
                "actualOnAfter": (
                    None if actual_on_after is None else actual_on_after == 1
                ),
                "wouldWrite": None if would_write is None else would_write == 1,
                "physicalWritePerformed": physical_write == 1,
                "writeError": actuator_write_error,
                "reason": actuator_reason,
            },
            "detector": {
                "valid": None if detector_valid is None else detector_valid == 1,
                "switchOn": None if switch_on is None else switch_on == 1,
                "active": None if active is None else active == 1,
                "status": detector_status,
                "powerW": detector_power_w,
                "reason": detector_reason,
                "lastHeatingAt": last_heating_at,
                "lastHeatingPowerW": last_heating_power_w,
            },
            "physicalWritePerformed": physical_write == 1,
        })
    return out




def _semantic_events(day):
    start, end = _bounds(day)
    coverage = {
        "available": False,
        "schema": None,
        "commissionedAt": None,
        "historicalBackfill": False,
        "eventCount": 0,
        "oldestEventAt": None,
        "newestEventAt": None,
    }

    if not os.path.exists(HISTORY_DB):
        return [], coverage

    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "semantic_events" not in tables:
            return [], coverage

        coverage["available"] = True
        if "semantic_event_meta" in tables:
            meta = dict(db.execute(
                "SELECT key,value_text FROM semantic_event_meta"
            ).fetchall())
            coverage["schema"] = meta.get("schema")
            commissioned = _parse_ts(meta.get("commissioned_at_utc"))
            coverage["commissionedAt"] = (
                commissioned.astimezone(LOCAL_TZ).isoformat()
                if commissioned is not None
                else meta.get("commissioned_at_utc")
            )

        stats = db.execute(
            """
            SELECT COUNT(*),MIN(ts_utc),MAX(ts_utc)
            FROM semantic_events
            """
        ).fetchone()
        coverage["eventCount"] = int(stats[0] or 0)
        coverage["oldestEventAt"] = stats[1]
        coverage["newestEventAt"] = stats[2]

        rows = db.execute(
            """
            SELECT
                ts_utc,event_type,domain,subject,state_key,
                provenance_class,source_name,source_at_utc,
                before_json,after_json,details_json
            FROM semantic_events
            WHERE ts_utc>=? AND ts_utc<?
            ORDER BY ts_utc,id
            """,
            (_iso_z(start), _iso_z(end)),
        ).fetchall()

    out = []
    for (
        ts_text,event_type,domain,subject,state_key,
        provenance,source_name,source_at,
        before_json,after_json,details_json,
    ) in rows:
        ts = _parse_ts(ts_text)
        if ts is None:
            continue

        def decode(value, fallback):
            if value is None:
                return fallback
            try:
                return json.loads(value)
            except (json.JSONDecodeError, TypeError):
                return fallback

        out.append({
            "atLocal": ts.astimezone(LOCAL_TZ).isoformat(),
            "eventType": event_type,
            "domain": domain,
            "subject": subject,
            "stateKey": state_key,
            "provenanceClass": provenance,
            "sourceName": source_name,
            "sourceAt": source_at,
            "before": decode(before_json, None),
            "after": decode(after_json, None),
            "details": decode(details_json, {}),
        })

    return out, coverage


def _flex_context_window(day, anchors):
    if not os.path.exists(PLANNER_DB) or not anchors:
        return []

    start, end = _bounds(day)
    query_start = start - timedelta(hours=2)
    with sqlite3.connect(f"file:{PLANNER_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='flex_context_snapshots'"
        ).fetchone()
        if not exists:
            return []
        rows = db.execute(
            """
            SELECT captured_at_utc,snapshot_zlib
            FROM flex_context_snapshots
            WHERE captured_at_utc>=? AND captured_at_utc<?
            ORDER BY captured_at_utc
            """,
            (_iso_z(query_start), _iso_z(end)),
        ).fetchall()

    snapshots = []
    for captured_text, blob in rows:
        captured = _parse_ts(captured_text)
        if captured is None:
            continue
        try:
            payload = json.loads(zlib.decompress(blob).decode("utf-8"))
        except (TypeError, ValueError, zlib.error, json.JSONDecodeError):
            continue
        if payload.get("schema") != "EMS_PI_FLEX_CONTEXT_SNAPSHOT_V0.1":
            continue
        snapshots.append((captured.astimezone(timezone.utc), payload))

    out = []
    seen = set()
    for anchor in anchors:
        anchor_utc = anchor.astimezone(timezone.utc)
        eligible = [item for item in snapshots if item[0] <= anchor_utc]
        if not eligible:
            continue
        captured, payload = eligible[-1]
        age_min = (anchor_utc - captured).total_seconds() / 60.0
        if age_min > 30:
            continue

        dedupe = captured.isoformat()
        if dedupe in seen:
            continue
        seen.add(dedupe)
        item = dict(payload)
        item["anchorLocal"] = anchor.isoformat()
        item["snapshotCapturedAtLocal"] = captured.astimezone(LOCAL_TZ).isoformat()
        item["snapshotAgeMinutes"] = round(age_min, 1)
        out.append(item)

    return out[-12:]


def _forecast_vs_actual_15m(day, anchors):
    start, end = _bounds(day)
    with sqlite3.connect(f"file:{HISTORY_DB}?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "measurements_15m" not in tables or "pv_forecast_v2_archive" not in tables:
            return {
                "available": False,
                "reason": "CANONICAL_15M_OR_FORECAST_ARCHIVE_MISSING",
                "summary": {},
                "slots": [],
            }

        actual_rows = db.execute(
            """
            SELECT m.slot_start_utc,d.device_key,m.value_avg,m.energy_wh,m.quality
            FROM measurements_15m m
            JOIN devices d ON d.id=m.device_id
            JOIN metrics x ON x.id=m.metric_id
            WHERE m.slot_start_utc>=? AND m.slot_start_utc<?
              AND x.metric_key='electrical_power_w'
              AND d.device_key IN (
                'grid_p1','pv_solaredge','pv_goodwe4200','pv_goodwe2000',
                'tesla','boiler'
              )
              AND m.quality IN ('complete','partial')
            ORDER BY m.slot_start_utc
            """,
            (_iso_z(start), _iso_z(end)),
        ).fetchall()

        forecast_rows = db.execute(
            """
            SELECT f.slot_start_utc,f.forecast_w,f.confidence,f.model_basis,f.generated_at
            FROM pv_forecast_v2_archive f
            WHERE f.slot_start_utc>=? AND f.slot_start_utc<?
              AND f.generated_at = (
                SELECT MAX(f2.generated_at)
                FROM pv_forecast_v2_archive f2
                WHERE f2.slot_start_utc=f.slot_start_utc
                  AND julianday(f2.generated_at) <=
                      julianday(f.slot_start_utc) - (12.0/24.0)
              )
            ORDER BY f.slot_start_utc
            """,
            (_iso_z(start), _iso_z(end)),
        ).fetchall()

    slots = {}
    for slot_text, device_key, value_avg, energy_wh, quality in actual_rows:
        item = slots.setdefault(slot_text, {
            "pvEnergyWh": 0.0,
            "pvSeen": set(),
            "exportKWh": None,
            "evPowerW": None,
            "boilerPowerW": None,
            "qualities": set(),
        })
        item["qualities"].add(str(quality))
        if device_key.startswith("pv_") and energy_wh is not None:
            item["pvEnergyWh"] += max(0.0, float(energy_wh))
            item["pvSeen"].add(device_key)
        elif device_key == "grid_p1" and energy_wh is not None:
            item["exportKWh"] = round(max(0.0, -float(energy_wh) / 1000.0), 6)
        elif device_key == "tesla" and value_avg is not None:
            item["evPowerW"] = round(float(value_avg), 1)
        elif device_key == "boiler" and value_avg is not None:
            item["boilerPowerW"] = round(float(value_avg), 1)

    forecasts = {}
    for slot_text, forecast_w, confidence, model_basis, generated_at in forecast_rows:
        slot_dt = _parse_ts(slot_text)
        generated_dt = _parse_ts(generated_at)
        forecasts[slot_text] = {
            "forecastW": float(forecast_w),
            "confidence": confidence,
            "modelBasis": model_basis,
            "generatedAt": generated_at,
            "leadMinutes": (
                None if slot_dt is None or generated_dt is None
                else round((slot_dt - generated_dt).total_seconds() / 60.0, 1)
            ),
        }

    comparable = []
    details_by_key = {}
    canonical_pv = _canonical_pv_w(day, 15)
    required_pv = {"pv_solaredge", "pv_goodwe4200", "pv_goodwe2000"}
    for slot_text in sorted(set(slots) | set(forecasts)):
        actual = slots.get(slot_text) or {}
        forecast = forecasts.get(slot_text)
        pv_seen = actual.get("pvSeen") or set()
        if canonical_pv is None:
            pv_actual_kwh = (
                round(actual.get("pvEnergyWh", 0.0) / 1000.0, 6)
                if required_pv.issubset(pv_seen)
                else None
            )
        else:
            watts = canonical_pv.get(_parse_ts(slot_text).astimezone(timezone.utc))
            pv_actual_kwh = None if watts is None else round(watts / 4000.0, 6)
        forecast_kwh = (
            None if forecast is None
            else round(forecast["forecastW"] * 0.25 / 1000.0, 6)
        )
        error_kwh = (
            None if pv_actual_kwh is None or forecast_kwh is None
            else round(pv_actual_kwh - forecast_kwh, 6)
        )
        actual_avg_w = (
            None if pv_actual_kwh is None
            else round(pv_actual_kwh * 4000.0, 1)
        )
        error_w = (
            None if actual_avg_w is None or forecast is None
            else round(actual_avg_w - forecast["forecastW"], 1)
        )
        detail = {
            "startLocal": (
                _parse_ts(slot_text).astimezone(LOCAL_TZ).isoformat()
                if _parse_ts(slot_text) is not None else slot_text
            ),
            "pvForecastW": None if forecast is None else round(forecast["forecastW"], 1),
            "pvActualAvgW": actual_avg_w,
            "pvForecastKWh": forecast_kwh,
            "pvActualKWh": pv_actual_kwh,
            "pvErrorKWhActualMinusForecast": error_kwh,
            "pvErrorWActualMinusForecast": error_w,
            "exportKWh": actual.get("exportKWh"),
            "evPowerW": actual.get("evPowerW"),
            "boilerPowerW": actual.get("boilerPowerW"),
            "forecastConfidence": None if forecast is None else forecast.get("confidence"),
            "forecastModelBasis": None if forecast is None else forecast.get("modelBasis"),
            "forecastGeneratedAt": None if forecast is None else forecast.get("generatedAt"),
            "forecastLeadMinutes": None if forecast is None else forecast.get("leadMinutes"),
            "actualQuality": sorted(actual.get("qualities") or []),
        }
        details_by_key[slot_text] = detail
        if error_w is not None:
            comparable.append((slot_text, detail))

    summary = {
        "selection": "FIXED_LEAD_12H_NO_HINDSIGHT",
        "slotCount": len(comparable),
        "forecastKWh": round(sum(x[1]["pvForecastKWh"] for x in comparable), 3)
            if comparable else 0.0,
        "actualKWh": round(sum(x[1]["pvActualKWh"] for x in comparable), 3)
            if comparable else 0.0,
        "biasKWhActualMinusForecast": round(
            sum(x[1]["pvErrorKWhActualMinusForecast"] for x in comparable), 3
        ) if comparable else 0.0,
        "meanAbsoluteErrorW": round(
            sum(abs(x[1]["pvErrorWActualMinusForecast"]) for x in comparable)
            / len(comparable), 1
        ) if comparable else None,
    }

    priority = []
    for anchor in anchors:
        anchor_utc = anchor.astimezone(timezone.utc)
        for slot_text in details_by_key:
            slot_dt = _parse_ts(slot_text)
            if slot_dt is not None and abs(
                (slot_dt.astimezone(timezone.utc) - anchor_utc).total_seconds()
            ) <= 30 * 60:
                priority.append(slot_text)

    priority.extend(
        key for key, detail in sorted(
            comparable,
            key=lambda item: abs(item[1]["pvErrorWActualMinusForecast"]),
            reverse=True,
        )[:8]
    )
    priority.extend(
        key for key, detail in sorted(
            details_by_key.items(),
            key=lambda item: item[1].get("exportKWh") or 0.0,
            reverse=True,
        )[:8]
    )

    selected = []
    seen = set()
    for key in priority:
        if key in seen:
            continue
        seen.add(key)
        selected.append(key)
        if len(selected) >= 24:
            break

    return {
        "available": bool(forecasts),
        "summary": summary,
        "slots": [details_by_key[key] for key in sorted(selected)],
    }


def build_evidence(day, question="", conversation_context=None):
    conversation_context = conversation_context or []
    performance = _load_performance(day)
    ev_control_all = _ev_control_events(day)

    explicit_anchors = _explicit_question_anchors(question, day)
    context_anchors = (
        []
        if explicit_anchors
        else _context_followup_anchors(
            question, day, conversation_context
        )
    )
    selected_time_anchors = explicit_anchors or context_anchors
    topics = _question_topics(question, conversation_context)

    if selected_time_anchors:
        anchors = selected_time_anchors
    else:
        anchors = _question_anchors(
            question, day, performance, ev_control_all
        )

    ev_telemetry_all = _ev_telemetry(day)
    quooker_events_all = _quooker_events(day)
    semantic_events_all, semantic_event_coverage = _semantic_events(day)
    _annotate_deadline_execution(ev_telemetry_all, ev_control_all)
    deadline_outcomes = _deadline_outcomes(semantic_events_all)
    _annotate_deadline_release(deadline_outcomes, ev_control_all)
    current_deadline_command = _current_deadline_command(day)
    timeline_all = _timeline(day)
    battery_all, battery_summary = _battery(day)
    energy_periods = _energy_periods(day)
    consumer_overview = _consumer_overview(energy_periods, day)
    if any(
        gap["date"] == day.isoformat() and gap["meterKWh"] > gap["recordedPowerKWh"]
        for gap in consumer_overview.get("teslaDataGaps", [])
    ):
        hidden = _hidden_charging(day, ev_control_all)
        _mark_unreliable_charger_data(
            hidden, timeline_all, ev_telemetry_all, ev_control_all)
        consumer_overview["probableUnrecordedCharging"] = [
            {"fromLocal": lo.astimezone(LOCAL_TZ).isoformat(),
             "toLocal": hi.astimezone(LOCAL_TZ).isoformat()}
            for lo, hi in hidden
        ]
    quatt_performance = None
    if not topics or "HEATING_WW" in topics:
        quatt_performance = _quatt_performance(day)
    ev_surplus_day = None
    if not topics or {"EV", "PV_FLEX"} & set(topics):
        ev_surplus_day = _ev_surplus_day(day, ev_telemetry_all)

    constrained_replay = None
    constrained_replay_relevant = (
        not topics
        or "EV" in topics
        or "PV_FLEX" in topics
    )
    if constrained_replay_relevant:
        constrained_replay = _project_constrained_replay(
            _load_constrained_replay(day),
            selected_time_anchors,
        )

    original_counts = {
        "timeline5m": len(timeline_all),
        "evTelemetry5m": len(ev_telemetry_all),
        "evControlEvents": len(ev_control_all),
        "quookerEvents": len(quooker_events_all),
        "semanticEvents": len(semantic_events_all),
        "batteryTelemetry5m": len(battery_all),
        "constrainedReplayWindows": (
            len((constrained_replay or {}).get("selectedWindows") or [])
            if constrained_replay_relevant
            else 0
        ),
    }

    timeline = list(timeline_all)
    ev_telemetry = list(ev_telemetry_all)
    ev_control = list(ev_control_all)
    quooker_events = list(quooker_events_all)
    semantic_events = list(semantic_events_all)
    battery = list(battery_all)
    compacted_fields = []
    omitted_fields = []

    if selected_time_anchors:
        timeline = _select_points_near_anchors(
            timeline_all, selected_time_anchors
        )
        ev_telemetry = _select_points_near_anchors(
            ev_telemetry_all, selected_time_anchors
        )
        ev_control = _select_points_near_anchors(
            ev_control_all, selected_time_anchors
        )
        quooker_events = _select_points_near_anchors(
            quooker_events_all, selected_time_anchors
        )
        semantic_events = _select_points_near_anchors(
            semantic_events_all, selected_time_anchors
        )
        battery = _select_points_near_anchors(
            battery_all, selected_time_anchors
        )
        mode = (
            "EXPLICIT_TIME_WINDOW"
            if explicit_anchors
            else "CONTEXT_TIME_WINDOW"
        )

    # Resolve time and topic relevance before any lossy day compaction.
    # Keep original_counts at the eligible day-reader boundary; omissions
    # and compaction describe distinct operations.
    if topics:
        if "EV" not in topics:
            if ev_telemetry:
                omitted_fields.append("evTelemetry5m")
            if ev_control:
                omitted_fields.append("evControlEvents")
            if deadline_outcomes:
                omitted_fields.append("deadlineOutcomes")
            deadline_outcomes = []
            ev_telemetry = []
            ev_control = []
        if not {"BATTERY", "EV", "PV_FLEX"} & set(topics):
            if battery_all:
                omitted_fields.append("batteryTelemetry5m")
            battery, battery_summary = [], None
        if "QUOOKER" not in topics:
            if quooker_events:
                omitted_fields.append("quookerEvents")
            quooker_events = []
        if "EV" not in topics and "PV_FLEX" not in topics:
            if constrained_replay is not None:
                omitted_fields.append("constrainedReplay")
            constrained_replay = None

        if "PV_FLEX" not in topics:
            allowed_semantic_domains = set()
            if "EV" in topics:
                allowed_semantic_domains.update(("EV", "FLEX"))
            if "HEATING_WW" in topics:
                allowed_semantic_domains.update(
                    ("HEATING", "WARM_WATER", "FLEX")
                )
            filtered_semantic = [
                event for event in semantic_events
                if event.get("domain") in allowed_semantic_domains
            ]
            if len(filtered_semantic) < len(semantic_events):
                omitted_fields.append("semanticEvents")
            semantic_events = filtered_semantic

    if not selected_time_anchors:
        relevant_counts = {
            "timeline5m": len(timeline),
            "evTelemetry5m": len(ev_telemetry),
            "evControlEvents": len(ev_control),
            "quookerEvents": len(quooker_events),
            "semanticEvents": len(semantic_events),
            "batteryTelemetry5m": len(battery),
        }
        battery = _bounded_points(
            battery,
            DAY_SCOPE_LIMITS["batteryTelemetry5m"],
            change_paths=(("state",),),
        )
        timeline = _bounded_points(
            timeline,
            DAY_SCOPE_LIMITS["timeline5m"],
            change_paths=(
                ("washerActive",),
                ("dryerActive",),
            ),
        )
        ev_telemetry = _bounded_points(
            ev_telemetry,
            DAY_SCOPE_LIMITS["evTelemetry5m"],
            change_paths=(
                ("connected",),
                ("charging",),
                ("observedPhaseMode",),
                ("chargeState",),
                ("deadlineExecution",),
                ("managerDecision",),
                ("managerReason",),
            ),
        )
        ev_control = _bounded_points(
            ev_control,
            DAY_SCOPE_LIMITS["evControlEvents"],
            change_paths=(
                ("gateStatus",),
                ("actuatorStatus",),
                ("actuatorReason",),
                ("transitionStage",),
                ("transitionFailure",),
                ("chargeState",),
                ("deviceHealthStatus",),
                ("phaseMode",),
                ("intentReason",),
                ("deadlineExecution",),
                ("realtimePhaseReason",),
                ("realtimeCurrentReason",),
            ("easeeRequestedA",),
            ("easeeOfferedA",),
            ("easeeMeasureW",),
            ("equalizerPhaseCurrentsA", "l1"),
            ("equalizerPhaseCurrentsA", "l2"),
            ("equalizerPhaseCurrentsA", "l3"),
            ),
            important=lambda point: bool(
                point.get("physicalWritePerformed")
                or point.get("transitionFailure")
                or point.get("gateErrors")
            ),
        )
        quooker_events = _bounded_points(
            quooker_events,
            DAY_SCOPE_LIMITS["quookerEvents"],
            change_paths=(
                ("control", "targetOn"),
                ("actuator", "mode"),
                ("actuator", "actualOn"),
                ("detector", "active"),
                ("detector", "status"),
                ("physicalWritePerformed",),
            ),
            important=lambda point: bool(
                point.get("physicalWritePerformed")
                or (point.get("actuator") or {}).get("writeError")
            ),
        )

        semantic_events = _bounded_points(
            semantic_events,
            DAY_SCOPE_LIMITS["semanticEvents"],
            change_paths=(
                ("eventType",),
                ("domain",),
                ("subject",),
            ),
            important=lambda point: (
                point.get("provenanceClass") == "USER_INTENT_COMMAND"
            ),
        )

        for field, after in (
            ("timeline5m", timeline),
            ("evTelemetry5m", ev_telemetry),
            ("evControlEvents", ev_control),
            ("quookerEvents", quooker_events),
            ("semanticEvents", semantic_events),
            ("batteryTelemetry5m", battery),
        ):
            if len(after) < relevant_counts[field]:
                compacted_fields.append(field)

        mode = "TOPIC_DAY_SCOPE" if topics else "DAY_SCOPE_COMPACT"

    health = _load_health()
    planner_window = _planner_decision_window(day, anchors)
    flex_context_all = _flex_context_window(day, anchors)

    if selected_time_anchors:
        flex_context = flex_context_all
    else:
        flex_context = _bounded_points(
            flex_context_all,
            DAY_SCOPE_LIMITS["flexContextWindow"],
        )
        if len(flex_context) < len(flex_context_all):
            compacted_fields.append("flexContextWindow")

    _annotate_deadline_semantics(planner_window, flex_context)
    forecast_actual = _forecast_vs_actual_15m(day, anchors)

    selected_counts = {
        "timeline5m": len(timeline),
        "evTelemetry5m": len(ev_telemetry),
        "evControlEvents": len(ev_control),
        "quookerEvents": len(quooker_events),
        "semanticEvents": len(semantic_events),
        "batteryTelemetry5m": len(battery),
        "flexContextWindow": len(flex_context),
        "constrainedReplayWindows": len(
            (constrained_replay or {}).get("selectedWindows") or []
        ),
    }
    original_counts["flexContextWindow"] = len(flex_context_all)

    selection = {
        "mode": mode,
        "topics": topics,
        "conversationContextMessages": len(conversation_context),
        "explicitTimeAnchorsLocal": [
            anchor.isoformat() for anchor in explicit_anchors
        ],
        "contextTimeAnchorsLocal": [
            anchor.isoformat() for anchor in context_anchors
        ],
        "windowMinutesBefore": (
            EXPLICIT_TIME_WINDOW_MINUTES
            if selected_time_anchors
            else None
        ),
        "windowMinutesAfter": (
            EXPLICIT_TIME_WINDOW_MINUTES
            if selected_time_anchors
            else None
        ),
        "scopedFields": (
            [
                "timeline5m",
                "evTelemetry5m",
                "evControlEvents",
                "quookerEvents",
                "semanticEvents",
                "batteryTelemetry5m",
            ]
            if selected_time_anchors
            else []
        ),
        "compactedFields": sorted(set(compacted_fields)),
        "omittedFields": sorted(set(omitted_fields)),
        "originalCounts": original_counts,
        "selectedCounts": selected_counts,
    }

    evidence = {
        "schema": EVIDENCE_SCHEMA,
        "generatedAt": _iso_z(datetime.now(timezone.utc)),
        "dateLocal": day.isoformat(),
        "sourceAuthority": {
            "measurements": "ems-history.sqlite",
            "evTelemetry": "Homey canonical state push -> ems-history.sqlite",
            "evControlEvents": "Homey observability LAN push -> ems-history.sqlite",
            "quookerEvents": "Homey Quooker observability LAN push -> ems-history.sqlite",
            "battery": "read-only AlphaESS Modbus observation -> ems-history.sqlite; not part of the house balance",
            "solarOutlook": "latest frozen planner snapshot; forecast, not a measurement",
            "quattPerformance": "Quatt electricity and self-calculated heat in measurements_15m; P1 gas meter",
            "consumerOverview": "meters, measurements_15m energy and house_energy_intervals; always-on load and remainder are estimates",
            "energyPeriods": "differences of cumulative AlphaESS DC, Easee and P1 meters",
            "evSurplusDay": "derived from P1 and Tesla power plus the recorded connection state",
            "deadlineOutcomes": "derived from semantic_events deadline command and status changes",
            "semanticEvents": "Pi-local semantic observer -> ems-history.sqlite semantic_events",
            "currentDeadlineCommand": "Pi canonical runtime /home/jeroen/ems/data/tesla-deadline-command.json",
            "planner": "planner-history.sqlite frozen decision snapshots",
            "flexContext": "Pi-local Heating/WW shadow archive -> planner-history.sqlite",
            "forecastComparison": "pv_forecast_v2_archive fixed 12h lead + canonical measurements_15m",
            "performance": "EMS_PI_DAY_PERFORMANCE_V0.1",
            "pvPower": "house_energy_intervals.pv_total_kwh from 2026-10-25; Homey inverter power before",
            "constrainedReplay": "EMS_PI_CONSTRAINED_REPLAY_V0.1.1 via ems-constrained-replay",
            "currentHealth": "EMS_PI_HEALTH_V0.1 via ems-health",
        },
        "analysisAnchorsLocal": [anchor.isoformat() for anchor in anchors],
        "evidenceSelection": selection,
        "performance": performance,
        "timeline5m": timeline,
        "evTelemetry5m": ev_telemetry,
        "evControlEvents": ev_control,
        "quookerEvents": quooker_events,
        "semanticEvents": semantic_events,
        "batteryTelemetry5m": battery,
        "batterySummary": battery_summary,
        "evSurplusDay": ev_surplus_day,
        "energyPeriods": energy_periods,
        "consumerOverview": consumer_overview,
        "quattPerformance": quatt_performance,
        "solarOutlook": _solar_outlook(day),
        "semanticEventCoverage": semantic_event_coverage,
        "deadlineOutcomes": deadline_outcomes,
        "currentDeadlineCommand": current_deadline_command,
        "plannerDecisionWindow": planner_window,
        "flexContextWindow": flex_context,
        "forecastVsActual15m": forecast_actual,
        "constrainedReplay": constrained_replay,
        "piHealthCurrent": health,
        "limitations": [
            "For today, full-calendar-day coverage is not evidence completeness. Use coveragePctElapsed and elapsedCoverageStatus to judge elapsed-time measurement coverage.",
            "Recent conversation context is referential context only and is not EMS evidence. Factual claims still require support from the current evidence package.",
            "When evidenceSelection.mode is EXPLICIT_TIME_WINDOW or CONTEXT_TIME_WINDOW, timeline5m, evTelemetry5m, evControlEvents, quookerEvents and semanticEvents are intentionally scoped to the documented local window; absence outside that window is not evidence of no activity.",
            "When evidenceSelection.mode is TOPIC_DAY_SCOPE or DAY_SCOPE_COMPACT, compactedFields are bounded samples across the day and omittedFields were intentionally excluded as unrelated to the question; absence or omission is not evidence of no activity.",
            "evidenceSelection.inputBudget uses a conservative UTF-8 byte-based token estimate rather than the model tokenizer. If budget compaction is applied, budgetCompactedFields records the additional deterministic reductions; HARD_LIMIT_EXCEEDED prevents the model call.",
            "Planner and flex deadline values may retain historical deadlineAt/remainingKWh metadata; there deadlineSemantics.effective decides whether they constrain the referenced decision time. The planner snapshot copies a legacy flag, so effective=null means unknown. Use deadlineExecution for what drove charging and deadlineOutcomes for how a request ended.",
            "EV telemetry and control-event history only exist from their V0.2 commissioning onward; earlier gaps must not be backfilled by inference.",
            "Heating/WW flex-context history only exists from V0.4 flex-context archive commissioning onward; earlier gaps must not be backfilled from current JSON.",
            "Quooker adapter/actuator/detector history only exists from V0.4 Quooker evidence-push commissioning onward; earlier gaps must not be backfilled from current Homey Logic.",
            "Semantic event history begins at semanticEventCoverage.commissionedAt. Initial state is baseline-only and creates no synthetic event; absence before commissioning or at baseline is not proof that no change occurred.",
            "Semantic event provenance is explicit: USER_INTENT_COMMAND records intent but not physical execution; OBSERVED_STATE does not identify the actor; DERIVED_STATE is Pi-derived; SHADOW_DECISION is not a physical write.",
            "Heating progression remains SHADOW. Quooker actuator mode is evidence-driven: SHADOW desiredOn/wouldWrite does not prove a physical command; LIVE physicalWritePerformed=true does.",
            "For Quooker LIVE evidence, physicalWritePerformed=false can be an idempotent no-op when the requested state already matched; use actualOnBefore/actualOnAfter plus detector evidence for context.",
            "If a historical Quooker event has actuator.mode=UNKNOWN, do not infer a physical write from detector HEATING alone.",
            "Planner decision windows use the latest frozen snapshot at or before each analysis anchor; missing snapshots remain missing.",
            "PV forecast comparison uses a fixed 12-hour no-hindsight archive selection and must not substitute a later forecast.",
            "Observed phase mode is derived from measured phase currents; use explicit actuator/gate phase fields when control-event evidence exists.",
            "constrainedReplay classifications are deterministic replay outputs and must not be relabelled by the model. V0.1.1 scope is EV_EXPORT_ONLY: UNAVOIDABLE_EXPORT means unavoidable by the modeled EV path, not globally unavoidable by WW/Heating/appliance/battery flexibility.",
            "constrainedReplay selectedWindows is bounded evidence. Do not infer that omitted replay windows did not occur; use replay totals for day-level quantities.",
            "EV energy provenance is explicit in performance.metricSemantics: tesla_kwh is a sampled-power integral, flex PV/grid values are derived combined-flex allocations, and exact charged kWh requires an authoritative Easee cumulative meter delta.",
            "For EV energy totals, performance.evEnergyAccounting.authoritativeChargedEnergy is the only authoritative charged-kWh field when available. performance.metrics.tesla_kwh is sampled-power integration, and derivedSourceAllocation PV/grid coverage is an allocation model rather than a directly metered energy path.",
            "Current Pi health does not prove health at an earlier historical decision timestamp.",
            "Recent incident evidence is best-effort journal coverage until durable incident history is implemented.",
            "Export windows are observations and require constraint context before classifying them as missed opportunities.",
        ],
    }
    return _apply_model_input_budget(
        evidence,
        question,
        conversation_context,
    )

def _job_now():
    return datetime.now(timezone.utc)


def _ensure_job_schema(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS analysis_jobs (
            request_id TEXT PRIMARY KEY,
            question TEXT NOT NULL,
            day_local TEXT NOT NULL,
            status TEXT NOT NULL,
            response_json TEXT,
            error_reason TEXT,
            created_at_utc TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_analysis_jobs_updated
        ON analysis_jobs(updated_at_utc)
        """
    )


def _validate_request_id(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("REQUEST_ID_INVALID")
    value = value.strip()
    if (
        not value
        or len(value) > MAX_REQUEST_ID_CHARS
        or _REQUEST_ID_RE.fullmatch(value) is None
    ):
        raise ValueError("REQUEST_ID_INVALID")
    return value


def _job_cleanup(db, now):
    cutoff = _iso_z(now - timedelta(hours=JOB_RETENTION_HOURS))
    db.execute(
        "DELETE FROM analysis_jobs WHERE updated_at_utc < ?",
        (cutoff,),
    )


def _job_is_active(request_id):
    with _ACTIVE_JOB_LOCK:
        return request_id in _ACTIVE_JOB_IDS


def _job_release(request_id):
    with _ACTIVE_JOB_LOCK:
        _ACTIVE_JOB_IDS.discard(request_id)


def _job_claim(request_id, question, day):
    now = _job_now()
    now_text = _iso_z(now)
    day_text = day.isoformat()

    with _ACTIVE_JOB_LOCK:
        return _job_claim_locked(request_id, question, day_text, now, now_text)


def _job_claim_locked(request_id, question, day_text, now, now_text):
    with sqlite3.connect(JOBS_DB, timeout=3.0) as db:
        db.execute("PRAGMA busy_timeout=3000")
        _ensure_job_schema(db)
        _job_cleanup(db, now)
        cur = db.execute(
            """
            INSERT OR IGNORE INTO analysis_jobs (
                request_id,question,day_local,status,
                response_json,error_reason,created_at_utc,updated_at_utc
            )
            VALUES (?, ?, ?, 'PENDING', NULL, NULL, ?, ?)
            """,
            (request_id, question, day_text, now_text, now_text),
        )
        if cur.rowcount == 1:
            _ACTIVE_JOB_IDS.add(request_id)
            db.commit()
            return {"claimed": True, "status": "PENDING"}

        row = db.execute(
            """
            SELECT question,day_local,status,response_json,error_reason,updated_at_utc
            FROM analysis_jobs
            WHERE request_id=?
            """,
            (request_id,),
        ).fetchone()

        if row is None:
            raise RuntimeError("ANALYSIS_JOB_LOOKUP_FAILED")

        old_question, old_day, status, response_json, error_reason, updated_text = row
        if old_question != question or old_day != day_text:
            raise ValueError("REQUEST_ID_CONFLICT")

        if status == "PENDING":
            active_here = request_id in _ACTIVE_JOB_IDS
            updated = _parse_ts(updated_text)
            stale = (
                not active_here
                and (
                    updated is None
                    or (now - updated.astimezone(timezone.utc)).total_seconds()
                    > JOB_PENDING_STALE_SECONDS
                )
            )
            if stale:
                db.execute(
                    """
                    UPDATE analysis_jobs
                    SET response_json=NULL,error_reason=NULL,updated_at_utc=?
                    WHERE request_id=?
                    """,
                    (now_text, request_id),
                )
                _ACTIVE_JOB_IDS.add(request_id)
                db.commit()
                return {"claimed": True, "status": "PENDING", "reclaimed": True}

        db.commit()
        return {
            "claimed": False,
            "status": status,
            "response": (
                json.loads(response_json)
                if status == "OK" and response_json
                else None
            ),
            "reason": error_reason,
        }


def _job_complete(request_id, response):
    now_text = _iso_z(_job_now())
    encoded = json.dumps(
        response, separators=(",", ":"), ensure_ascii=False
    )
    try:
        with sqlite3.connect(JOBS_DB, timeout=3.0) as db:
            db.execute("PRAGMA busy_timeout=3000")
            _ensure_job_schema(db)
            db.execute(
                """
                UPDATE analysis_jobs
                SET status='OK',response_json=?,error_reason=NULL,updated_at_utc=?
                WHERE request_id=?
                """,
                (encoded, now_text, request_id),
            )
            db.commit()
    finally:
        _job_release(request_id)


def _job_fail(request_id, reason):
    now_text = _iso_z(_job_now())
    try:
        with sqlite3.connect(JOBS_DB, timeout=3.0) as db:
            db.execute("PRAGMA busy_timeout=3000")
            _ensure_job_schema(db)
            db.execute(
                """
                UPDATE analysis_jobs
                SET status='ERROR',response_json=NULL,error_reason=?,updated_at_utc=?
                WHERE request_id=?
                """,
                (str(reason)[:500], now_text, request_id),
            )
            db.commit()
    finally:
        _job_release(request_id)


def _job_get(request_id):
    with sqlite3.connect(JOBS_DB, timeout=3.0) as db:
        db.execute("PRAGMA busy_timeout=3000")
        _ensure_job_schema(db)
        row = db.execute(
            """
            SELECT status,response_json,error_reason,updated_at_utc
            FROM analysis_jobs
            WHERE request_id=?
            """,
            (request_id,),
        ).fetchone()

    if row is None:
        return None

    status, response_json, error_reason, updated_at = row
    public_status = status
    if status == "PENDING" and not _job_is_active(request_id):
        updated = _parse_ts(updated_at)
        if (
            updated is None
            or (_job_now() - updated.astimezone(timezone.utc)).total_seconds()
            > JOB_PENDING_STALE_SECONDS
        ):
            public_status = "STALE"

    return {
        "status": public_status,
        "response": (
            json.loads(response_json)
            if status == "OK" and response_json
            else None
        ),
        "reason": error_reason,
        "updatedAt": updated_at,
    }


def _evidence_summary(evidence):
    return {
        "performanceSchema": evidence["performance"].get("schema"),
        "timelinePoints": len(evidence["timeline5m"]),
        "evTelemetryPoints": len(evidence["evTelemetry5m"]),
        "evControlEvents": len(evidence["evControlEvents"]),
        "quookerEvents": len(evidence["quookerEvents"]),
        "semanticEvents": len(evidence["semanticEvents"]),
        "batteryPoints": len(evidence.get("batteryTelemetry5m") or []),
        "constrainedReplayWindows": len(
            (evidence.get("constrainedReplay") or {}).get("selectedWindows") or []
        ),
        "constrainedReplayAvailable": (
            (evidence.get("constrainedReplay") or {}).get("available")
            if evidence.get("constrainedReplay") is not None
            else None
        ),
        "semanticEventCoverage": evidence.get("semanticEventCoverage"),
        "currentDeadlineCommand": evidence.get("currentDeadlineCommand"),
        "plannerDecisionPoints": len(evidence["plannerDecisionWindow"]),
        "flexContextPoints": len(evidence["flexContextWindow"]),
        "forecastComparisonSlots": len(
            evidence["forecastVsActual15m"].get("slots") or []
        ),
        "piHealthStatus": evidence["piHealthCurrent"].get("status"),
        "evidenceSelectionMode": (
            evidence.get("evidenceSelection") or {}
        ).get("mode"),
        "evidenceSelectionTopics": (
            evidence.get("evidenceSelection") or {}
        ).get("topics") or [],
        "conversationContextMessages": (
            evidence.get("evidenceSelection") or {}
        ).get("conversationContextMessages") or 0,
        "inputBudget": (
            evidence.get("evidenceSelection") or {}
        ).get("inputBudget"),
        "limitations": evidence["limitations"],
    }


def _analysis_response(day, answer, response_id, evidence, request_id=None):
    result = {
        "schema": SCHEMA,
        "status": "OK",
        "readOnly": True,
        "controlWrites": False,
        "dateLocal": day.isoformat(),
        "model": MODEL,
        "modelResponseId": response_id,
        "answer": answer,
        "evidenceSummary": _evidence_summary(evidence),
    }
    if request_id is not None:
        result["requestId"] = request_id
    return result


def _extract_output_text(payload):
    texts = []
    for item in payload.get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
    return "\n".join(texts).strip()


def _model_refusal_present(payload):
    for item in payload.get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") == "refusal":
                return True
    return False


def _model_failure_reason(payload):
    status = str(payload.get("status") or "").strip().lower()
    incomplete = payload.get("incomplete_details") or {}
    incomplete_reason = str(incomplete.get("reason") or "").strip().lower()

    if status == "incomplete":
        if incomplete_reason == "max_output_tokens":
            return "MODEL_INCOMPLETE_MAX_OUTPUT_TOKENS"
        if incomplete_reason == "content_filter":
            return "MODEL_INCOMPLETE_CONTENT_FILTER"
        return "MODEL_INCOMPLETE"

    if _model_refusal_present(payload):
        return "MODEL_REFUSED"

    error = payload.get("error") or {}
    if isinstance(error, dict) and error:
        error_code = re.sub(
            r"[^A-Za-z0-9_-]+",
            "_",
            str(error.get("code") or "").strip(),
        )[:80]
        if error_code:
            return "MODEL_RESPONSE_ERROR:" + error_code
        return "MODEL_RESPONSE_ERROR"

    if status == "completed":
        return "MODEL_EMPTY_RESPONSE_COMPLETED"
    return "MODEL_EMPTY_RESPONSE"


def _model_token_usage(payload):
    usage = payload.get("usage") or {}
    output_details = usage.get("output_tokens_details") or {}
    return {
        "inputTokens": usage.get("input_tokens"),
        "outputTokens": usage.get("output_tokens"),
        "reasoningTokens": output_details.get("reasoning_tokens"),
        "totalTokens": usage.get("total_tokens"),
    }


def _model_response_diagnostics(payload, reason, duration_ms=None):
    incomplete = payload.get("incomplete_details") or {}
    error = payload.get("error") or {}
    result = {
        "event": "EMS_AI_MODEL_RESPONSE_FAILURE",
        "reason": reason,
        "responseId": payload.get("id"),
        "status": payload.get("status"),
        "durationMs": duration_ms,
        "incompleteReason": incomplete.get("reason"),
        "errorCode": error.get("code") if isinstance(error, dict) else None,
        "refusalPresent": _model_refusal_present(payload),
    }
    result.update(_model_token_usage(payload))
    return result


def _model_success_diagnostics(payload, duration_ms):
    result = {
        "event": "EMS_AI_MODEL_RESPONSE_SUCCESS",
        "responseId": payload.get("id"),
        "status": payload.get("status"),
        "durationMs": duration_ms,
    }
    result.update(_model_token_usage(payload))
    return result


def _raise_model_response_failure(payload, duration_ms=None):
    reason = _model_failure_reason(payload)
    print(
        json.dumps(
            _model_response_diagnostics(payload, reason, duration_ms),
            separators=(",", ":"),
            ensure_ascii=False,
        ),
        flush=True,
    )
    raise RuntimeError(reason)


def ask_model(question, evidence, conversation_context=None):
    if not OPENAI_API_KEY:
        raise RuntimeError("MODEL_NOT_CONFIGURED")

    estimated, _ = _estimate_model_input_tokens(
        question, evidence, conversation_context
    )
    if estimated > MODEL_INPUT_HARD_LIMIT_TOKENS:
        raise RuntimeError("MODEL_INPUT_BUDGET_EXCEEDED")

    body = json.dumps({
        "model": MODEL,
        "instructions": SYSTEM_INSTRUCTIONS,
        "input": _model_input_text(
            question, evidence, conversation_context
        ),
        "reasoning": {
            "effort": REASONING_EFFORT,
            "mode": "standard",
        },
        "max_output_tokens": MAX_OUTPUT_TOKENS,
    }).encode("utf-8")
    req = urlrequest.Request(
        OPENAI_RESPONSES_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": "Bearer " + OPENAI_API_KEY,
            "Content-Type": "application/json",
        },
    )
    model_started = monotonic()
    try:
        with urlrequest.urlopen(req, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urlerror.HTTPError as exc:
        error_code = ""
        try:
            failure = json.loads(exc.read().decode("utf-8"))
            error_code = str((failure.get("error") or {}).get("code") or "").strip()
        except Exception:
            error_code = ""
        reason = f"MODEL_HTTP_{exc.code}"
        if error_code:
            reason += ":" + error_code
        raise RuntimeError(reason) from exc
    except (urlerror.URLError, TimeoutError) as exc:
        raise RuntimeError("MODEL_UNAVAILABLE") from exc

    duration_ms = round((monotonic() - model_started) * 1000)
    answer = _extract_output_text(payload)
    if not answer:
        _raise_model_response_failure(payload, duration_ms)
    print(
        json.dumps(
            _model_success_diagnostics(payload, duration_ms),
            separators=(",", ":"),
            ensure_ascii=False,
        ),
        flush=True,
    )
    return answer, payload.get("id")

def send_json(handler, status, payload):
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if handler.command != "HEAD":
        try:
            handler.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # The browser may navigate away while a model request finishes.
            # The result is already persisted when requestId was supplied.
            return

class Handler(BaseHTTPRequestHandler):
    server_version = "EMSAIAnalysis"
    sys_version = ""

    def do_GET(self):
        path = urlsplit(self.path)
        if path.path == "/agent/health" and not path.query:
            send_json(self, 200, {
                "schema": SCHEMA,
                "status": "READY" if OPENAI_API_KEY else "MODEL_NOT_CONFIGURED",
                "readOnly": True,
                "controlWrites": False,
                "model": MODEL,
            })
            return

        if path.path == "/agent/result":
            query = parse_qs(path.query, keep_blank_values=False)
            values = query.get("requestId") or []
            try:
                request_id = _validate_request_id(values[0] if len(values) == 1 else None)
            except ValueError as exc:
                send_json(self, 400, {
                    "schema": SCHEMA,
                    "status": "ERROR",
                    "reason": str(exc),
                })
                return
            if request_id is None:
                send_json(self, 400, {
                    "schema": SCHEMA,
                    "status": "ERROR",
                    "reason": "REQUEST_ID_REQUIRED",
                })
                return

            try:
                job = _job_get(request_id)
            except sqlite3.Error:
                send_json(self, 500, {
                    "schema": SCHEMA,
                    "status": "UNAVAILABLE",
                    "reason": "ANALYSIS_JOB_STORE_FAILED",
                })
                return

            if job is None:
                send_json(self, 404, {
                    "schema": SCHEMA,
                    "status": "NOT_FOUND",
                    "requestId": request_id,
                })
                return
            if job["status"] == "PENDING":
                send_json(self, 202, {
                    "schema": SCHEMA,
                    "status": "PENDING",
                    "requestId": request_id,
                    "updatedAt": job.get("updatedAt"),
                })
                return
            if job["status"] == "STALE":
                send_json(self, 409, {
                    "schema": SCHEMA,
                    "status": "STALE",
                    "requestId": request_id,
                    "updatedAt": job.get("updatedAt"),
                })
                return
            if job["status"] == "OK" and isinstance(job.get("response"), dict):
                send_json(self, 200, job["response"])
                return

            send_json(self, 200, {
                "schema": SCHEMA,
                "status": "ERROR",
                "requestId": request_id,
                "reason": job.get("reason") or "ANALYSIS_FAILED",
            })
            return

        send_json(self, 404, {
            "schema": SCHEMA,
            "status": "ERROR",
            "reason": "NOT_FOUND",
        })

    def do_POST(self):
        path = urlsplit(self.path)
        if path.path != "/agent/ask" or path.query:
            send_json(self, 404, {
                "schema": SCHEMA,
                "status": "ERROR",
                "reason": "NOT_FOUND",
            })
            return

        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            send_json(self, 413, {
                "schema": SCHEMA,
                "status": "ERROR",
                "reason": "REQUEST_TOO_LARGE",
            })
            return

        request_id = None
        claimed_job = False
        try:
            request_payload = json.loads(self.rfile.read(length).decode("utf-8"))
            question = request_payload.get("question")
            if (
                not isinstance(question, str)
                or not question.strip()
                or len(question) > MAX_QUESTION_CHARS
            ):
                raise ValueError("QUESTION_INVALID")
            question = question.strip()
            request_id = _validate_request_id(request_payload.get("requestId"))
            conversation_context = _validate_conversation_context(
                request_payload.get("conversationContext")
            )
            day, day_selection = _select_day(
                request_payload.get("day"),
                question,
                conversation_context,
                datetime.now(LOCAL_TZ).date(),
            )

            if request_id is not None:
                job = _job_claim(request_id, question, day)
                if not job["claimed"]:
                    if job["status"] == "OK" and isinstance(job.get("response"), dict):
                        send_json(self, 200, job["response"])
                        return
                    if job["status"] == "PENDING":
                        send_json(self, 202, {
                            "schema": SCHEMA,
                            "status": "PENDING",
                            "requestId": request_id,
                        })
                        return
                    send_json(self, 503, {
                        "schema": SCHEMA,
                        "status": "UNAVAILABLE",
                        "requestId": request_id,
                        "reason": job.get("reason") or "ANALYSIS_FAILED",
                    })
                    return
                claimed_job = True

            evidence = build_evidence(
                day, question, conversation_context
            )
            evidence["daySelection"] = day_selection
            answer, response_id = ask_model(
                question, evidence, conversation_context
            )
            result = _analysis_response(
                day, answer, response_id, evidence, request_id=request_id
            )

            # Persist before writing the HTTP response. If the user navigates
            # away, the model result remains retrievable by requestId.
            if request_id is not None:
                _job_complete(request_id, result)

            send_json(self, 200, result)

        except (json.JSONDecodeError, UnicodeDecodeError):
            send_json(self, 400, {
                "schema": SCHEMA,
                "status": "ERROR",
                "reason": "JSON_INVALID",
            })
        except ValueError as exc:
            if request_id is not None and claimed_job:
                try:
                    _job_fail(request_id, str(exc))
                except sqlite3.Error:
                    pass
            send_json(self, 400, {
                "schema": SCHEMA,
                "status": "ERROR",
                "reason": str(exc),
            })
        except (OSError, sqlite3.Error, subprocess.SubprocessError, RuntimeError) as exc:
            reason = str(exc)
            if request_id is not None and claimed_job:
                try:
                    _job_fail(request_id, reason)
                except sqlite3.Error:
                    pass
            status = 503 if reason.startswith("MODEL_") or reason in {
                "TIMELINE_SOURCE_INCOMPLETE",
            } or reason.startswith("EMS_PERFORMANCE_FAILED") else 500
            send_json(self, status, {
                "schema": SCHEMA,
                "status": "UNAVAILABLE",
                "requestId": request_id,
                "reason": reason,
            })
        finally:
            if request_id is not None and claimed_job:
                _job_release(request_id)

    def log_message(self, fmt, *args):
        return

if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
