# EMS AI Analysis Agent V0.4

## Scope

The EMS AI Analysis Agent is a **read-only diagnostic and explanation layer**.
It is not part of the realtime control loop and has no device-write path.

V0.4 keeps the proven V0.3 performance, planner, forecast and EV evidence and
adds the historical context needed to explain flexible-load opportunities
across Quooker, warm water and Heating. It remains a read-only diagnostic layer;
no new planner or physical-write authority is introduced.

Runtime chain:

```text
Homey canonical state
      |
      +--> POST /state/energy
      |       +--> energy-state-v2.json
      |       +--> ems-history.sqlite
      |             +--> P1 / PV / Tesla power
      |             +--> EV connected / charging / requested+offered A
      |             +--> phase currents / deadline context
      |             +--> EMS manager decision / reason
      |
Homey EV observability
      |
      +--> targeted Logic reads only
      +--> POST /state/ev-control
      |       +--> ems-history.sqlite / ev_control_events
      |
Homey Quooker observability
      |
      +--> targeted Logic reads only
      +--> POST /state/quooker
              +--> ems-history.sqlite / quooker_control_events
                    +--> adapter/control target + reason
                    +--> versioned actuator mode + desired/actual state
                    +--> LIVE write proof when physicalWritePerformed=true
                    +--> detector status / measured pulse power

Pi local flex state
      |
      +--> Heating V0.3 eligibility
      +--> Flex Priority V0.1
      +--> Heating V0.4 progression SHADOW
      +--> WW input / seasonal advice / current source
              +--> planner-history.sqlite / flex_context_snapshots

Pi runtime
      |
      +--> /usr/local/bin/ems-performance
      +--> /usr/local/bin/ems-health
      +--> /home/jeroen/ems/data/tesla-deadline-command.json
      |       +--> current accepted EV user-intent command
      +--> planner-history.sqlite (frozen decision snapshots)
      +--> ems-history.sqlite measurements_15m + pv_forecast_v2_archive
      |
      v
ems-ai-analysis.service (127.0.0.1:3210)
      |
      v
configured language model
```

Frontend V2 uses the same private LAN/Tailscale ingress as V0.1. GitHub is not
a runtime evidence transport for the AI agent.

### V2 conversation continuity

Frontend V2 keeps the visible AI conversation in browser `sessionStorage`, so
switching to another V2 page and returning in the same tab does not erase the
question/answer history. For a new analysis request the browser sends at most
the four most recent non-error conversation messages, each bounded to 1200
characters. This recent context is only referential context: it can resolve
follow-ups such as "dit tijdslot", "die deadline" or "waarom dan", but prior
user/assistant text is never promoted to EMS evidence and factual claims must
still be supported by the current evidence package.

Long-running model requests use a browser-generated `requestId`. When present,
the analysis service records only the UI job lifecycle/result in the local
`/home/jeroen/ems/data/ai-analysis-jobs.sqlite` cache. This cache is not EMS
measurement, planner or control state and is never consumed by realtime EMS
logic. Completed entries are retained for at most 24 hours.

`POST /agent/ask` remains compatible with requests that omit `requestId`.
With a request ID it becomes idempotent: a duplicate request cannot start a
second model call while the first is pending, and a completed response is
returned from the local job cache. `GET /agent/result?requestId=...` lets the
browser recover a pending/completed result after page navigation. A pending job
older than the bounded stale interval may be reclaimed with the same ID, which
covers an AI-service/Pi restart without creating an unbounded duplicate path.

The result is persisted before the HTTP response is written. Therefore a
browser disconnect during navigation may discard its socket without discarding
the completed analysis. The AI service remains read-only with respect to EMS
state and physical control; this bounded UI result cache is the only write added
for navigation continuity.

## Safety boundary

- `readOnly=true`
- `controlWrites=false`
- no Homey, Easee, Tesla, boiler, Honeywell or other physical-write client exists
  in the AI service;
- the AI service does not call the Pi control endpoint;
- the dedicated Homey EV and Quooker evidence pushes perform targeted Logic
  reads only and have no device reads, Logic writes, device writes or planning
  decisions;
- `/state/ev-control` and `/state/quooker` only validate and archive
  observability evidence;
- the local flex-context archive reads already-derived Pi artifacts only and
  performs no network/Homey/device call;
- Heating progression remains SHADOW;
- Quooker actuator evidence is versioned. Historical v0.1 evidence may be
  `SHADOW`; v0.2 is `LIVE`. Only explicit LIVE actuator evidence with
  `physicalWritePerformed=true` proves a Homey physical device write;
- `physicalWritePerformed=false` on the LIVE actuator may be an idempotent
  no-op when desired and actual state already matched;
- model output is explanatory text and is never converted into an EMS command.

The model starts with the answer and how certain it is, in plain Dutch without internal
codes or Markdown. Facts, conclusions and advice stay recognisable by wording; the labels
**Feit**, **Afleiding** and **Advies** are used for incident causes. When the exact answer
is missing, the model says so and gives the best supported expectation. It never invents
a value. An observed export window is not by itself proof
of an EMS fault.

## Deterministic constrained-replay evidence

V0.4 now has a candidate bounded evidence bridge to Constrained Replay V0.1.1.
The AI service invokes the read-only `ems-constrained-replay` command and
accepts only schema `EMS_PI_CONSTRAINED_REPLAY_V0.1.1`.

The field is exposed as `constrainedReplay` only for EV/PV-Flex relevant
questions (or generic day-scope analysis). It contains:

- replay scope and read-only/control-write declarations;
- day-level coverage and totals;
- deterministic reason-energy attribution;
- at most 12 bounded replay windows;
- per-window classification, reason, export, bounded additional feasible
  capture, phase/control reason, confidence and nearby semantic events.

For explicit/context clock-time questions the selected replay windows are
limited to the same ±30-minute analysis scope. For day-scope questions the
projection prioritizes `REAL_MISSED_OPPORTUNITY` windows by bounded additional
capture and then the largest remaining export windows.

The model is not allowed to reclassify replay output. In particular:

- `UNAVOIDABLE_EXPORT`, `CONSTRAINT_DRIVEN_EXPORT`,
  `REAL_MISSED_OPPORTUNITY` and `INSUFFICIENT_EVIDENCE` remain replay
  classifications, not LLM judgments;
- the model may explain a replay reason but may not increase
  `additionalFeasibleCaptureKWh`;
- `UNAVOIDABLE_EXPORT` is explicitly scoped to the modeled EV path and must
  never be generalized to WW/Heating/appliance/battery flexibility;
- omitted replay windows are bounded-selection omissions, not proof that no
  other windows occurred.

This keeps the LLM in the explanation layer while counterfactual feasibility
remains deterministic and local.

## Evidence model

### Current EV deadline command authority

For questions about the **latest/current EV deadline command**, the AI evidence
package includes `currentDeadlineCommand`, read directly from the canonical Pi
runtime command file
`/home/jeroen/ems/data/tesla-deadline-command.json`. This is the current
accepted user-intent command and carries
`provenanceClass=USER_INTENT_COMMAND` plus
`authority=CURRENT_USER_INTENT_COMMAND`.

This field is intentionally distinct from `evControlEvents`. EV control events
are executor/realtime outputs such as target power, requested current, phase
mode and physical-write evidence; they must never be described as the user's
deadline command. `semanticEvents` remains the durable historical before/after
record of deadline changes and provenance. The current command is included
directly so questions about the latest command are not delayed by the
once-per-minute semantic-event archive cadence.

`currentDeadlineCommand` is exposed only for the current local day. Historical
questions must use historical semantic/planner/telemetry evidence and must not
project the current command backwards.

### EV charged-energy versus source-attribution semantics

`EMS_PI_DAY_PERFORMANCE_V0.1` now carries explicit `metricSemantics` for
EV-related energy values.

- `metrics.tesla_kwh` is `DERIVED_POWER_INTEGRAL`: a time integral of sampled
  Tesla power from canonical history. It is useful for performance analysis but
  is **not** the authoritative charger energy meter.
- `metrics.flex_pv_capture_kwh` and `metrics.flex_grid_energy_kwh` are
  `DERIVED_ALLOCATION` values for the combined Tesla+boiler flexible load.
  They are not directly measured PV/grid energy delivered to the EV.
- Authoritative actual charged energy is defined as a delta of the Easee
  cumulative `meter_power` energy meter. That cumulative meter is not yet
  durably archived in `EMS_PI_DAY_PERFORMANCE_V0.1`, so
  `metricSemantics.authoritativeEvChargedEnergy.available=false` is explicit
  until that source is added.

AI output must keep this provenance boundary: only an explicit authoritative
Easee cumulative-meter delta may be stated as actual charged kWh. Sampled-power
integration and PV/grid allocation are derivations and belong under
**Afleiding**, not **Feit**.

### EV energy accounting provenance

EV daily-energy semantics are explicit:

- `evEnergyAccounting.authoritativeChargedEnergy` comes from the cumulative
  Easee meter archived as `energy_delivered_kwh`, and is authoritative only
  when day-boundary coverage is bounded.
- `metrics.tesla_kwh` / `powerIntegratedEnergy` is sampled-power integration,
  not authoritative charged energy.
- `derivedSourceAllocation.pvCoveredKWh` and `gridCoveredKWh` are derived
  simultaneous-power allocations, not directly metered source-energy flows.
- If authoritative Easee coverage is unavailable, the AI must say so and must
  not silently substitute the sampled-power integral.
- PV/grid allocation belongs under **Afleiding**, not observed **Feit**.

This is evidence semantics only. EV planning, Gate, actuator and Constrained
Replay V0.1.1 are unchanged.

### Performance and electrical timeline

V0.3 retains `EMS_PI_DAY_PERFORMANCE_V0.1` and expands the bounded 5-minute
electrical timeline to P1, aggregate PV, Tesla, boiler and Quatt power plus
washer/dryer active state when available. A derived residual household value is
included only as a labelled derivation from measured house power minus the
tracked large loads; it is not a new measurement authority.

Directly observed appliance state in `timeline5m` is first-class diagnostic
evidence. When a power event is analysed and a relevant state such as
`washerActive=true` or `dryerActive=true` is present in the corresponding
interval, the model must mention that state as a **Feit**. Relevance is
question-specific: an observed device state must not be surfaced merely because
it exists in the evidence. For a subsystem-specific question such as whether
the Tesla charged, unrelated washer/dryer state is omitted unless it materially
explains or constrains the Tesla event being analysed. Device-active state does
not by itself prove power attribution: without separate measured device-power
evidence the model may describe the active device as a supported possible
explanation, but must not claim that it caused the measured P1 change.

When the user's question contains one or more explicit local clock times, the
large day-wide historical arrays `timeline5m`, `evTelemetry5m`,
`evControlEvents` and `quookerEvents` are scoped to ±30 minutes around
those user-provided times. Multiple explicit times use the union of their local
windows. The evidence includes `evidenceSelection.mode=EXPLICIT_TIME_WINDOW`,
the explicit anchors and the configured window size, so the model can
distinguish deliberate selection from missing history. Absence outside such a
window must never be interpreted as evidence that no activity occurred there.

A contextual follow-up with no clock time in the current question may reuse an
explicit clock time from the bounded recent conversation context. In that case
the mode is `CONTEXT_TIME_WINDOW`; the selected context anchors are recorded
separately from explicit current-question anchors. Conversation text remains
referential only and does not become evidence. Topic routing is applied after
time scoping as an independent second step: the time window decides *when* to
look, while detected topics decide *which subsystem streams* are transported.
Therefore a PV/Flex-only explicit/context window still omits unrelated EV and
Quooker streams.

Questions without an explicit or contextual time anchor use bounded day scope.
All eligible day-reader candidates remain available before relevance selection;
no recent-N truncation is permitted at the reader boundary. Topic routing first omits
unrelated heavy streams: EV questions keep EV evidence, Quooker questions keep
Quooker evidence, and PV/Flex questions do not automatically carry unrelated
EV/Quooker history. Only then are the relevant event streams deterministically
compacted, preserving day spread plus important/state-transition points. The
original counts for the five day-wide streams precede time/topic selection;
compacted fields describe actual sampling reductions, not topic omissions.
Mixed follow-ups inherit relevant topics from the last
question/answer pair. `evidenceSelection` records `TOPIC_DAY_SCOPE` or
`DAY_SCOPE_COMPACT`, detected topics, compacted/omitted fields, and
original/selected counts. Omission or sampling is never evidence that activity
did not occur outside the transported records. Canonical history itself is not
deleted or modified.

As a final defense-in-depth step, V0.4 applies a pre-flight **estimated model
input budget** to instructions + bounded conversation context + current
question + selected evidence. The target is 80,000 estimated input tokens and
the hard ceiling is 100,000 estimated input tokens. Exact model tokenization is
not reproduced on the Pi; to avoid a new tokenizer/runtime dependency the
estimate deliberately uses UTF-8 input bytes divided by 2.5. This conservative
ratio was calibrated against successful 2026-10-04 EMS model calls and is
recorded as an estimate, never as an exact token count.

If the target is exceeded, deterministic budget-compaction steps further bound
the already-selected timeline, EV telemetry/control, Quooker, semantic-event,
flex-context, planner-window and forecast-slot collections while continuing to preserve
state-transition/important-event points where those contracts define them.
`evidenceSelection.inputBudget` records the target, hard limit, estimator,
pre/post estimate, number of compaction steps and `budgetCompactedFields`.
The model is explicitly told that budget-compacted absence is not evidence that
an event did not occur. If the conservative estimate remains above 100,000
after all defined compaction steps, the request fails closed as
`MODEL_INPUT_BUDGET_EXCEEDED` and **no model call is made**. This protects
against single-request input explosions; it does not guarantee that provider
rolling rate limits cannot still be reached by multiple valid requests.

For an in-progress local day, performance quality separates three different
concepts: `dayProgressPct` (how much of the calendar day has elapsed),
`coveragePctFullDay` (integrated evidence as a fraction of the complete day)
and `coveragePctElapsed` / `elapsedCoverageStatus` (how complete the
measurements are for the time that has actually elapsed). `PARTIAL_TODAY`
therefore means the day is still in progress, not that the elapsed evidence is
necessarily incomplete. The legacy `coveragePct` field remains as the
full-calendar-day percentage for compatibility.


### Planner decision window

For question-specific timestamps the agent extracts a bounded historical
`plannerDecisionWindow` from `planner-history.sqlite`. The question may provide
an explicit local clock time (for example `14:00`); otherwise the analysis uses
important export windows and recent control events as anchors.

For each anchor V0.3 selects the latest frozen planner snapshot generated at or
before that timestamp. It never reads the current planner output and pretends it
was historical state. Only a compact projection is sent to the model: relevant
realtime correction context, deadline/guardrail context and the canonical
15-minute planner slot covering the anchor, including EV/WW/Quooker allocation,
phase/current targets and recorded planner reasons. Snapshots older than the bounded historical tolerance remain missing
rather than being fabricated.

### PV forecast versus actual

V0.3 adds `forecastVsActual15m` from canonical local history. Forecast values
come from `pv_forecast_v2_archive` using the same fixed 12-hour no-hindsight
selection rule as PV & Flex: for each target slot use the newest forecast that
already existed no later than slot start minus 12 hours. Actual PV/export and
EV/boiler context come from canonical `measurements_15m`.

The evidence contains a daily comparable-slot summary (forecast energy, actual
energy, bias and mean absolute error) plus a bounded detail set around analysis
anchors and the largest forecast-error/export slots. A later forecast must
never be used to judge an earlier planner decision.

### Historical Heating and warm-water flex context

V0.4 archives a compact semantic snapshot of the already-derived local flex
state in `planner-history.sqlite/flex_context_snapshots`. The source is
`services/pi/history/archive_flex_context_snapshot.py`, run once per minute
after Heating progression.

The snapshot contains bounded projections of:

- Heating Preheat V0.3 eligibility, baseline-demand and CV guards;
- Flex Priority V0.1 owner/grant/reason;
- Heating Preheat V0.4 progression state, measured room temperature,
  hypothetical active step and completion state;
- current WW planner input, current hot-water source and boiler observation;
- WW seasonal-source advice/economic context when available.

Unchanged semantic state is deduplicated, with a bounded heartbeat so the
archive still proves continuing coverage. The archive never reconstructs
earlier state from the current JSON files. Historical coverage therefore starts
only when the V0.4 archive is commissioned.

### Quooker observability history

V0.4 keeps Quooker out of the canonical Core snapshot and adds a separate,
authenticated, control-neutral evidence path. Homey source
`apps/homey/observability/quooker/quooker-pi-push-v0.1.homeyscript.js` reads
only existing Logic contracts for Quooker Control, versioned Actuator Status
and the Quooker detector diagnostic. It posts to `POST /state/quooker`; Pi-side
validation and persistence live in
`services/pi/integrations/homey/ingress/quooker_evidence_ingest.py`.

Accepted snapshots are semantically deduplicated in
`ems-history.sqlite/quooker_control_events`. The archive distinguishes the
planner/adapter mode and target, actuator schema/mode, desired state,
v0.1 SHADOW actual/would-write state, v0.2 LIVE actual-before/actual-after state,
write error and detector-observed switch/heating state. For v0.2 LIVE,
top-level actuator `physicalWritePerformed=true` is preserved as direct
evidence that Homey executed a physical Cooker write. Historical rows retain
their raw JSON, allowing the analysis reader to recover v0.2 LIVE fields from
events captured before the normalized schema was extended. Missing/UNKNOWN
mode remains missing evidence and is never inferred from detector HEATING.

### Canonical EV telemetry history

The existing Homey -> Pi state push already contains EV telemetry. V0.2 archives
the following fields into canonical `ems-history.sqlite`:

- connected / charging;
- requested and offered current;
- L1/L2/L3 measured current;
- charge state;
- deadline active, deadline maximum current and remaining kWh;
- EV need;
- EMS manager decision, reason and priority.

Observed phase mode may be derived from measured phase currents for correlation.
When an explicit actuator/control event exists, its commanded and confirmed
phase fields are the stronger explanation evidence.

### Home battery evidence

The agent reads the archived `battery_alphaess` observations. `batteryTelemetry5m`
contains state of charge, signed AC power (positive when discharging) and a state;
`batterySummary` contains the day range, health, temperatures and
BMS warning and fault codes. Both are included for battery, EV and PV/flex questions
and for questions without a specific subject.

The battery stays `eligibleForHouseBalance=false`. `houseW` and `otherHouseWDerived`
are therefore unchanged, and the model must say that they are distorted while the
battery charges or discharges. No battery control, planner input or accounting is
added.

### Solar power source

From 25 October 2026 the agent takes solar power from `house_energy_intervals`, the
canonical history with SolarEdge counters and complete SEMS+ quarters. The GoodWe
power that Homey reports is frozen and is no longer used. Unknown solar power is
null, and so are the values calculated from it. SEMS+ quarters arrive later, so the
latest minutes are often unknown.

`ems-performance` uses the same source. Its solar, house and flex values are null
when solar power is known for less than 95% of the measured time.

### Day-wide surplus for the EV

`evSurplusDay` summarises the whole selected day for EV and PV/flex questions and for
questions without a specific subject. Surplus is grid export plus the measured Tesla
power, the same formula as the controller, in five-minute averages. It lists the
windows at or above the one-phase start value, the peak, and whether the car was
connected. The start value is a copy of `phasePolicy.start1p_W`; a test compares both.

The controller uses a two-minute average, so shorter peaks can be missing. The model
must explain `REALTIME_P1_HOLD`, `HOLD_MODE` and `MODE_OFF` as results of the
controller, not as causes or user settings.

### Battery own use and mini-cycles

Each period and day in `energyPeriods` contains `batteryOwnUseKWh`: charged minus discharged
minus the change in stored energy, from DC meters and state of charge. It is null
when a reading at the start or end is missing. `batterySummary.lowSocCycling` reports
repeated switching between charging and discharging at 15% or less. On 3 December 2026
the battery did this all day between 9.6% and 11.6%. The settings of the battery are
not in the evidence, so the agent does not name a cause.

### Energy over several days

`energyPeriods` lets the agent answer questions about a week or a month. It contains
battery charge and discharge (DC), Tesla charging, and grid import and export for the
last 31 days, the last 7 and 30 days, and this and the previous calendar week. All
values are differences of cumulative meters; power samples are never integrated.
Missing readings and meter resets give null, and incomplete periods are marked.

### Highest consumers

`consumerOverview` ranks consumers for the selected day and the same periods: Tesla
(charger meter), Quatt and boiler (quarter-hour energy) and battery own use (meters).
Two values are estimates: the always-on load, from unexplained use between 01:00 and
05:00, and the remainder, which is only given when solar power is known for every day.

`teslaDataGaps` lists days on which the charger meter and the recorded Tesla power
differ by more than 1 kWh and 10%. On 22 December 2026 the meter gave 14.6 kWh and the
recorded power 6.6 kWh. Differences that disappear together with an adjacent day are
ignored, because the meter can lag past midnight.

On such a day `probableUnrecordedCharging` lists periods in which EMS asked for at
least 6 A, the recorded Tesla power was zero, and the grid meter showed at least
1000 W on every phase for 15 minutes or more. Recorded charger values in these
periods become unknown. Single-phase charging and charging behind solar power on the
same phase are not detected.

### Quatt performance

`quattPerformance` gives electricity, delivered heat, heat per kWh, outside temperature
and whole-house gas per day and period, for heating questions and questions without a
subject. A day is compared with the same Quatt's other days of the last 90 days in the
same 3 degree band of outside temperature; a difference of 15% or more is reported.

The Quatt calculates its own heat, so it is not a calibrated heat meter. Gas includes hot
water. The gas boiler's flame signal is not available, so boiler support is never proven.

`boiler` gives the approximate hours in which the Quatt asked for the gas boiler (CiC
modes 3 and 4) and a rough estimate of the boiler's share in heating. The estimate uses
gas above the median of days without a request, at 8.8 kWh heat per m3. Gas readings up
to 12 hours old are accepted, because the meter gives no new reading without use.

### Checking the answers

The contract tests check the evidence, not the wording of the model. After a change to
the agent, its instructions or its model, run on the Pi:

`python3 tools/validation/ai_agent_answers.py`

It asks 15 fixed questions and checks the day, known facts, and the absence of internal
codes, Markdown and invented weather. It saves the answers in `~/ai-agent-answers` and
marks changes since the previous run. Each question is one paid model call. A "goed" does
not prove that every sentence is right, so read the answers when the model changes.

### Solar overview and outlook

`consumerOverview.solar` gives solar production and surplus per day, for the last 7 and
30 days and for this month. Surplus is the export meter plus solar power that the Tesla
took. `solarOutlook` is the planner's forecast for the next 24
hours, from its latest plan. There is no forecast for later days.

### Evidence day selection

All other evidence uses one local day. The web page always requests
`today`, so the service first looks for a past date in the question: `20 december`,
`20-12-2026`, `2026-12-20`, `gisteren`, `eergisteren` or `afgelopen zondag`. A
follow-up such as "Waarom dan?" reuses the last date the user named. A question with
its own period, such as "deze week", ends today instead, and a comparison such as
"slechter dan" is not a follow-up. Without a
usable date the answer covers today. An explicit API date other than `today` wins.

`daySelection` records the source and any other dates in the question that are not
covered. Dates without a year mean the latest occurrence. Upcoming and invalid
dates are not guessed. This changes evidence selection only.

### EV deadline relevance semantics

Deadline evidence can legitimately retain fields such as `deadlineAt` and
`remainingKWh` after a command becomes inactive or after its historical
deadline has passed. V0.4.1 therefore annotates EV deadline evidence with
`deadlineSemantics` relative to the timestamp being analysed.

Only `deadlineSemantics.effective=true` means the deadline may be treated as
an active constraint for that historical decision. Inactive, expired/stale,
complete or invalid metadata remains visible for audit but must not be used to
explain urgency or allocation as if it were live. This annotation is applied to
frozen planner deadline context and archived flex priority evidence. It changes
analysis semantics only and does not alter EV deadline control behaviour.

Correction of 23 December 2026: the legacy Homey metric
`ev_deadline_active` was zero in every sample of a 30-day window in which
deadlines were executed. The AI layer therefore no longer reads
`ev_deadline_active`, `ev_deadline_max_a` or `ev_remaining_kwh`, and
`deadlineSemantics` no longer applies to EV telemetry. Two read-only fields
replace it:

- `deadlineExecution` on `evControlEvents` and `evTelemetry5m` follows the
  verified signature in `diagnostic-source-of-truth.md`: `DEADLINE_DRIVEN`,
  `GUARD_NOT_APPLIED`, `MIXED` (telemetry points only) or `UNKNOWN`. A telemetry
  point uses only events inside its own five minutes.
  `GUARD_NOT_APPLIED` does not prove PV-opportunity charging.
- `deadlineOutcomes` summarises recorded `semantic_events` per request:
  `GOAL_REACHED`, `EXPIRED_WITH_SHORTFALL`, `CANCELLED` or `REPLACED`, with the
  remaining kWh at the end. A final telemetry sample within five minutes after
  expiry still counts. Later charging is reported separately and never turns a
  missed deadline into a success. A request without any record on the selected
  day is not listed, because a finished command stays active until it is replaced.
  `release` compares the control events around that end. With
  `deadlineEndStoppedCharging=true` the end of the deadline caused the stop. The
  realtime controller then logs its own reason, such as `REALTIME_P1_HOLD`; that
  only explains why charging did not continue on surplus power.

`timeline5m` holds five-minute averages and `evTelemetry5m` the last sample of the
same five minutes, both labelled with the start time. Exact stop times come from
`evControlEvents`.

Planner snapshots copy the same legacy flag. An inactive flag there now gives
`deadlineSemantics.effective=null` (unknown), not `false`. Archives, planner,
deadline state, Homey executor and physical control are unchanged.

### Durable semantic event history

The Pi now maintains a sparse semantic event archive for high-value state
changes that would otherwise require reconstructing intent from raw snapshots.
Canonical source is
`services/pi/history/archive_semantic_events.py`; the one-minute timer runs at
`:50`, after the local Heating/Flex chain and flex-context archive.

The observer reads existing local artifacts only and writes
`ems-history.sqlite/semantic_events` plus a small
`semantic_event_state` cursor table. The first observation of each state key
establishes a baseline and **does not create a synthetic historical event**.
There is no pre-commissioning backfill. Coverage begins at
`semanticEventCoverage.commissionedAt`.

V0.1 records only state transitions whose provenance can be stated without
guessing:

- Tesla connected/disconnected and charging start/stop from canonical
  `energy-state-v2.json`;
- EV deadline command set/update/cancel from
  `tesla-deadline-command.json`;
- EV deadline status transitions from
  `ev-deadline-shadow-state.json`;
- observed warm-water source-mode changes from canonical energy state;
- Flex Priority owner/grant changes from the READ_ONLY/SHADOW priority
  artifact;
- per-room Heating progression/eligibility/grant changes from the V0.4
  READ_ONLY/SHADOW artifact.

Each event carries an explicit `provenanceClass`:
`USER_INTENT_COMMAND`, `OBSERVED_STATE`, `DERIVED_STATE` or
`SHADOW_DECISION`. These classes are deliberately narrow.
`USER_INTENT_COMMAND` proves that intent was recorded, not that a device
executed it. `OBSERVED_STATE` proves a state transition but does not identify
the actor. `SHADOW_DECISION` never proves a physical write.

The archive is observability-only. It performs no Homey/network calls, no
planner decisions and no control/device writes. It is never consumed by the
realtime planner, Gate or actuator.

### EV control event history

Homey's existing runtime contracts already expose the important reason chain:
Power Intent -> Adapter -> Gate -> Actuator -> Device Health. V0.2 transports
those snapshots over the trusted LAN to `POST /state/ev-control` and stores
them in `ev_control_events`.

The event archive includes Gate PASS/FAIL and errors, actuator status/reason,
requested current and phase, confirmed phase, transition stage/failure,
charge-state/device-health context and whether the actuator reports a physical
write. Device Health v0.4 additionally reads the Easee charger and the paired
Homey Equalizer as **observability only**. The archived downstream snapshot
contains Easee requested current, offered current, target circuit current,
measured charger power/phase currents and Equalizer measured power/phase
currents. The Pi ingest persists a normalized `downstream_json` projection so
changes in those values are not lost to semantic deduplication.

The archive also retains the original normalized evidence payload in
`raw_json`. The AI reader projects a bounded subset of Power Intent realtime
reasoning and downstream execution evidence from that already-stored payload
into each `evControlEvents` item: `intentReason`, `intentSource`,
`realtimeApplied`, `realtimePhaseReason`, `realtimeCurrentReason`,
`realtimeAvailableTotalW`, `realtimeAvailableTotalAvg2mW`,
`realtimeRollingReady`, `realtimeRollingCoverageMs`,
`easeeRequestedA`, `easeeOfferedA`, `easeeTargetCircuitA`,
`easeeMeasureW`, `easeePhaseCurrentsA`, `equalizerAvailable`,
`equalizerMeasureW`, `equalizerPhaseCurrentsA`,
`equalizerTelemetryAgeSec`, `p1PhaseCurrentsA` and the derived
`offeredBelowRequestedA` comparison. These fields are historical recorded
Homey control/observability evidence, not reconstructed model reasoning.

For a deadline/current question the AI must distinguish the layers:
EMS/Homey requested target → Easee requested target → Easee offered current →
measured charger phase currents. If Easee requested current matches the EMS
request while offered current is lower, the reduction is downstream of the EMS
target. Fresh Equalizer phase-current evidence may make that pattern consistent
with Equalizer/load-balancing constraint, but the AI must not claim the
Equalizer is the unique cause unless explicit evidence proves that attribution.
If a zero-target/IDLE event contains a phase/current reason such as
`1P_TO_OFF_ROLLING_LOW`, the model must use that reason before declaring the
underlying control cause unknown.

Identical runtime evidence triggered repeatedly is deduplicated semantically.
The event hash is derived from the normalized persisted evidence fields rather
than the raw transport payload, so top-level and nested volatile timestamps do
not create history noise. A real Gate, actuator, transition, charge-state or
health change still produces a distinct event.
The ingest additionally compares incoming normalized evidence with the latest
persisted normalized event before hash-based insertion. This preserves semantic
dedupe across hash-algorithm upgrades without rewriting existing history.

This event history is **observability only**. It is never consumed by the
planner, Gate or actuator.

### Pi / EMS health evidence

`/usr/local/bin/ems-health` produces `EMS_PI_HEALTH_V0.1` and follows the
operator-health structure:

- **SYSTEM** — uptime, load, memory, disk, Pi temperature and throttling flag;
- **EMS DATA** — freshness/existence of canonical runtime data and history;
- **EMS FUNCTIONS** — expected active long-running services, plus for timer-driven
  functions both the active timer schedule and the last triggered `.service`
  execution/result; an active timer alone is not proof that the function works;
- **RECENT INCIDENT SIGNALS** — best-effort warning/error journal evidence for
  EMS systemd units over the previous 24 hours.

The overall health state is `HEALTHY`, `HEALTHY_WITH_RECENT_INCIDENTS` or
`DEGRADED`.

Current health is context, not historical proof. A healthy Pi now does not prove
that every component was healthy at an earlier EV decision timestamp.

## Historical boundary

The richer EV telemetry and EV control-event history starts when V0.2 is
commissioned. Heating/WW flex-context history and Quooker control/detector
history start when their V0.4 paths are commissioned. Earlier gaps in any of
these evidence families remain missing and must not be backfilled by inference
from current state.

Recent incident signals are a bounded best-effort journal view, not yet a
durable incident ledger. A later version may persist incident transitions if
that proves useful.

## SQLite read boundary

AI/performance readers open live history with SQLite `mode=ro` and
`PRAGMA query_only=ON`. The AI systemd sandbox grants the bounded
`ReadWritePaths=/home/jeroen/ems/data` filesystem carve-out required for live
WAL/SHM coordination. The SQL connections remain read-only.

`immutable=1` must not be used by AI readers against the live operational
history.

## Model configuration

Host-local credentials remain in:

`/etc/ems/ai-agent.env`

Expected secret:

```text
OPENAI_API_KEY=...
```

Optional model override:

```text
EMS_AI_MODEL=gpt-6-luna
```

Secrets must never be committed.

## API

`GET /agent/health` reports readiness and the configured model without
exposing credentials.

`POST /agent/ask` accepts a question and day. The question is used only to
select bounded historical analysis anchors and, when it contains explicit
clock times, to scope the large historical evidence arrays around those times;
it never changes EMS state. The response contains the answer plus bounded
evidence counts/status. Raw model responses and credentials are not persisted.

## Runtime model tuning

The analysis model is configured through the systemd service environment.

- `EMS_AI_MODEL` selects the OpenAI model.
- `EMS_AI_REASONING_EFFORT` selects reasoning effort; the application default is `medium`.
- `EMS_AI_MAX_OUTPUT_TOKENS` limits the combined reasoning and answer output budget; the application default is `1200`.

The deployed analysis service currently uses `medium` reasoning effort with a
4096-token output ceiling. A measured successful request on 2026-10-04 spent
about 198 seconds end-to-end while local evidence construction took about
0.68 seconds, so `high` reasoning was retired as the production default while
latency is observed. These settings affect analysis only and do not grant
control-write authority.

Model-response failures are classified before an empty answer is reported. A
Responses API result with `status=incomplete` and
`incomplete_details.reason=max_output_tokens` is exposed as
`MODEL_INCOMPLETE_MAX_OUTPUT_TOKENS`; content-filter incompleteness,
refusals, explicit response errors and genuinely empty completed responses keep
separate diagnostic codes. On such failures the service writes one bounded JSON
diagnostic event to the systemd journal containing only response ID, response
status/reason and token-count metadata. The user's question, EMS evidence,
model text/refusal text and credentials are never written to that diagnostic
event. Successful model calls also emit one bounded
`EMS_AI_MODEL_RESPONSE_SUCCESS` journal event with response ID, model-call
duration and aggregate token counts. The same privacy boundary applies: no
question, EMS evidence or model answer text is logged.

A PENDING UI job is considered stale only when its age exceeds the stale
threshold **and** no active request in the current analysis-service process owns
that request ID. This prevents a valid long-running model call from being
reclaimed and duplicated after 180 seconds, while still allowing an orphaned
PENDING row left by a process restart or crash to be reclaimed later.

This observability/lifecycle path does not retry the model request and does not
change the output-token limit.
