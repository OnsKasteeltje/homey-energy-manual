# CURRENT EMS STATE

> **Canonical current-state document** for the Raspberry Pi / Homey EMS.
>
> This file describes the intended current operational architecture and logic. Architecture-sensitive runtime, planner, systemd, contract-policy and Homey/Pi responsibility changes must update this document in the same release range.

**Status date:** 2026-10-18
**Verified against:** GitHub `main`, current Pi control architecture, 2026-09-13 Homey/Pi production validation, 2026-09-14 history-chain incident analysis, 2026-09-15 Honeywell read-only recovery/validation and Heating Preheat V0.2 shadow consolidation, 2026-09-17 energy-state website publication recovery, and 2026-09-18 WW BOILER→CV manual-source validation / seasonal-advisor cadence alignment, and 2026-09-19 Homey Core v0.11p schema 2.13 state-contract cutover, plus 2026-10-02 EV Bridge v1.5.4 phase/current cutover, 2026-10-03 v1.5.7 predictive-current promotion, 2026-10-04 historical EV-control reason validation, and 2026-10-04 v1.5.8 production PV-capture tuning, plus 2026-10-06 forecast transport/cadence hardening, and 2026-10-13 private iPhone web-app cutover  
**Repository:** `OnsKasteeltje/homey-energy-manual`  

### SolarEdge Homey source recovery — staged migration (21 December 2026)

The legacy Homey SolarEdge integration stopped updating on 3 November 2026
(HTTP 410; final counter change archived at 10:18:00.052 UTC, 17812.324 kWh).
The replacement official Homey SolarEdge inverter was observed available with
live power and a lifetime `meter_power` counter (18017.346 kWh at inspection).
The 205.022 kWh difference is not a measured interval or a daily backfill.

Source change: retain the existing Core flow/card and state schema 2.13;
use the official inverter ID and lifetime capability and publish the additive
`pv.solaredge_source_epoch=2` alongside the raw counter. No new device writer,
control authority, polling service or Modbus connection is introduced.
The Pi archive persists the epoch alongside newly archived SolarEdge counters.
The derived history retains pre-incident data, treats unmarked SolarEdge
samples after the last known legacy change as missing (not zero), and never
takes an energy difference or redistributes a plateau across source epochs.
The first official-source sample is only a baseline, including after rollback.
P1 and complete GoodWe SEMS quarters remain independently available; total PV
and house energy are unknown where required SolarEdge evidence is missing.
Raw measurements remain unchanged. No historical daily SolarEdge data is invented.

Deployment order: deploy and verify the Pi history builder and restart the
status API so it archives the marker; rebuild the derived history and check
the incident window; only then dry-run and explicitly apply the targeted
Core deployment with backup and exact readback. Verify current source
timestamps and two consecutive archived official-source counter samples.
Until that proof, this is a staged correction, not a live recovery.
Follow the existing Pi-to-Homey flow deployment contract. Do not remove the
legacy device or rollback flow during this cutover.

### Uptime Kuma observability — opt-in source proposal (21 November 2026)

The existing local Docker Uptime Kuma deployment was upgraded to 2.5.12 and
verified healthy on 21 November 2026. The five existing monitors remain the
baseline; their individual post-upgrade readback is still pending. Notification
destinations are deliberately not configured. The old 2.5.3 container and
pre-upgrade volume backup remain for rollback.

A **source-only, disabled-by-default** read-only forecast push adapter is
introduced in `services/pi/health/push_kuma_forecast.py`, with opt-in
systemd service/timer definitions under `deploy/systemd/`. Its only source
is the already existing Pi `/usr/local/bin/ems-health` JSON; it evaluates
`emsFunctions.forecastChain`, `emsData.dynamicPlan`, and `emsData.wwPlan`.
All three must report OK for a five-minute local Kuma UP push. Missing,
failed, or stale evidence yields an explicit DOWN code; a stopped sender is
distinguishable by Kuma's missing heartbeat. It does not call Homey, poll
devices, change physical control, publish planning data, add a public API,
or alter the sole existing forecast generator. The secret push token stays
host-local under `/etc/ems/kuma-forecast.env` (0600), never in GitHub.

No source commit or standard Pi deployment automatically enables this
monitor. Require an independently created Kuma Push monitor, a controlled
Pi opt-in installation, and runtime verification before claiming it live.
See `docs/architecture/uptime-kuma-monitoring.md` and
`docs/operations/uptime-kuma.md` for contracts, guardrails, tests and
rollback. The 20:18 Homey WW-fetch timeout and successful 20:33 recovery
are operational motivation only; they require no forecast/actuator changes.


### WW low-power completion confirmation correction (25 oktober 2026, issue #38)

The active Homey Core v0.11p originally credited the entire last Core tick
interval toward `lowAfterHeatingMin` as soon as the current boiler reading
was below 100 W. This could latch `goalReachedToday` too early.

The corrected Core stores `lowAfterHeatingStartedAt` at the **first observed**
low-power reading after confirmed heating while the managed boiler switch
is ON, and calculates elapsed minutes from that timestamp. Only after
ten minutes of **continuous observed** low-power evidence can the day's
`goalReached` latch be set. `>=100 W`, switch OFF, unconfirmed heating,
invalid sample time or an observation gap over five minutes resets the
low-power evidence window. Old `lowAfterHeatingMin` values without a
valid start timestamp do not carry forward. The Core maintains the same
CV/BOILER source selection, 19:00 hard stop, planner, WW single-writer
boundary and thermostat-verification behavior. No physical device write
was added.

The same narrow Core update repairs a missing comma in the preceding
post-goal retirement's `safety` object. That syntax issue was detected by
offline whole-HomeyScript compilation and repaired immediately in active
Homey before the full issue #38 cutover. The final GitHub/production Core
must be byte-for-byte identical and pass the targeted offline regression.

### WW post-goal SHADOW retirement (25 oktober 2026)

After reassessment of issue #4, the optional Homey flow
`EM v2 | 50 Decision | WW Post-Goal Opportunity v0.4 SHADOW`
(stable flow ID `5538f1c9-9a21-4328-9896-942952f5c55f`) was
**disabled in place**, with all four cards unchanged and retained for
rollback/traceability. The flow no longer publishes new advisory states;
previous Homey Logic variables are historical inert values, not control authority.

Homey Core v0.11p retains its existing sole Core flow ID, source mode
(CV/BOILER) stop, 19:00 hard stop, normal pre-goal planner/catch-up,
thermostat-verification checks and WW writer separation. Its obsolete
`EM2_WW_PostGoal_Opportunity` read and after-goal `BOILER_ON/SHOULD`
branch are removed. Once the new byte-exact Core script has been accepted
on the existing Homey flow, `goalReachedToday=true` always stops an
already-running boiler or holds it off, never initiates a new discretionary
post-goal run. `postGoalPolicy=DISABLED`, `sameDayReheat=false`. No
Pi planner, systemd, API, P1, EV or actuator change. Historical source
and documentation remain for provenance, not as an active alternative policy.

**Deployment boundary:** a GitHub commit or PR alone does not change the
existing Homey Core HomeyScript. Confirm the active flow's script is
byte-for-byte aligned with the merged source before claiming this final
retirement in Homey production. The unrelated WW low-power timer issue #38
remains open.

### Evaluatie — gemeten Quatt-elektriciteit (5 november 2026; GitHub voorbereid)

The existing read-only `GET /web/analysis/pv-flex/day/YYYY-MM-DD` adds
`measurements_15m:quatt_cic/electrical_power_w` as an independent observed
Quatt power line. Only `quality=complete` quarters contribute to the line
and to the sum of `energy_wh` (converted to kWh). The response includes
`devices.quattPowerW`, `devices.quattEnergyKWh` and summary `quattElectricKWh`,
`quattCompleteSlots`, `quattExpectedSlots`. The Evaluatie frontend displays
the electrical line and measured subtotal plus count of covered quarters,
without requiring PV/P1 coverage and without inferring PV attribution.
Missing or partial Quatt evidence is not presented as measured zero.
The feature is additive to existing API schema `EMS_WEB_PV_FLEX_ANALYSIS_V1`.
No collector, historian, planner, controller, Homey flow, actuator or new
runtime service is introduced. GitHub source alone does not certify a Pi
runtime/frontend deployment; validate the separate existing deploy boundary.

### Evaluatie dagrapport — bronafhankelijke dekking (25 oktober 2026)

After production acceptance of GoodWe SEMS+ canonical history and quarter
splitting, Evaluatie day-to-date KPIs previously remained all NULL because a
single 95% *paired* P1/PV coverage threshold included unattended overnight
PV evidence as unknown. The unchanged strict status
`INSUFFICIENT_EVIDENCE` must never imply a whole-day total, but should not
discard independently reliable data.

The existing read-only provisional daily resource now gates closed P1
import/export slots **independently** of PV coverage; P1 day-to-date values
require >=95% of elapsed evidence and >=2 observed quarters. It exposes a
clearly scoped partial PV-production sum from >=2 valid PV quarters even
when overall coverage is below 95%. PV self-use and its percentage derive
only from the same >=2 paired high-quality P1/PV quarters; they are
explicitly labelled measured-subset figures, never whole-day values when
paired coverage is incomplete. Unmeasured night PV remains UNKNOWN, not
inferred 0. Separate P1, PV and paired coverage are reported, and
`INSUFFICIENT_EVIDENCE` remains the response status when paired day-to-date
coverage is under 95%. A one-quarter-only source cannot claim a subtotal.
Archived completed-day evaluation remains unchanged.

The GoodWe raw cloud endpoint remains independent SHADOW observation,
`eligibleForHouseBalance=false`; only the separately validated and
stored 900-second SEMS+ curve is canonical for historical P1/PV accounting
from 25 Oct cutover. The old frontend texts claiming SEMS+ is not yet in
house balance were stale and have been corrected. No impact on P1 control,
the history source builder, EMS actions or planner.

### SEMS+ canonical history — UTC quarter boundary alignment (25 October 2026)

The Pi production acceptance of the combined GoodWe SEMS+ source confirmed
complete 12:30–12:45 local GoodWe evidence (900/900 seconds) but the existing
P1 interval 12:44:00.068–12:46:00.072 crossed the 12:45 boundary into a
cloud quarter not yet complete. Previously the entire interval was marked
PV-unknown, causing only 93.34% PV coverage for 12:30–12:45 despite
fully covered SEMS+ energy.

The existing `build_house_energy_history.py` now splits **only** valid
post-cutover cumulative-counter intervals crossing a UTC 15-minute
boundary. It preserves the original raw endpoints; inserts a synthetic,
millisecond-Z boundary into the same `house_energy_intervals` table;
divides the existing P1 import/export and SolarEdge counter deltas by
actual elapsed seconds (including subsecond fractions), preserving the
total without duplication; and obtains each slice's GoodWe kWh from
**its own** 900-second-complete SEMS+ quarter. A slice with no eligible
GoodWe quarter has NULL PV/house but retains independently valid P1
import/export. Once the missing subsequent quarter becomes complete,
the next transactional rebuild fills only its own slice. Earlier Homey
history, discontinuities, held/estimated and non-normal-gap handling
remain unchanged. No backfill, second service, cloud requests,
database or changes to real-time P1 control, Homey or actuators.

Placement/validation: existing Pi history builder and its integration
tests remain in their established architecture-owned paths.
Relocating the active `ems-history-15m.service` entry point during
this low-risk boundary bugfix would create unrelated deployment risk.
One targeted regression exercises the actual boundary, conservation
of P1/SolarEdge energy, the missing-next-quarter NULL invariant and
the later idempotent rebuild.

### GoodWe historical source cutover — canonical accounting (25 October 2026)

Following verified 2026-10-24 full-day (SEMS+ minute-curve 9.76 kWh vs
paired inverter day counters 9.8 kWh) and 2026-10-25 partial-day Pi
validation (18 quality-gated quarters and 1.466 kWh as at 12:01 CET),
`services/pi/history/build_house_energy_history.py` now selects
`goodwe_sems_curve_15m` for combined GoodWe station production **from
2026-10-25 00:00 Europe/Amsterdam (2026-10-24T22:00Z)**. Earlier
Homey-derived entries remain legacy (not retroactively verified). Only
**900-second** fully measured UTC quarters are eligible for canonical
accounting, stricter than the 720-second SHADOW archive criterion.

The builder keeps its existing P1 and SolarEdge cumulative-counter
pipeline; SEMS+ 15m kWh is apportioned to shorter P1 intervals only
for complete covered quarters, explicitly marked `estimated` because
there is no archived within-quarter minute shape. The combined result
is `pv_total_kwh = pv_solaredge_kwh + pv_goodwe_sems_kwh`;
`house_kwh = import_kwh + pv_total_kwh - export_kwh`.
The two legacy per-inverter GoodWe columns are NULL, not zero or
fictitiously apportioned, from cutover onward. No Homey fallback exists
after cutover, including for missing Homey counters, counter resets
or stale `held` quality.

On absent/incomplete SEMS+ quarters or invalid P1/SolarEdge,
the affected interval has NULL PV total and household energy,
while independently valid P1 import/export remain available.
Any period crossing the cutover boundary is a discontinuity.
The existing historical Web API exposes optional
`pvGoodWeSemsKWh` in its totals/series and keeps
unknown PV/house values null where source evidence is missing;
the existing PV/Flex quarter API also suppresses uncovered PV/house
values. Older database layouts remain readable until the builder
migrates the derived table in place. No extra database, service,
collector, HTTP route, device operation or changes to P1 control,
planner, Tesla/Easee, WW, heating or Quooker.

The **PV cloud raw observation endpoint** still labels its evidence
`eligibleForHouseBalance=false`, because the UI payload itself is not
a source of authority. The **canonical history builder** independently
selects the *persisted* fully covered historical curve table. The
720–899-second SHADOW quarters are never promoted to canonical energy.
The independent Pi runtime and frontend need a guarded deployment and
post-run cross-check; GitHub green alone is not proof of physical Pi
cutover.

Placement (touch it/place it): implementation stays in its existing
`services/pi/history` and read-only `services/pi/api/web-data`
component directories; existing risk regression tests remain in
`tests/integrations`. Moving the historic builder path would risk
breaking the running history unit, so no unrelated relocation is made.
The old GoodWe Homey counters remain readable only for explicitly
historical/rollback periods, not as a runtime source after cutover.

### GoodWe SEMS+ historical 15-minute curve — SHADOW evidence (25 October 2026)

The existing 15-minute `services/pi/integrations/pv_cloud/collect_shadow.py`
collector also makes one read-only SEMS+ historical `pSystem` request per
run. This is combined *station PV* in kW, not per-inverter production.
Historical minute-local `tp` timestamps are integrated across UTC quarter
boundaries using trapezoids (segments no longer than three minutes).
Completed quarters need >=720 seconds of actual measured-segment coverage.
Missing values, API errors and DST-ambiguous local timestamps contribute
nothing; missing quarters stay UNKNOWN rather than zero. The collector stores
only completed, quality-gated quarters (not redundant per-minute raw history)
in `ems-history.sqlite.goodwe_sems_curve_15m`. Re-fetching is idempotent
and later equal/better-coverage evidence can refine a quarter. Optional
`--curve-day YYYY-MM-DD` allows deliberate one-off backfill with the same
script, not a new timer. Historic PV curve fetch failures do not block the
pre-existing live counter archival path.

The **existing** GET `/web/analysis/pv-cloud/day/YYYY-MM-DD` response now
includes `historicalQuarterEvidence` and the existing Evaluatie GoodWe panel
shows the count of covered quarters and their summed, **partial** energy.
This is SHADOW, **eligibleForControl=false**,
**eligibleForHouseBalance=false**. The raw SHADOW payload is NOT itself used by
`house_energy_intervals`; the separate, fully covered persisted minute-curve
projection is the canonical combined GoodWe source from the explicit
cutover above. P1/SolarEdge control and EV/heating/WW/Quooker actuation
are unchanged. The time-stamped station curve matched the two
SEMS+ day counters on 2026-10-24 (9.76 vs 9.8 kWh) and the 2026-10-25
morning partial run (1.08 vs 1.0 kWh at different acquisition times);
physical station membership, minute-data completeness and safe canonical
source cutover still require Pi acceptance before promotion.

Placement decision (touch-it-place-it): Pi cloud integration, API and tests
remain in their matching `services/pi/integrations`, `services/pi/api` and
`tests` component directories. The existing `frontend/pv-flex` panel
remains in its current legacy frontend path to avoid unrelated web import/
deployment relocation in a SHADOW evidence change. No new service, route,
database, CI workflow, control path, or permanent temporary file is added.

### GoodWe SEMS+ in V2 Evaluatie — separate read-only evidence

GoodWe cloud observations from the existing 192-sample bounded private
PV Cloud SHADOW history are exposed on the presentation-only Web Data API route
GET /web/analysis/pv-cloud/day/YYYY-MM-DD. The Evaluatie page presents Pi
fetch timestamps, latest received inverter power, and monotonic lifetime-counter
deltas across the available same-day observation window per hashed inverter
identity and serial suffix. This is a bounded rolling history: older missing
samples are UNKNOWN, not zero PV. A fetch timestamp is not a verified source
measurement timestamp; SEMS+ counters have 0.1 kWh resolution. Do not
interpolate cloud counter growth onto canonical quarter-hour bars or splice
SEMS+ absolute counters into Homey baselines.

The API result is permanently labelled READ_ONLY_SHADOW, with
eligibleForControl=false and eligibleForHouseBalance=false. No change to
house_energy_intervals, Homey ingestion, P1 realtime control, EV, heating,
WW, Quooker, SolarEdge, PV planner, or canonical self-consumption accounting.
Before any future accounting promotion, confirm the physical inverter mapping
for serial tails 0071/0285 and bound the clock/source-freshness uncertainty.
The existing original Homey GoodWe inputs remain stale until a separate
source-selection and accounting change is accepted.

### SEMS+ duurzame GoodWe-dagproductie — observatiebron V0.1

GoodWe SEMS+ is the selected independent historical source for *reported*
GoodWe daily energy counters, separate from the stuck Homey GoodWe counters.
The existing Pi-owned 15-minute cloud collector archives valid paired
todayKWh/lifetimeKWh inverter observations in the existing EMS SQLite history
/home/jeroen/ems/data/ems-history.sqlite (existing EMS history DB, dedicated goodwe_counter_observations table), with idempotent
(fetchedAt, deviceKey) keys. On first run the 192-sample SHADOW ring is seeded;
subsequent valid paired observations persist beyond ring rollover. No older
history is fabricated. Counter-only nighttime samples may be archived, while
missing inverter AC power remains NULL and never turns into 0 W.

The existing read-only /web/analysis/pv-cloud/day/YYYY-MM-DD API now also returns the two
anonymous inverter day counters and their aggregate (mapping serial tails
0071/0285 to physical models is not yet established). It separately reports
within-observation-window lifetime counter growth. Missing data or a
counter reset/identity change suppresses the numerical daily total.
Late-day counter evidence is not proof of physical sample timing or
complete 24-hour generation. The Evaluatie page shows the GoodWe SEMS+
daily source independently of the Homey-derived quarter-hour bars. No second
GoodWe database or second frontend web request is required.

IMPORTANT: quantized day/lifetime SEMS+ *counters* are never interpolated
into house_energy_intervals. Only the separate, time-stamped historical
`pSystem` curve with full-quarter coverage is used from the declared
source cutover; earlier Homey GoodWe history remains legacy. No change
to P1 authority, SolarEdge, planner, EV, heating, WW, Quooker, battery,
or Homey ingest.
### SEMS+ avondmeetkwaliteit — counter-only in SHADOW (24 October 2026)

Live diagnostic samples at 19:45–20:45 CEST reported both GoodWe lifetime/day
counters unchanged and valid while inverter PAC was absent (`null`), after
earlier valid 0 W readings. Neither P1 nor control failed; the Pi collector
completed its timer executions. To avoid misleading DEGRADED/stale UI status,
the collector now distinguishes `COUNTER_ONLY_SOURCE_TIME_UNKNOWN` from
complete observed power and from genuinely INCOMPLETE payloads. Overall state
`OBSERVED_COUNTER_ONLY_UNVERIFIED_FRESHNESS` is explicitly limited evidence,
not full power-source health. No missing PAC is converted to a 0 W sample.
The separate Evaluatie API may advance its last Pi fetch timestamp on these
counter-only observations but cannot assign them to canonical 15-minute PV
energy or actuator/control decisions. Insufficient inverter identity/counters
continue to yield INCOMPLETE/DEGRADED. Physical source timestamps remain unknown.
Collector and website changes are kept within existing SHADOW and read-only
presentation boundaries.

### PV Cloud SHADOW — Pi running, GoodWe-only (24 October 2026)

The Pi-owned read-only collector under `services/pi/integrations/pv_cloud/` is running on an explicitly enabled 15-minute timer. It reads both GoodWe SEMS+ inverters. SolarEdge V1 was deliberately disabled in the local config due to confirmed API deprecation HTTP 503; SolarEdge does not count toward the aggregate health status or receive API requests. Only configured sources participate: healthy GoodWe-only yields `OBSERVED_UNVERIFIED_FRESHNESS`, failed configured sources yield `DEGRADED`, and an empty active configuration yields `NO_ACTIVE_SOURCES`. The central Pi deploy script does not automatically enable this optional timer. Private bounded SHADOW history distinguishes Pi fetch time from the unknown inverter sample time; `eligibleForControl=false` and `eligibleForHouseBalance=false`. No changes to Homey devices, control owners, P1-led EV budget, heating, WW, planner or canonical historical energy accounting. See `docs/architecture/pv-cloud-shadow.md`.



### Host-owned integration state — deployment safety (13 December 2026 incident)

The optional ConnectLife oven and PV Cloud collectors both require
`/home/jeroen/ems/runtime/state/` for their local observation artifacts. This is
host-managed state, never repository-managed source. The 13 December deployment
removed that directory: the pre-deployment backup contained it, but the
generic `rsync --delete` did not protect it and five unmanaged-file guards used
an incorrectly escaped plus-sign pattern. Both integrations consequently failed
with systemd `226/NAMESPACE`, interrupting oven telemetry and GoodWe SEMS+
historical coverage. The corrected deploy excludes this top-level directory from
the source mirror and its unmanaged-file inventory; all unmanaged-file guards
must reject actual unexpected additions before destructive synchronization.
When either optional local unit is installed, deploy preflight and drift
validation must fail if its state directory is missing. Restore the host-owned
directory with its existing ownership and mode before deployment; stale backup
observations are not fresh evidence. No automatic service activation, cloud
backfill, or controller change is part of this deployment correction.

### ConnectLife oven read-only service — operational recovery (24 October 2026)

The ConnectLife oven integration remains a separate, read-only Pi adapter with no planner or actuator authority. On 24 October, `ems-connectlife-oven.service` recovered from a missing `/home/jeroen/ems/runtime/state` directory (`226/NAMESPACE`) and from an incomplete ConnectLife account registration (`206001`), resolved in the official app by completing the user's address. Successful subsequent oven reads produced fresh `EMS_OVEN_STATE_V0.1` output in `oven-state.json`. No Pi runtime logic or systemd code changed. See `docs/architecture/connectlife-integration.md` and `services/pi/integrations/connectlife/README.md` for recovery details.


### Historical room-temperature analysis — 15m evidence (18 October 2026)

`/heating-analysis/` now presents a room-selectable archived
15-minute temperature-versus-recorded-setpoint history with a whole-Quatt
heating_on background and outdoor-temperature right axis. A separate
allowlisted, read-only `GET /web/analysis/heating/temperature/day/YYYY-MM-DD`
projection reads at most one **archived and completed** Amsterdam day from
canonical `ems-history.sqlite.measurements_15m`, without changing the
daily archive, planner or control model. It handles missing quarters and
23h/25h DST dates explicitly.

Registered `room_setpoint_c` is historical Honeywell **observed target**;
it can include overrides and is not a replay of the original versioned
weekly schedule. Step-response intervals require recognizable, stable
recorded target-UP edges and complete subsequent observations; after an
unknown/missing/changed-target segment no duration is invented. The
evening/night cooling observation requires stable targets, a falling
room temperature, >=1h complete data and Quatt heating_on<=0.1;
otherwise it is unassessed. These are indicators, **not** proof of
per-room actuator action, source attribution, solar heat buffering or a
building heat-loss coefficient. Eight rooms remain observational while
Heating Flex retains its six-room control scope.

### Separate Heating Analysis website — historical view (18 October 2026)

The private EMS Frontend V2 gains an independently navigable
`/heating-analysis/` page (**Analyse verwarming**), separate from the
`/heating/` six-zone rolling Heating Flex shadow/planner page. It reads
only **completed local days** from the Pi-private V0.1 daily heating
archive via `GET /web/analysis/heating/day/YYYY-MM-DD` on the existing
Pi Web Data API (port 3200), proxied by the existing Tailscale-only Caddy
`/web/*` route. No new collector, service, public web route, control
command or Homey write is added. Eight historical Honeywell zones are
displayed without modifying the six controllable heating zones.

The API returns an allowlisted, schema-checked projection and never
forwards the private raw archive. Invalid/open dates fail closed, a
missing archived day returns 404, malformed archive/records return 503.
Missing or low-quality paired P1/PV intervals are **not** shown as exact
house/import/export totals. `held` and `estimated` PV evidence retains
quality metadata. HP1 sensor heat and CiC mode/gas are evidence, not
proof of individual room heat demand, burner firing, PV capture or
savings. Frontend does not calculate preheat plans or fabricate COP.
See `docs/components/automated-heating-evaluation.md`.

### Daily Heating Evaluation V0.1 — production acceptance (18 October 2026)

A separate, read-only daily heating evaluation is added as the **third,
best-effort** `ExecStart=-` step of existing `ems-history-daily.service` at
00:20 Europe/Amsterdam. It reads existing `ems-history.sqlite` and derives
private Pi-local latest/archive JSON; no extra Homey polling, timer, physical
control, public publication or second planner. The first two canonical daily
history/performance steps are unchanged. A heating evaluation failure is
logged but does not block the existing daily history service; its success is
not inferred from the systemd unit result alone. All eight historical
Honeywell zones are read for observational evidence; the six active Heating
planner/control rooms remain unchanged. `held` PV accounting is retained with
explicit provenance; paired P1+PV coverage and energy-balance gates prohibit
false precision. Quatt sensor heat, thermostat heating_on, CiC mode and gas
observations do not prove per-room heat demand, burner firing or savings.
Pi installation, nightly 2026-10-18 run and report/archive creation verified;
see `docs/components/automated-heating-evaluation.md`.

### Heating Thermal Learning: CiC modes at scheduled step-ups (16 October 2026)

The on-demand Thermal Learning builder retains its executable bit (100755)
for compatibility with direct CLI invocation; analysis and control semantics
remain unchanged.


The on-demand, read-only `build_thermal_learning_episodes.py` now correlates
Honeywell planned target-UP events in the six heating dashboard rooms with
raw observed `quatt_cic/supervisory_control_mode` (one-minute CiC evidence)
and `grid_p1/gas_meter_m3` (independent P1-gas counter observations)
inside the existing +/-3-hour evidence window. Each episode can report the
first observed CiC mode 3/4 after the planned step-up, but never infers a
physical flame, a room-specific gas amount, or that the room caused boiler
selection. Missing intervals remain unknown, and the episode stays
`UNASSESSED`/SHADOW. Manual Honeywell override changes remain distinct from
weekly schedule step-ups. No new timer, controller, Homey flow, heating
actuator, or telemetry publisher is created. Refer to
`docs/components/space-heating-thermal-learning.md` for detailed semantics.

### Quatt CiC supervisory-mode logging — candidate (16 October 2026)

The new **read-only** `ems-quatt-cic-mode.service/.timer` can sample the local
CiC `qc.supervisoryControlMode` once per minute (HTTPS is not used; only
the private-LAN HTTP GET feed on port 8080). It records the observed integer
at `quatt_cic/supervisory_control_mode` in canonical `ems-history.sqlite`
without adding a second planner, changing the existing five-minute Homey
Quatt reader, or modifying any heat actuator. Local URL configuration is
private to the Pi in `/etc/default/ems-quatt-cic-mode`. Mode `3`/`4`
indicates CiC-selected boiler operation, **not confirmed burner ignition**;
combine with independently timestamped P1 gas observations and hot-water
context for later analysis. Missing/malformed observations never become 0.
The new timer is **not enabled automatically** by adding or merging source:
Pi commissioning and readback are explicit and separate. Until validated
against physical burner observations, this metric is ANALYSIS ONLY and must
not weaken existing conservative CV guards.

### Evaluatie: historische PV-beslisforecast versus actuele toekomst (16 October 2026)

The read-only PV & Flex evaluation overlays two deliberately distinct sources
for the **current** Amsterdam day. Solid blue is exclusively the archived
canonical planner-decision PV forecast, selected at each slot and not
rewritten. Dashed blue is the fresh `/web/planner/current` canonical PV V1
forecast embedded in the presently valid 96-slot Pi plan, shown for the
**currently open quarter and future quarters**, as known when the page was loaded. The read-only
browser adapter validates schema, shadow mode, controlWrites=false, expected
source, 96 slots, generatedAt and validUntil, and skips the overlay if the
endpoint is unavailable or stale. Previous days never fetch this endpoint.
An additive **read-only display-only** fallback uses `displayForecast` from the
latest earlier archived Pi snapshot when the original planner decision expired,
provided the stored PV forecast covers that exact quarter and the snapshot is
at most **45 minutes** old. Its `ARCHIVED_EXPIRED_PLAN_DISPLAY_ONLY` provenance
is explicit. The frontend may draw this archived historical PV value on the
blue curve, but never modifies `forecast`, `plan`, `forecastKWh`, planner
comparability or physical controls. No archive/DB backfill, interpolation or
retroactive decision approval. Outside the 45m bound, genuine gaps remain.

The solid decision line stops at the last *closed* quarter. The dashed
live line starts at the *open* quarter; it includes the actual preceding
archived point as a visual anchor to join the two blue segments. This does
not rewrite either source or fabricate any quarter value. If the adjacent
closed quarter has no archived decision, the gap remains visible rather
than bridging an evidence hole. This is solely an additive frontend
visualization: no new API/control authority, no changed planner forecasts,
no Homey writes and no retroactive evaluation changes.

### PV forecast historical weighting — source change pending Pi deployment (18 October 2026)

GitHub V1 (canonical 15-minute Pi planner input) and V2 (read-only shadow)
change only `HISTORICAL_WEIGHT` from 0.85 to 0.20. The remaining 80% uses
the existing irradiation-based theoretical component; this is not an additional
weather source or a live-PV feedback controller. Existing P1 realtime authority,
PV-calibration profile, timer cadence, forecasts archived before the change,
Homey device writers and heating/EV safety remain unchanged. Runtime effect
and forecast accuracy are **not yet certified** until Pi deploy/readback and
later forecast-versus-actual measurement. The original 18 October 15:00
forecast overestimated production (2367 W forecast; approximately 540 W actual),
but one afternoon is not sufficient to prove the new weighting is optimal.

### Quality-gated daily PV calibration (16 October 2026)

The 15-minute PV forecast was repeatedly reading a historical calibration last
generated 13 September: the builder existed but had no scheduled refresh.
The read-only 16 October check found 2,869/2,875 complete three-inverter
quarters (99.8%), 27 peak-qualified days and all 96 quarter bins represented.
A separate shadow rebuild proved the October envelope differs materially.

The source-managed `ems-pv-history-profile.timer` runs once daily at
00:27 Europe/Amsterdam, after the 00:17 15-minute and 00:20 daily history jobs.
The builder reads SQLite **read-only**, uses only complete power quarters from
all three inverters and promotes the rolling 30-day P80 profile only if at
least seven peak-qualified days, 80 bins, >=95% complete measurements and one
fresh complete three-inverter quarter in the last 36 hours are available.
On failure, it raises a service error without replacing the active profile.
On success, it saves the previous active JSON to
`pv-history-profile.previous.json` and atomically publishes the new JSON.
The existing 15-minute forecast chain picks up changes at its next cycle;
it is not restarted or run separately. Deployment enables the daily timer.
There are no Homey/device writes. This fixes stale calibration, not abrupt
Open-Meteo radiation changes, which require a separate forecast-quality review.

### Private Caddy ingress: Tailscale startup retry (16 October 2026)

Following an unexpected Pi power-off, Caddy could start before Tailscale assigned
`100.127.130.0` and fail with `bind: cannot assign requested address`.
The host was recovered by restarting Caddy after Tailscale became available.
The repository now owns the matching systemd drop-in at
`deploy/systemd-dropins/caddy.service.d/10-tailscale-retry.conf`:
`Wants=tailscaled.service`, `After=tailscaled.service`,
`Restart=on-failure`, `RestartSec=10s`.
The canonical Pi deploy backs up any existing host drop-in, installs the
versioned file and runs `systemctl daemon-reload` **without restarting Caddy**.
The Pi drift check verifies the installed drop-in matches Git source.
Ordering alone is not enough: the 10-second retry handles the interval between
Tailscale service startup and assignment of the specific bind address.
The ingress remains bound only to the private Tailnet IP; no wildcard listener,
public port-forward, new API permissions or Homey/device writes are introduced.
This is a GitHub source change; a later controlled Pi sync verifies it in place.
See `deploy/caddy/README.md` for installation and recovery.

### Quooker forecast-first energy reservation — SHADOW source candidate (16 October 2026)

The Dynamic Pi Planner now selects **one** 0.25 kWh Quooker energy
reservation per local day in the 24-hour action horizon: after WW, EV
opportunity and EV deadline planning, use the future OPPORTUNITY slot
with highest remaining forecast export >=1250 W before the fixed window,
otherwise keep the 17:00 weekday / 13:00 weekend fallback reservation.
The chosen `quookerPlanW` is included in the canonical plan's final net
import/export accounting, not a website-side hypothetical overlay.
EV/WW allocation remains unchanged and takes priority; a Quooker slot
never consumes PV already assigned to Tesla. This is a planning **source
candidate only** until Pi deployment and observed runtime checks pass.
The existing Pi mode/time envelope, Homey 120-second rolling-P1 start
and stop safety, and sole LIVE Cooker writer are unchanged. The fixed
window remains an *execution window*, not evidence that 0.25 kWh will
physically be consumed then. Forecast reservation is never evidence
of a completed heat cycle.

**Primary runtime host:** Raspberry Pi `ems-pi`

Detailed bidirectional runtime chain: `docs/architecture/homey-pi-runtime-dataflow.md`.

Canonical diagnostic source-of-truth and mandatory root-cause documentation rule: `docs/architecture/diagnostic-source-of-truth.md`. End-to-end troubleshooting MUST first identify the canonical source at each boundary; when root cause is established, reusable chain knowledge MUST be captured there before the investigation is considered architecturally complete.

- `apps/cloudflare/` contains the legacy authenticated command Worker, still relevant to the separate GitHub-backed EMS **settings** command. Its old Tesla GitHub-write route is **not** Pi deadline ingress since 2026-10-09. The private Tesla command route is Private Invoer V2, including the iPhone home-screen web app: Tailscale Caddy → Pi Status API ingress. GitHub Pages now publishes only a static landing page; operational runtime snapshots must never be republished to `docs/data/`. See `docs/architecture/public-data-boundary.md`.

### Heating room-isolated Honeywell overrides — SHADOW candidate (14 October 2026)

**Source change only; Pi runtime promotion and evidence still pending.** All six
Heating rooms have the **same independent override policy**. An active
temporary or permanent Honeywell override blocks additional EMS preheating
**only in that room**. There is no special Douwe-room grouping and no
house-wide HOLD inferred merely from one room's override. Honeywell
non-`auto` *system* mode remains a separate system-level safety HOLD.
Normal scheduled baseline heating and the Quatt/CV guard retain their
existing conservative shared heating-source safety behavior.

V0.3 continues to expose the truthful *all-room effective* demand in
`house.baselineHeatingDemandPresent`/`baselineDemandRooms`, even if an
overridden room requests more heat. New additive
`preheatBlockingBaselineDemandPresent`/`preheatBlockingBaselineDemandRooms`
exclude only `TEMPORARY_OVERRIDE`/`PERMANENT_OVERRIDE` demand from that
existing shared preheat guard. This prevents a single user override
indirectly holding every other preheat-ready room while retaining diagnosis
of normal Honeywell heat demand.

V0.5 gives current Honeywell room authority priority over previous
*simulated* Heating ownership: on a room override or incompatible external
target, it emits `HOLD`, releases only that room's shadow ownership and
never proposes `WOULD_RESET_TO_SCHEDULE` over a user's active override.
Other guards and rollback semantics are unchanged and remain shadow-only;
a future live actuator still requires **physical** ownership/readback and
a separately proved reset/watchdog path. An overridden room is reevaluated
only after return to schedule plus a fresh planner grant.

V0.4 `living_area` coordination counts only *currently granted* rooms, not
former members retaining an active shadow step from the prior cycle. If an
individual living-area room receives an override, its granted sibling can
progress after its own measured step is reached; group arbitration cannot
turn that individual override into a broader implicit HOLD. Two explicit
reached-step tests cover both directions of this case.

The offline parametrized six-room cross-layer test suite covers both override
kinds, mid-step takeover, reentry and global Honeywell system-mode safety.
No Homey Heating publisher timer, thermostat write, device control or
Pi deployment is part of this GitHub source candidate.

### Easee authentication v0.4.7 — LIVE, natural refresh accepted (17 October 2026)

**Production ownership:** Homey Advanced Flow
`fea23193-a03f-49dd-9780-7e72ee48747d` is the sole physical Easee
phase writer (`EM v2 | 60 Actuator | EV Power v0.4.7 ATOMIC-TOKENS [LIVE]`).
Homey is the actuator and local safety owner; the Pi remains planner owner.
The same private Homey Logic JSON variable `EM2_Easee_Token_Bundle_V1`
holds the paired access/refresh tokens, expiry and monotonic revision. The
three legacy Logic token variables are rollback-only, not a second live
token owner. No password-based automated bootstrap or second token
service was introduced.

**Incident and targeted repair:** An `EASEE_REFRESH_HTTP_401` occurred
on 14 October and again on 17 October before the repair. The v0.4.7
request sent only `refreshToken` in the JSON body while attaching
`Authorization: Bearer <accessToken>` (potentially expired). PR
[#276](https://github.com/OnsKasteeltje/homey-energy-manual/pull/276),
merged as `35a1f876234521143c67b65ed799a415bd57fc0f`, aligns the
refresh call to the observed Easee client contract: JSON body contains
**both** `accessToken` and `refreshToken` and **no Bearer Authorization
header**; normal physical phase-control requests retain Bearer. This
request-shape mismatch is a strong explanation for the 401; the sole
historical cause of every pre-fix 401 is not independently proven.

**Deployment and operational acceptance (17 October 2026):** The Pi was
synced to the above `main` commit, focused v0.4.7 tests passed 10/10
and the Pi drift check passed. A backed-up, guarded in-place update
preserved the existing four Homey Flow cards; exact live readback
confirmed `enabled=true`, `broken=false` and the new script
SHA-256 `896c5be8ee97b22f91bfefbee6aae62cb59aee2d11e06af9563bee959ab2233e`.
No manual actuator invocation or forced phase switch was performed.
Subsequent natural charging showed 3P→1P and 1P→3P transitions. At the
natural 1P→3P return, Easee physically drew approximately 3×7 A
(5,001 W). Read-only private token metadata changed from revision
`1792231554108` to **`1792231554109` (exactly +1)**; expiry
advanced to **2026-10-17 14:04:06 Europe/Amsterdam** with the token
still valid. The subsequent actuator status was `STABLE`, reason
`SAME_PHASE_CURRENT_APPLIED`, confirmed mode `3P`.
The +1 revision, new expiry and continuing physical operation are
strong production evidence for a successful automatic writer-owned
refresh. No raw HTTP refresh trace was captured, so do not claim
that individual network call was independently packet-verified.

**Residual limitations:** Homey Logic has no documented atomic
compare-and-swap; fully concurrent single-flight refresh is not
guaranteed. Error paths remain bounded and fail closed. This documents
one proven natural refresh cycle, not unlimited future availability.
EV planner/phase thresholds, Homey Gate/Adapter, P1 safety, current
policy and physical write ownership are unchanged.
See `docs/decisions/easee-token-bundle-v047-2026-10-14.md`
for design, rollback and acceptance evidence.

## 1. Source of truth

- GitHub `main` is authoritative for Pi runtime source, deployment definitions and architecture documentation.
- Deployed runtime: `/home/jeroen/ems/runtime/`.
- Pi repository checkout: `/home/jeroen/ems/repo/homey-energy-manual`.
- SQLite `/home/jeroen/ems/data/ems-history.sqlite` is the canonical operational measurement history.
- SQLite `/home/jeroen/ems/data/planner-history.sqlite` is the canonical planner decision/replay history.
- Runtime JSON and measurement history are Pi-local under `/home/jeroen/ems/data/` and SQLite. The public `docs/data/` directory is **not** a runtime-state mirror and permits only the explicitly listed schema, modelling and temporary command/config compatibility exceptions in `docs/architecture/public-data-boundary.md`.
- Homey Logic variable `EM2_Planner_Authority` is the sole runtime selector between Homey and Pi planner authority.
- Electrical warm-water flex in every Pi planner, including the active Dynamic Pi Planner, is gated by canonical `energy-state-v2.json -> hot_water.mode`: `true` = BOILER and eligible; `false` = CV and ineligible; missing/ambiguous = UNKNOWN and fail closed. CV/UNKNOWN must produce `wwPlanW = 0` and must not reduce residual PV available to other flexloads.
- GitHub is **not** a runtime transport dependency for live Homey ↔ Pi state or control.
- Forecast/planner generation is Pi-local end to end. `ems-forecast-chain.service` may build local planner/history/presentation artifacts, but it must not invoke GitHub planner-runtime publishers. The former `publish_planner_shadow.py` and `publish_dynamic_planner_shadow.py` steps are retired from the production forecast chain; GitHub remains source authority, not a rolling planner-state store.
- Planner GitHub publication retirement phase 2 removes the two Pi publisher sources, the Homey planner-publisher source and the three rolling `docs/data/energy-planner-shadow*.json` artifacts from canonical source. The former Homey Advanced Flow is retained only as disabled `RETIRED | Planner Shadow GitHub publisher` with a single note card and no executable cards. No production planner runtime writer to GitHub remains. Host-local planner publication credentials are retirement-only secrets and must not be used by any production service.
- The former Homey Day Series GitHub publisher (`docs/data/energy-day-v2.json`) is likewise retired from the production architecture. Private History V2 reads Pi-local `/web/history/*` resources; GitHub is not a rolling household-history datastore. The retired Homey Day Series flow is retained only as a disabled note-only marker.
- Deployment backs up the full Pi runtime before explicitly removing retired GitHub publisher runtime files, so source deletion does not trip the unmanaged-file guard and rollback evidence remains available. The shared Homey `GH_Status_Token` value was cleared after both Homey GitHub publishers were retired. Daily PV capture validation remains active and Pi-local, but its former GitHub publisher is retired as well. After this deployment, `/home/jeroen/ems/secrets/github-planner-token` has no production consumer and should be deleted from the Pi.

Operational energy history follows the canonical Homey → Pi state direction. Accepted Core state pushes are archived locally on the Pi; automatic Pi polling of Homey Insights is not a production history transport.

### Historical gas/CV evidence — LIVE read-only telemetry (15 October 2026)

The deployed observation-only extension uses the **existing** Homey Core v0.11p P1 and Quatt single-read state, and the Pi `services/pi/api/status/history_archive.py` push-fed history archive. It adds `grid.gas_meter_m3` from P1 `meter_gas` with its own `grid.gas_meter_sample_at` capability-update timestamp, and persists cumulative `grid_p1/gas_meter_m3` (m³) in `ems-history.sqlite` only for a valid P1 source and valid capability timestamp. Repeated unchanged gas updates are idempotent; source resolution stays unknown instead of inventing an electrical five-minute gas cadence. The gas counter includes domestic hot water and is not room-heat consumption.

The already-present `quatt.cv_requested` is retained as a nullable boolean rather than coercing missing values to `false`. History retains separate `quatt_cic/cv_requested` (demand, not burner proof) and `quatt_cic/cv_flame` (potential burner proof, only when the capability is a real boolean). Quatt flame currently reads `null`; unknown must not be called off. The existing `warm_water.source_mode` and `WW_SOURCE_CHANGED` semantic history already record BOILER/CV source changes and must not be duplicated.

**Commissioning evidence (15 Oct 2026):** the exact Homey Core v0.11p executable was reconciled with repository source and updated in its existing enabled Advanced Flow; the Pi installed only `history_archive.py` from release `5e386b717`, without a full deploy. Readback of the accepted Homey state confirmed the gas meter capability value and its independent source timestamp, `quatt.cv_requested=false` and `quatt.cv_flame=null`. Read-only SQLite verification showed a new `grid_p1/gas_meter_m3` row using the gas meter capability timestamp, plus two `quatt_cic/cv_requested=0` observed rows in consecutive Homey pushes; no burner row was manufactured. The Status API had returned HTTP 200 after rollback of an initial over-eager post-restart health check, and the corrected readiness-gated targeted install subsequently returned PASS. The older full-deployment marker must **not** be interpreted as updated by this targeted install. The P1/Quatt Homey read batch, transport ownership, Pi scheduler, physical Homey writers, Honeywell setpoints, EV/WW priority and realtime P1 authority remain unchanged. No new polling, timer, automated setpoint change or live-actuator capability was added. See `docs/architecture/heating-gas-winter-analysis-v0.1.md`.


### P1-only Live vaatwasserdiagnostiek (14 oktober 2026)

De Live-sectie **Actieve verbruikers** toont wasmachine en droger op basis van
directe AEG-programmastatus. De read-only vaatwasserdiagnostiek herkent
uitsluitend sequenties in het **gesigneerde netto P1-fasevermogen L1** en
rapporteert hooguit een indicatieve kandidaat. Geen SolarEdge, GoodWe of
andere omvormermeting is een bron, compensatie of freshness-gate voor
de vaatwasser. Netto L1 kan apparaten onder teruglevering maskeren; de
fingerprint is daarom geen directe verbruiksmeting en niet geschikt voor
vermogensattributie of sturing.

De bestaande Homey Core → Pi-ingest archiveert L1/L2/L3 als afzonderlijke
P1-observaties wanneer `balance.control_gate.grid_measurement_valid=true`.
De oudere `source_timing.p1Fresh`-hint mag een volgens de canonical gate
geldige fasemeting niet onzichtbaar maken. De private API levert een begrensde
historische L1-reeks uit SQLite, onafhankelijk van de aanwezigheid van PV- of
Tesla-meetrijen. Tesla kan uitsluitend optionele interferentiecontext leveren.
Geen nieuwe Homey publisher, plannerpad, actuatie of publieke API.



### Mobile access — private V2 web app

Mobile access uses the existing private EMS V2 website through the Tailscale-only Caddy ingress. On iPhone the site is installed with Safari **Zet op beginscherm** and uses the same `/web/*` read resources and the same PIN-protected `/web/commands/tesla` command ingress as desktop Safari. There is no separate mobile planner, control owner or physical writer.

The experimental native SwiftUI client and its dedicated read-only Mobile V1 endpoint were retired on 2026-10-13 after the browser/home-screen route was validated. No `/api/mobile/*` Caddy route or `EMS_MOBILE_OVERVIEW_V1` endpoint remains. Git history is sufficient for historical reference; the native client is not an active rollback path.

### 1.1 Ruimteverwarming — Honeywell baseline, PV-voorverwarming and Thermal Learning

Honeywell/Resideo remains the comfort and schedule authority. The canonical vendor acquisition boundary is `services/pi/integrations/honeywell/`; it produces `EMS_HONEYWELL_SCHEDULE_V0.2` and `EMS_HONEYWELL_STATE_V0.2` without physical writes. The Honeywell schedule collector refreshes the canonical weekly schedule hourly at `:07`; the current-state collector remains on its five-minute cadence.

The canonical EMS interpretation layer is `services/pi/state/heating/build_heating_room_model.py`, schema `EMS_HEATING_ROOM_MODEL_V0.1`. It joins schedule and current room state by stable canonical room key and keeps two concepts explicit: the raw weekly **scheduled baseline** and the current **effective Honeywell target**. The state collector preserves zone `setpointMode` and vendor-provided temporary-override expiry as `overrideUntil`. Under normal system `auto` + `follow_schedule`, the scheduled transition may be used for preheat only when the live Honeywell target matches the active scheduled target. `temporary_override` and `permanent_override`, non-`auto` system modes, unknown modes and live/schedule target mismatch all block preheat fail-closed while the live Honeywell target remains comfort-demand authority. EMS-facing schedule/override timestamps are offset-aware.

The canonical shadow preheat layer is `services/pi/planner/heating/build_heating_preheat_plan.py`, schema `EMS_HEATING_PREHEAT_PLAN_V0.2`. It remains **READ_ONLY / SHADOW** and creates no physical writes. PV-preheat scope is explicitly limited to six zones: `woonkamer`, `eetkamer`, `keuken`, `serre`, `douwe_slaapkamer`, and `erker_douwe`. `woonkamer` and `eetkamer` retain common `living_area` grouping metadata; the two Douwe rooms are independent candidates. `master_bedroom` and `krijn_slaapkamer` remain normal baseline/comfort rooms outside PV-preheat scope.

The read-only Heating dashboard projects these same six zones through the Web Data API schedule/effective-target, 15-minute temperature history, V0.3 shadow and V0.4 progression endpoints. The schedule resource joins the raw weekly schedule with the already-derived Heating Room Model; it performs no extra Honeywell call. Active overrides are shown from the current model timestamp using the effective target; a known temporary `overrideUntil` resumes the visible weekly schedule after expiry, while permanent/unknown-duration overrides stay flat until fresh Honeywell state changes the mode. Future preheat-window preview is suppressed while `preheatAdvanceAllowed=false`. Each endpoint remains allowlisted to the same six keys; there is no new Homey publisher or physical write. This source change requires explicit Pi sync/deploy and runtime verification before claiming production cutover.

Only an upcoming scheduled Honeywell `UP` transition can become a preheat candidate, and only while the zone is effectively following that schedule. Active temporary/permanent overrides, system-mode effects or live/schedule target mismatch are explicit non-eligibility reasons. The provisional maximum advancement horizon is 180 minutes. Measured room temperature is decisive: when the later Honeywell target is already satisfied, no preheat candidate exists. When an eligible larger baseline increase is advanced, V0.2 exposes candidate setpoint steps of at most 0.5 °C and skips already-satisfied steps. The later Honeywell target is an absolute ceiling. `DOWN` and `NONE` transitions are never advanced.

Normal Honeywell schedule execution remains baseline comfort demand. EMS creates no new heat demand. PV-voorverwarming may only shift already-planned future Honeywell demand earlier when usable forecast PV-export potential exists; it must not intentionally create grid import merely to absorb energy. `candidate.startAt` remains `null` in the heating-preheat layer. Forecast PV-export evaluation and eventual joint allocation with WW and EV remain the responsibility of the existing Dynamic Pi Planner; this release does **not** modify that planner.

No thermal power, heat-up duration, COP, building heat loss or room-response coefficient is invented by Heating Preheat V0.2. The 180-minute horizon and 0.5 °C advancement steps are shadow guardrails, not learned physical constants.

Heating Preheat V0.3 adds a second, still **READ_ONLY / SHADOW**, safety-state layer at `services/pi/planner/heating/build_heating_preheat_shadow_v0_3.py`. It combines the canonical Heating Room Model, the V0.2 candidate plan and the existing read-only Quatt current artifact into `EMS_HEATING_PREHEAT_SHADOW_V0.3`. It derives house-wide `baselineHeatingDemandPresent` from the **effective current Honeywell target** of every canonical zone, not from a hidden scheduled target during an override. It distinguishes normal baseline heating from pure EMS-preheat eligibility and checks the existing Quatt observer signal `observerOnly.cvActive` on every shadow evaluation. Normal baseline CV demand is not a preheat fault; CV assist while no baseline demand exists blocks a new pure-preheat increment. Missing, invalid or stale Quatt current state fails closed for new preheat increments only.

Quatt capability `measure_boiler_cic_central_heating_onoff_boiler` is canonically projected by the EMS as `observerOnly.cvActive`. The former EMS alias `boilerAssistOn` is retired because it was ambiguous with domestic hot water and suggested an action rather than an observation. `cvActive` is observation-only: it never lowers a Honeywell target, switches the CV off or suppresses baseline comfort demand. Freshness remains governed by the existing Quatt current artifact `generatedAt` and its existing bounded age. `observerOnly.cvActive.observedAt` records the successful read that produced the value and must be coherent with that same fetch, but it is not a second independent stale gate. Homey's capability `sourceLastUpdated` may remain old while an unchanged boolean is freshly observed and is retained only as source-change provenance.

V0.3 does **not** grant PV opportunity, choose a physical Honeywell target or write any device. `plannerGrant` remains `NOT_EVALUATED` until common Dynamic Pi Planner allocation is implemented, and `controlWrites=false` is part of the schema boundary. V0.3 propagates the V0.2 `maxAdvanceMinutes` value as read-only policy metadata so downstream observability can use the planner-owned horizon without redefining that policy. The local runner `run_heating_preheat_shadow_v0_3.py` consumes only already collected Pi artifacts and publishes derived state under `/home/jeroen/ems/data/`. Its five-minute systemd timer is scheduled after the existing Honeywell-state and Quatt-current collectors and performs no Homey call.

The Quatt current artifact remains an observer-only derived runtime artifact at `/home/jeroen/ems/runtime/thermal/quatt-current.json`. That `runtime/thermal/` compatibility directory is operational state, not generic repository-managed source, and normal Pi deployment MUST preserve it across `rsync --delete`. If the Quatt artifact is temporarily missing or malformed, the V0.3 runner MUST still publish a fresh fail-closed shadow result so downstream layers see `CV status unknown` rather than inheriting an older V0.3 artifact.

The same fresh fail-closed rule applies to invalid Honeywell state/schedule input. A production incident on 2026-10-06 showed `erker_douwe.roomTemperature_C=null`: the Honeywell collector truthfully preserved the missing measurement, but the strict Heating Room Model rejected it as non-numeric and the former V0.3 runner exited, leaving an older V0.3 artifact on disk. V0.3 now catches expected Honeywell source/contract errors and publishes a fresh `EMS_HEATING_PREHEAT_SHADOW_V0.3` with `sourceStatus.status=INVALID`, no reused room observations and no Heating grant. Flex Priority converts that state to `HOLD_UNKNOWN`; V0.4 clears any active shadow progression through `BLOCKED_SOURCE_INVALID`; V0.5 remains fail-closed through its existing source/contract guard. No missing temperature is substituted, carried forward as current, or invented. `ems-health` treats a fresh V0.3 with invalid `sourceStatus` as current `SOURCE_INVALID` degradation rather than healthy freshness.

Frontend V2 separates the thermal analysis surface from cross-domain PV/flex commissioning. The dedicated **Verwarming** page joins, for presentation only, the Honeywell weekly schedule plus effective-target semantics, six hours of canonical `measurements_15m` room-temperature history and up to seven days of sparse **observed Honeywell target history** from `GET /web/heating/temperature-history`, current V0.3 preheat eligibility/window and current V0.4 progression. The target history is produced by the existing Pi-local semantic-event observer from `honeywell-state.json`; it records the first observation as a commissioning baseline and thereafter only changes in `targetTemperature_C`, `setpointMode`, `overrideUntil` or `systemMode`. No extra Honeywell polling, new history timer or control path is introduced. The rendered **Honeywell effective baseline** uses only observed target evidence for the past; missing pre-commissioning evidence remains a gap and the weekly schedule is never used to reconstruct historical targets. From now forward, current effective Honeywell state and the weekly schedule may still define the future according to follow-schedule/override semantics. The line remains visually distinct from measured temperature and the hypothetical V0.4 shadow target; raw schedule intent remains source context rather than historical fact. For forward validation, the page may additionally render light potential preheat windows for every future Honeywell `UP` transition already visible in its schedule horizon, using the backend-projected V0.2 `maxAdvanceMinutes`; this preview is presentation-only and does not make those later transitions current V0.3 candidates. Persisted V0.4 opportunity/step history remains authoritative for historical opportunity and dark EMS-intent rendering. When an active Honeywell override supersedes schedule-following semantics, V0.4 preserves already-closed historical windows but removes stale current/future schedule opportunities that overlap the active override; a temporary override may retain a future window only when that window starts at or after the known `overrideUntil`. The frontend applies the same rule defensively while a freshly rebuilt V0.4 artifact propagates. The page may draw the current shadow target from its recorded `activeStepStartedAt` through now, but it must not invent historical V0.3/V0.4 events from current snapshots. PV, EV and WW analysis stay outside this page. PV Flex remains the cross-domain priority/energy commissioning surface. All these resources are read-only presentation projections and have zero control impact.

Cross-domain Heating ↔ EV arbitration is prepared separately under `services/pi/planner/joint/build_flex_priority_shadow_v0_1.py`, schema `EMS_PI_FLEX_PRIORITY_SHADOW_V0.1`. This layer is also **READ_ONLY / SHADOW** and does not replace the active Dynamic Pi Planner. It applies the agreed constraint-first/slack rule: a hard EV deadline state (`MUST`) overrides Heating; otherwise the flexible opportunity whose useful window closes first receives first claim when PV opportunity exists. Heating priority reserves **0 W** up front; EV remains eligible for residual realtime PV when Heating is first. P1 remains the realtime opportunity authority, Heating may not intentionally create grid import, and `physicalWriteAllowed=false` is part of the shadow contract. Flex Priority accepts a Heating contender only while the source V0.3 shadow is within the same bounded 420-second freshness horizon used downstream by V0.4. Stale/future Heating input can never be republished as a fresh Heating grant; the arbitration result remains fail-closed for Heating while an already-hard EV `MUST` constraint stays authoritative. Pi deadline lifecycle state remains authoritative for that classification: only a `TRACKING` deadline with `remainingKWh > 0` can become `AVAILABLE_LATER` or `MUST`. `EXPIRED` is terminal for Flex Priority, is reported with `deadlineActive=false`, never maps to `MUST`, and cannot block an otherwise eligible Heating window merely because the immutable source command still carries `active=true`.

Production Dynamic Pi Planner Heating Grant V0.1 is defined under `services/pi/planner/heating/build_heating_production_grant_v0_1.py`, schema `EMS_PI_DYNAMIC_HEATING_GRANT_V0.1`. It is an authoritative **planner-grant boundary only**, not a second planner and not a physical-control path. The builder joins the current `EMS_PI_DYNAMIC_SHADOW_PLAN_V0.3` slot, V0.3 Heating eligibility and Flex Priority V0.1. Shared forward opportunity is read from the existing slot field `evResidualExportW`; no separate Heating PV pot or watt reservation is introduced and `powerReservationW=0` remains explicit.

Planner authority and realtime execution permission stay deliberately separate. A `PRODUCTION_GRANT` requires current planner validity, fresh/correctly ordered Heating and Flex state, and Flex ownership for Heating. The Pi-local P1 snapshot is advisory evidence only; before any future physical Heating start or progression increment, a downstream Homey execution edge must re-evaluate fresh realtime P1 and fail closed unless export is present and import is absent. Honeywell remains baseline/comfort authority. The grant builder and V0.4 remain `controlWrites=false` and `physicalWriteAllowed=false`.

V0.4 consumes `EMS_PI_DYNAMIC_HEATING_GRANT_V0.1` instead of interpreting Flex `SHADOW_GRANT` directly. The Web Data API V0.4 progression projection must validate `allocationAuthority=EMS_PI_DYNAMIC_HEATING_GRANT_V0.1` as well; accepting the older `EMS_PI_FLEX_PRIORITY_SHADOW_V0.1` value is forbidden. This exact API contract mismatch caused an HTTP 503 during six-room Heating dashboard commissioning on 2026-10-10, although the six V0.4 rooms and the underlying shadow chain were valid. The regression suite covers both the canonical grant authority and fail-closed rejection of the obsolete Flex authority. The existing V0.4 `:20` service builds the production grant immediately before progression, so no extra timer or parallel planner path is introduced. V0.5 remains downstream and SHADOW-only; the Pi→Homey Heating publisher stays parked and no Honeywell actuator or realtime execution edge is enabled.

The Heating SHADOW cadence is deterministic. A production observation on 2026-10-04 showed that the former relative Flex timer (`OnUnitActiveSec=60s`) could drift into the V0.4 phase: on a V0.3 refresh minute V0.4 could run milliseconds before the new Flex snapshot, making `priorityGenerated < heatingGenerated` and correctly but unnecessarily forcing one fail-closed minute. The canonical active timer phases are therefore: V0.3 at second `:00` on its five-minute refresh minute, Flex Priority at `:10` every minute, V0.4 at `:20`, and V0.5 at `:30`. The historical Homey SHADOW publisher slot remains `:35` but its timer is parked. These local control-chain timers use `AccuracySec=1s`; relative Flex scheduling is forbidden. Freshness/order guards remain unchanged and continue to fail closed if an upstream service actually misses its phase.

A deployment incident on 2026-10-06 is now part of the canonical regression boundary. A transient feature-branch service file contained a literal `\\n` between `ExecStartPre=` and `ExecStart=`; systemd then reported “Service has no ExecStart” and the V0.4 timer entered failed state. Canonical source now requires exactly one physical `ExecStartPre=` line for the production-grant runner and exactly one `ExecStart=` line for V0.4, and the deploy-contract test rejects a literal `\\nExecStart=`. The timer failure was operational fail-closed behavior, not a Heating-decision failure.

Heating Control Gate V0.5 is the first explicit **control-boundary SHADOW** under `services/pi/control/heating/`, schema `EMS_HEATING_CONTROL_GATE_SHADOW_V0.5`. It remains Pi-local and has no Homey/network/device client. It revalidates V0.3/V0.4 freshness/order, V0.4 upstream safety, Honeywell `UP`, CV safety, planner grant, target ceiling and <=0.5 C progression before emitting `HOLD`, `WOULD_SET_TEMP`, `WOULD_KEEP_TEMP` or ownership-bounded `WOULD_RESET_TO_SCHEDULE`. Every command remains hypothetical (`physicalWrite=false`); top-level `controlWrites=false` and `physicalWriteAllowed=false`. Shadow ownership is not physical Honeywell ownership. LIVE promotion requires a separate Pi->Homey contract plus Homey adapter/gate, exactly one Honeywell writer and acknowledgement/readback. V0.5 is a commissioning lifecycle state and must be promoted or retired/archived at LIVE cutover.

Heating commissioning observability is durable before any LIVE promotion. The existing Pi-local `flex_context_snapshots` archive remains schema `EMS_PI_FLEX_CONTEXT_SNAPSHOT_V0.1` for historical-reader compatibility and receives an additive `controlGate` projection containing V0.5 source/check/command/shadow-ownership evidence. Volatile timestamps and freshness ages do not create history rows, but semantic V0.5 transitions such as `WOULD_SET_TEMP`, `WOULD_KEEP_TEMP` and `WOULD_RESET_TO_SCHEDULE` do. The archive cadence runs at `:40`, after V0.4 `:20` and V0.5 `:30`. `ems-health` monitors artifact freshness plus timer/service health for V0.3, Flex Priority V0.1, V0.4 and V0.5. For inactive oneshot services where systemd no longer retains `ExecMainExitTimestamp`, an explicitly mapped Heating function may close only the `NOT_PROVEN` gap using a non-empty timer last-trigger plus a fresh expected artifact while service `Result`/exit status remain successful; actual service failure still degrades immediately.

Heating Pi -> Homey control-contract V0.1 is a proven **SHADOW-only**
boundary. The dedicated Intent -> Adapter -> Gate chain remains installed and
hard-blocked from LIVE execution: `physicalWriteAllowed=false`,
`deviceWrites=false`, `liveExecutionAllowed=false`, and no Heating actuator
exists. The authoritative Dynamic Pi Planner Heating grant now exists, but it feeds only the
local V0.4 SHADOW progression; it does not authorize Homey or Honeywell execution.

The recurring Pi -> Homey Heating publisher is therefore **parked**. Its
systemd timer must remain disabled; `--apply`, `--resume` and
`--runtime-only` all leave it disabled. `--resume` is now only a one-shot
commissioning proof and may perform one paced SHADOW publish/readback cycle.
Normal Heating operation stops at the Pi-local V0.5 artifact. This removes
unnecessary Homey API load and avoids solving transport/rate-limit details for
a SHADOW path that has no production consumer.

The active local cadence is V0.3 `:00` (when due) -> Flex `:10` -> V0.4
`:20` -> V0.5 `:30`. A historical Homey publisher slot remains defined at
`:35` for controlled commissioning only, but its timer is disabled. LIVE
promotion remains blocked until the production-grant-fed SHADOW chain has been
observed cleanly in normal operation and exactly one guarded Honeywell actuator
with acknowledgement/readback and rollback semantics is deliberately implemented.

**Heating continuation checkpoint:** `NEXT_HEATING_STEP_SHADOW_OBSERVATION_BEFORE_EXECUTION_EDGE`.
The next step is observation of the production-grant-fed SHADOW chain; do not
start the Homey execution edge or Honeywell writer before that evidence is reviewed.
The completed/parked SHADOW boundary and exact re-entry sequence are recorded in
`docs/commissioning/heating-homey-shadow-chain-v0.1.md` under
“Continuation checkpoint — 2026-10-04”. That checkpoint is the canonical
handoff to prevent cadence, Homey commissioning, notifier or 429 work from
being repeated without new evidence.

The former legacy `src/pi/ems-runtime/thermal/build_thermal_observer.py` is retired rather than migrated as a parallel thermal model. Its overlapping Honeywell/schedule/room-state responsibility is superseded by the canonical Heating Room Model. There must not be both `EMS_THERMAL_OBSERVER_V0.1` and `EMS_HEATING_ROOM_MODEL_V0.1` as competing descriptions of room-heating state.

Quatt acquisition that remains useful for thermal analysis is canonicalized under `services/pi/integrations/quatt/collect_quatt_current.py`. The production systemd unit points to this target-structure source. Quatt telemetry, canonical room state and historical measurements form the input basis for **Heating Thermal Learning**: empirical evaluation of room response, heat retention, useful advancement horizon and rebound around the original Honeywell comfort time. Thermal Learning is observational; it does not create a second comfort authority or physical writer.

Canonical Thermal Learning objective: use the house only as a thermal buffer
for already scheduled Honeywell heat demand when this can absorb otherwise
exported own PV without material additional grid import over the complete
thermal episode. Reduced PV export alone is not success: retained useful heat,
later heating demand and the subsequent grid-import/export consequence must be
evaluated together. Thermal Learning remains READ_ONLY / SHADOW and supplies
future empirical evidence to the planner; it is not a second planner or
comfort/control authority.


Detailed component documentation is under `docs/software-architecture/components/space-heating.md`, `heating-room-model.md` and `heating-preheat-plan.md`.

Honeywell runtime deployment remains a mixed managed/runtime-state directory. Repository-managed source may be refreshed, but host-local `.venv/`, `config/account.env`, `cache/oauth-token.json` and last valid generated outputs must survive normal source deployment. Secrets, OAuth cache and generated runtime output remain outside GitHub.

## 2. Control architecture

There are two deliberately separate runtime directions.

### 2.1 State direction — Homey → Pi

```text
Homey devices / P1 / PV / Easee / boiler / Quatt
                    ↓
        Homey Core v0.11p
                    ↓
            EM2_Public_State
                    ↓
EM v2 | 05 Transport | Homey→Pi State Push v0.1
                    ↓
 POST /state/energy over trusted LAN
                    ↓
         ems-status-api.service
                    ↓
 state_ingest validation / anti-replay
             ↙                    ↘
 energy-state-v2.json        ems-history.sqlite
             ↓                    ↓
        Pi forecast / planner / analytics
```

The state path is push-based. The Pi must not poll Homey merely to reconstruct canonical Core state. Accepted state is written atomically to `/home/jeroen/ems/data/energy-state-v2.json`; accepted payloads are also archived locally to operational history. Freshness and ordering use source timestamps and monotonic revision semantics; stale, future-skewed, replayed or malformed payloads fail closed.

**2026-10-14 — Live freshness trial (Homey verified):** The existing active
`EM v2 | 00 Core Tick | v0.11p PINNED SOURCE` Advanced Flow
(`227f8d3b-7551-46dd-837d-1b8c69add824`) changed **only** its
`homey:manager:cron:every_nth` trigger from 5 to **2 minutes**. Before
change, its entire 59,064-character HomeyScript matched
`src/homey/core/core-v0.11p.candidate-homey.js` byte-for-byte. Homey
readback after change confirmed enabled=true, broken=false, one 2-minute
cron trigger, identical script and identical remaining cards/edges.
The existing `EM2_Public_State` variable-change transport flow remains
the sole Homey→Pi Core publisher; Homey EV/WW actuators, Pi planner,
state-ingest, history source and frontend polling (15s) were not changed.
This is a **cadence pilot**, not proof yet of 2-minute accepted Pi pushes:
verify actual `meta.source_sample_at` advancement and stale/fresh source
gates on Pi. Rollback: change this same trigger `args.n` from 2 back to 5;
do not activate an alternative Core writer or the disabled rollback flow.
The unchanged legacy snapshot field `meta.min_publish_interval_sec=300`
and Core `MIN_DIRTY_MS` / `HEARTBEAT_MS` values describe prior publication
policy; they were not silently modified. Their downstream meaning must not
be used to assert that the 2-minute experiment is already effective.

Homey Core v0.11p publishes state schema 2.13. Schema 2.13 adds cumulative counters `grid.energy_import_kwh`, `grid.energy_export_kwh`, `pv.solaredge_energy_kwh`, `pv.goodwe_4200_energy_kwh` and `pv.goodwe_2000_energy_kwh`. The Homey→Pi transport is intentionally not the semantic schema-compatibility owner: it requires a present schema identifier and valid publisher family but does not pin one exact schema version. Canonical Pi `services/pi/integrations/homey/ingress/state_ingest.py` owns compatibility and currently accepts the explicitly reviewed set `{2.12, 2.13}`; unknown versions remain fail-closed. Runtime validation on 2026-09-19 accepted a genuine v0.11p/schema-2.13 push with HTTP 202 and `stateWritten=true`, and the five cumulative counters were present in canonical `energy-state-v2.json`.

### 2.2 Control direction — Pi → Homey

```text
Pi forecasts + history + fixed-contract policy
                    ↓
        Pi hardened dynamic planner
                    ↓
          Pi /control/current
                    ↓
 Homey PI Dynamic Planner Bridge
                    ↓
          EM2_Power_Intent
             ↙             ↘
       EV chain          WW chain
 adapter → gate       adapter → gate
       ↓                  ↓
 EV actuator LIVE    WW actuator LIVE
       ↓                  ↓
     Easee              boiler
```

The Pi is the active planner authority. Homey is the realtime state, executor and local safety layer. The planner itself never writes physical devices. `EM2_Planner_Authority` remains the single HOMEY↔PI authority gate; dual planner authority or dual independent writers are forbidden.

### 2.3 Production website / operational-data boundary

The private Pi-hosted EMS frontend is the **production website**. Live operational data is served same-origin through Caddy and the dedicated read-only Web Data API. The canonical Live resource is `GET /web/state/current`, projected from `/home/jeroen/ems/data/energy-state-v2.json` through an explicit allowlist.

Production presentation path: private EMS frontend -> Caddy on trusted LAN -> `/web/*` -> Web Data API `127.0.0.1:3200` -> canonical Pi runtime state.

GitHub is not runtime-state transport for the production Live website. The former GitHub energy-state publisher, its systemd service/timer, and the derived `docs/data/energy-state-v2.json` publication artifact were removed from the repository on 2026-09-26 after the private Pi-hosted Frontend V2 cutover. They are not supported rollback paths and must not be reintroduced as production transport.

The former MkDocs/GitHub Pages Live, Planner and History operational views are retired. GitHub Pages no longer stages a Frontend V2 preview and no longer depends on Planner/History runtime JSON publication; Frontend V2 is deployed only to the private Pi-hosted production boundary. The Pages site is now a documentation boundary, with Groups/Phases retained temporarily because it still provides unique phase/topology diagnostics. This remaining diagnostic page does not make GitHub an allowed production runtime-state boundary.

### 2.4 Frontend V2 shared navigation governance

Frontend V2 uses one shared main-navigation source: `frontend/shared/navigation.js`. Individual V2 page HTML contains only the navigation mount and must not maintain a second hardcoded menu. The Architecture Gate executes `tests/frontend/test_v2_shared_navigation_contract.py` to enforce this boundary.

For frontend incidents the diagnostic chain is: **GitHub source -> deployed `/var/www/ems-frontend-v2` -> served HTTP -> browser/site data**. When source, deployed files and served HTTP agree, browser cache/site-data remediation must not trigger EMS control, Web Data API or Caddy changes.

Recovery from strongly diverged Git histories must start from a proven good/current base after compare/merge-base/dependency analysis. Force-resetting a recovery branch or blindly transplanting divergent patches is not an accepted recovery method.

## 3. Production contract policy

Production remains locked to the fixed three-year ENGIE contract:

- `productionContractMode = FIXED`;
- `productionContractId = ENGIE_3Y_2026_2029`;
- `productionSupplier = ENGIE`;
- dynamic pricing is **disabled for production**;
- dynamic prices may only be used for shadow, analysis or replay;
- automatic fallback to DYNAMIC is forbidden;
- automatic contract-mode switching is forbidden;
- invalid or inconsistent configuration must fail closed.

Ordering rule:

**contract mode → permitted economic model → permitted price source → planner decision**

## 4. Pi planning chain

The active general planner remains the hardened rolling 24-hour Pi planner with 96 quarter-hour slots. It owns joint strategic allocation of flexible demand while preserving hard comfort/safety feasibility. The term **dynamic planner** refers to rolling optimization, not a dynamic electricity contract.

Production forecast generation has one cadence owner: `ems-forecast-chain.timer` at minutes `:03/:18/:33/:48`. After successful 2026-10-06 Pi validation of the atomic chain, the former standalone weather/PV timers **and services** were retired completely: `ems-weather-forecast.timer/.service` and `ems-pv-forecast.timer/.service` are absent from the canonical `deploy/systemd/` set and are removed from `/etc/systemd/system` by `scripts/deploy_ems_pi.sh`. Deployment backs up any still-installed copies before removal; rollback source remains available through deployment backups and Git history, not as dormant production units. `ems-health` monitors forecast execution through `forecastChain`, while weather/PV/Quatt artifacts remain independently freshness-checked under EMS DATA.

From the 17 October 2026 source-decoupling release, the **sole external Open-Meteo intake** is `ems-open-meteo-refresh.timer` at `:00/:30` (two cycles per hour). The input-only `ems-open-meteo-refresh.service` makes **four** bounded network requests (one shared main weather response including `terrestrial_radiation`, three independent GTI orientations), validates the complete **96-slot future horizon**, and atomically promotes `/home/jeroen/ems/data/open-meteo-source-cache.json`. Open-Meteo refresh failure preserves the prior cache and reports a failing service run, but does not directly block a planner cadence. Retired standalone weather/PV *planner producers* remain retired.

`ems-forecast-chain.timer` remains the sole **15-minute planner generation owner** at `:03/:18/:33/:48`. Both canonical weather and PV V1 builders consume **only** the immutable current Open-Meteo cache snapshot, with no external network calls; they regenerate 96 aligned current-axis slots for the existing downstream Quatt, PV, WW, EV, Flex and shadow plans. Their output records both local `generated_at` and original `sourceFetchedAt` provenance. The reader refuses future-skewed, malformed, incomplete, or **older than 90 minutes** inputs, and the hardened planner validates original `sourceFetchedAt` in both weather and PV artifacts in addition to existing artifact freshness gates. A failed refresh cannot rebrand old external data as fresh. At 90 minutes or any lost full-horizon coverage, the planner fails closed (no new control authority). No second PV model, pricing-policy change or physical Homey write path is introduced.

**Commissioning is deliberate, not automatic:** after all tests and source sync, preflight a complete cache fetch using the repo source *before* applying the canonical Pi deployment; then deploy source and units with backup, enable the new intake timer explicitly, and verify consecutive scheduled forecast cycles plus `ems-health`. The canonical deploy script installs units and reloads systemd but does not enable the new timer or restart long-running services. Do not remove the cache freshness/horizon gates to mask upstream outages.

Previously both the weather and the PV builder made their own Open-Meteo requests (five network calls per 15-minute cycle); the bounded transport logic remains in `services/pi/forecast/open_meteo_transport.py` and is now used **only by the intake service**. Each request has one transient retry after two seconds, with a 20-second timeout; invalid HTTP 4xx/certificates still fail immediately.

This policy was introduced after the 2026-10-05/06 incident analysis proved two separate `_ssl.c:1012` handshake timeouts: the 23:33 forecast-chain run had already completed planner-axis, weather import and Quatt forecast before `fetch_pv_forecast.py` timed out on its Open-Meteo HTTPS handshake; the 04:46 legacy standalone weather run timed out on the first `fetch_weather_forecast.py` Open-Meteo handshake. Both later recovered without intervention. The failure class is therefore treated as transient external connectivity, not planner/data corruption.

EV opportunity forecasting is phase-aware from 2026-10-01. The strategic 15-minute planner mirrors the production realtime phase-entry bands: OFF→1P at 1350 W residual PV and OFF/1P→3P at 4400 W. Within 1P it plans 6–16 A as 230 W/A (1380–3680 W); within 3P it plans 6–16 A as 690 W/A (4140–11040 W). Opportunity uses PV as the primary energy source but permits at most 30 W nominal planned import in the 1350–1379 W 1P/6 A entry band (1380 W EV minimum); marginal PV scoring excludes that imported amount. No broader import authority is granted to the strategic planner. The Homey realtime executor retains its already bounded 250 W instantaneous entry viability deadband and up to +300 W predictive import down-limit; measured P1 remains the physical import authority. The realtime stop/downshift hysteresis (1P stop below 1100 W on the rolling 2-minute signal, 3P leave below 3600 W) and the 120-second minimum mode dwell remain Homey executor responsibilities and are not simulated as sub-slot state by the 15-minute planner. EV deadline charging remains a separate hard-constraint path and is forced to 3P. This removes the former planner-only 3P abstraction in which 6 A was always treated as 4140 W.

From 2026-10-10 (planner source merged in PR #228), the strategic Dynamic Pi Planner's **near-horizon P1 forecast correction** compensates for EV consumption already absorbed behind the meter. For a connected, actively charging Tesla with valid canonical measurements, the derived export headroom is `availableForEvW = max(0, tesla.power_w - grid.power_w)`, where signed `grid.power_w` is positive on import and negative on export. Thus a charging EV does not make its own PV opportunity disappear from the forecast correction. The adjustment applies to the median/trend P1 export baseline used by the strategic forecast; it does **not** alter the canonical PV-production forecast, the physical P1 reading, the phase-entry thresholds, or Homey realtime control. The original observed P1 export remains stored as `exportW` in `recentP1ExportSamples`, with the calculated `availableForEvW` stored separately; older samples without this field retain the original measured-export behavior until they naturally age out. Compensation falls back to raw P1 export when the Tesla is not charging or connected, EV power or signed P1 is missing/invalid, canonical `meta.source_sample_at` is more than 360 seconds old or future-dated (allowing the five-minute Homey push cadence to cover the planner's :03/:18/:33/:48 runs), or P1 is explicitly marked stale. The planner's resulting values remain read-only decision inputs; this change introduces no physical writes, separate control authority, or Homey/Easee modification.

Bridge v1.5.9 is **LIVE** on stable Homey Advanced Flow `8bf53fdb-76f4-47db-8ccb-773ac515f06e` as `EM v2 | 20 Power Intent | PI Dynamic Planner Bridge v1.5.9 ADAPTIVE UPSCALE [READY]`. Canonical source is `apps/homey/control/ev/pi-dynamic-planner-bridge-v1.5.9.adaptive-upscale.js`. The 2026-10-04 same-day replay showed that most residual PV export occurred while the EV was already charging rather than because the planner missed the opportunity window, so v1.5.9 changes only same-phase 3P upward current response. Phase thresholds, OFF re-entry dwell, 1P→3P dwell, deadline force and fast down-regulation remain unchanged. The normal bounds stay +3 A in 1P and +2 A in 3P; only an already-confirmed 3P session may use up to +4 A when instantaneous P1 export, the ready 2-minute rolling available-power signal, the instantaneous predictive desired current and settled physical Easee current all support the same larger step. The diagnostic reason is `PREDICTIVE_UP_ADAPTIVE_EXPORT`; controller diagnostics are `EM2_EV_PHASE_CURRENT_CONTROLLER_V0.4` and expose rolling desired current, current export, candidate adaptive step and applied step. Adapter/Gate/Writer contracts remain unchanged and writer v0.4.7 remains the sole physical Easee writer. The exact targeted post-write readback verified stable Flow ID, enabled=true, broken=false, five cards, byte-identical non-script cards and exact v1.5.9 script source.

For opportunity stop/restart semantics, a planner quarter-hour marked `RUN / OPPORTUNITY` is permission and strategic allocation, not a command to charge continuously through that slot. The Homey realtime executor may drive the EV to `OFF/IDLE` when the rolling available-power signal falls below the phase-specific stop threshold. In particular, 1P stops below 1100 W rolling available power. Restart from OFF requires the rolling signal to recover to at least 1350 W, instantaneous power sufficient for minimum 1P, and the v1.5.8 120-second OFF re-entry dwell. Promotion from 1P to 3P requires rolling available power of at least 4400 W, instantaneous 3P/6 A viability and the separate 180-second 1P→3P dwell. The 2026-10-04 12:45–13:00 event demonstrated why planner opportunity and realtime physical execution must be diagnosed separately; later same-day minute telemetry showed that the former unified 300-second upward dwell left material PV export during rapid irradiance recovery, motivating the bounded v1.5.8 reduction.

Heating Preheat V0.2 does not alter the active Dynamic Pi Planner. It exposes only validated shadow advancement candidates; PV-slot selection and any later competition/allocation between WW, heating-preheat and EV remain outside the heating candidate builder.

Planner decisions are archived best-effort in `/home/jeroen/ems/data/planner-history.sqlite`; measured actuals remain in `/home/jeroen/ems/data/ems-history.sqlite`. Retrospective performance analysis must distinguish measured actuals, archived decision context and any unconstrained upper-bound benchmark from a future constrained replay optimum.

Runtime validation on 2026-10-04 exposed that canonical operational power
measurements are approximately five-minute cadence, while the initial V0.1
candidate rejected every measurement interval over 120 seconds and therefore
integrated zero hours. The cadence correction accepts canonical measurement
intervals up to 600 seconds for energy integration, keeps 120 seconds as the
preferred attribution resolution and segments coarse intervals at durable EV
control state-change boundaries. The resulting replay integrated 22.5 hours
and reproduced 6.8958 kWh observed export. Follow-up inspection showed that
`ev_control_events` is intentionally semantically deduplicated: absence of a
new row means no normalized control-state change, not a missing heartbeat.
V0.1.1 therefore loads the latest pre-day state as a baseline and carries a
known control state until the next durable change; age over 90 seconds reduces
otherwise-HIGH confidence to MEDIUM instead of erasing the state. V0.1.1 also
requires strictly positive proven additional capture before an actuator failure
may be labelled `REAL_MISSED_OPPORTUNITY`; otherwise it is constraint-driven.
This preserves useful five-minute energy evidence without claiming direct
120/180-second measurement precision.

Constrained Replay V0.1.1 is now runtime validated as the first deterministic
short-timescale constrained replay. Canonical source is
`services/pi/history/constrained_replay_v0_1.py`, schema
`EMS_PI_CONSTRAINED_REPLAY_V0.1.1`, with explicit scope `EV_EXPORT_ONLY`.
It reads only `ems-history.sqlite/measurements`, durable
`ev_control_events` and `semantic_events`; it performs no Homey/network,
planner or device/control write. It classifies time-aligned observed export as
`UNAVOIDABLE_EXPORT`, `CONSTRAINT_DRIVEN_EXPORT`,
`REAL_MISSED_OPPORTUNITY` or `INSUFFICIENT_EVIDENCE`. The classification
is deterministic and conservative: missing/stale control evidence is never
promoted into a performance conclusion. In V0.1, “unavoidable” is explicitly
EV-relative and must not be generalized to WW/Heating/appliance/battery
flexibility. The existing PV-surplus absorption backtest remains the separate
longer-horizon technical allocation/capacity backtest and is not replaced by
this incident/performance replay. Runtime validation on the Pi is required
before the replay is exposed as AI evidence.

## 5. Current control endpoint

The Pi exposes `GET /control/current`. A valid production response uses schema `EMS_PI_CONTROL_COMMAND_V0.1`, is bounded to the current quarter-hour slot and planner validity, and fails closed on stale or invalid planner input. The endpoint is a readiness/command endpoint, not a second authority selector.

### EV deadline health watcher

The canonical local `ems-ev-deadline-command.path` watches the private Pi deadline command for changes and triggers `ems-ev-deadline-state.service`. The separate `ems-ev-deadline-state.timer` remains the derived-state watchdog. The read-only `ems-health` monitor therefore checks the active `.path` unit as `evDeadlineCommand`, and checks the state timer/service as `evDeadlineState`. The retired GitHub-fetch `ems-ev-deadline-command.timer` and `.service` must **not** be monitored or reactivated.

### EV deadline start margin (23 December 2026; LIVE, first real charging session still to be verified)

The Pi deadline state now places `latestStartAt` 15 minutes earlier than the calculated charging time requires. In 30 days of history, several requests expired with a shortfall of about 0.5 kWh because charging started at the last calculated minute. Homey Bridge v1.5.9 already uses the earliest of the Pi value and its own calculation, so Homey is unchanged. Deadline, goal, `maxA`, expiry and safety gates are unchanged. Flex Priority treats the EV as `MUST` 15 minutes earlier as a result. The state builder runs from the repository checkout: updating that checkout activates the change at the next 60-second refresh, before any runtime deploy.

### 5.1 EV deadline independence — PR #212 (LIVE since 2026-10-09)

A deadline is explicit user intent, independent from PV opportunity planning. The prepared Pi contract retains the **single** `GET /control/current` endpoint and existing `EMS_PI_CONTROL_COMMAND_V0.1` command schema, and evaluates the global execution policy before planner/deadline selection. The healthy-plan response preserves the current 15-minute planner semantics with additive `executionMode=PLANNER`, `planner.valid=true`. A failed/missing/stale dynamic plan **does not** make the entire command unavailable when the Pi deadline contract is independently valid, active, `TRACKING`, unexpired and based on fresh Homey Core telemetry. Instead, only in that case Pi returns a bounded `executionMode=DEADLINE_ONLY` response (`validUntil <= now + 90s`) with `planner.valid=false` and the explicit planner error.

The fallback contains no planner PV targets: EV PV/realtime disabled (deadline guard only); WW `HOLD` (`target_on=null`, physical WW actuator makes no write); Quooker `OFF`; battery 0 W. Homey PI Bridge validates the isolated command before producing a canonical `EM2_Power_Intent`; for eligible urgent deadlines it requests 3P charging at the Pi-owned bounded `maxA`. The EV Adapter, Gate and sole EV Actuator retain existing safety, revision, connectivity, 3P and freshness gates. No extra Homey publisher, second authority, or direct Pi physical device writer is introduced. Without a valid deadline, or when global execution authority/contract checks fail, the command remains fail-closed.

The prepared `GET /health` projection reports control availability **separately** from planner readiness: `control_endpoint_status=ready` together with `control_execution_mode=DEADLINE_ONLY`, `control_planner_status=degraded`, and `control_planner_reason=PLAN_STALE` is intentional. These are additive fields and must not be interpreted as a healthy PV planner. `control_deadline_active` and `control_deadline_valid` provide explicit deadline evidence.

**LIVE since 2026-10-09 after the 12:00 EV deadline.** PR #212 was merged as `7c3eb3121ad04f5380e906a812364080954adbe7`. Pi API source was deployed with runtime backup `/home/jeroen/ems/backup/runtime-20261009-122100`; `ems-status-api.service` was restarted and verified active. Production `/health` reported `control_endpoint_status=ready`, `control_execution_mode=PLANNER`, `control_planner_status=ready`, and `/control/current` reported `status=READY`, `planner.valid=true`, `deadline.active=false`. The stable Homey v1.5.9 Bridge Flow ID `8bf53fdb-76f4-47db-8ccb-773ac515f06e` was then updated in place; the live script was read back byte-identical to merged GitHub main, `enabled=true`, `broken=false`. Its non-script cards were preserved, and the EV Adapter, Gate, and sole Actuator remain unchanged. Easee readback after cutover showed paused, 0 A, 0 W. Rollback source is the previous GitHub script at `a378702fa404df6732a5f0490d37e88656db1edf`. The 14 Python contract tests, 5 HomeyScript simulations, and architecture gate passed on Pi. A real planner-down urgent deadline has not yet been encountered live; this exact scenario remains backed by offline simulation.


## 6. Current state ingest and history endpoint

The Pi exposes `POST /state/energy` for authenticated Homey→Pi state ingestion. Missing/incorrect authentication, malformed state, stale state, replayed state and non-approved schema versions fail closed for current-state acceptance. Exact schema-version compatibility is owned here rather than in the transport layer; the current approved set is `{2.12, 2.13}`. Operational history insertion is idempotent; a local history-archive failure must not invalidate otherwise fresh accepted live state.

Legacy Homey Insights/day-history polling may remain only as explicit backfill/diagnostic tooling and must not run as an automatic production history transport.

For Energiehistorie V2, Homey Core schema 2.13 cumulative counters are archived as first-class observations in the same canonical `measurements` table: P1 `energy_import_kwh` / `energy_export_kwh` and per-inverter `energy_produced_kwh` for SolarEdge, GoodWe 4200 and GoodWe 2000. Period energy is derived from validated non-negative counter deltas; counter resets/replacements/rollovers must be surfaced as discontinuities rather than negative energy. Household consumption is derived as `grid import + PV production - grid export`. The three PV counters remain separate through the history contract so Frontend V2 can provide PV hover/detail per inverter as well as aggregate PV. Realtime control continues to use P1/inverter power and freshness; cumulative counters do not become a realtime control input.

Derived household history is owned by `services/pi/history/build_house_energy_history.py`. It creates `house_energy_intervals` from consecutive complete five-counter snapshots. The derived table is rebuilt transactionally from canonical cumulative measurements on each builder run, so obsolete rows from superseded derivation semantics cannot persist. Positive source samples less than one second after the current baseline are coalesced rather than misclassified as non-forward time: the earlier baseline is retained and any cumulative counter delta is preserved into the next representable interval. `NON_FORWARD_TIME` is reserved for genuinely non-increasing source time. Each interval retains P1 import/export and all three PV deltas separately, plus aggregate PV and `house_kwh = import_kwh + pv_total_kwh - export_kwh`. A counter decrease is stored as a discontinuity with null energy values, never as negative energy. Gap classification is source-resolution-aware: normal coarse backfill intervals are not mislabeled as missing data, while intervals materially larger than their source resolution remain numerically derivable but are explicitly quality-marked `gap`. Counter decreases larger than the defined floating-point tolerance remain discontinuities; insignificant counter rounding noise is not treated as a reset. Presentation/aggregation must surface reduced coverage rather than silently treating it as complete.

Historical cumulative counters may be seeded only through the explicit maintenance importer `tools/maintenance/homey/import_energy_counter_backfill.py`. The importer consumes a captured Homey Insights export; it has no Homey connection, service or timer and therefore does not create a production polling path. Imported observations are marked `quality=backfill` with their source resolution. Normal ongoing history remains exclusively push-fed through Homey Core -> Pi ingress.

Derived operational history is rebuilt locally from canonical `measurements` and is deliberately independent from live state ingest and control. `services/pi/history/build_15m_history.py` owns deterministic raw-to-quarter-hour aggregation into `measurements_15m`; `services/pi/history/build_daily_energy_history.py` owns raw-to-daily boiler energy aggregation into `daily_energy_history`. For power metrics, `source_resolution_seconds` is a maximum validity horizon, not an energy-duration multiplier for every stored row: quarter-hour energy is integrated over the actual elapsed interval to the next source sample, capped by that validity horizon and split at quarter-hour boundaries. Power-slot completeness is therefore based on covered seconds rather than raw sample count; a source gap is never filled beyond the declared validity horizon. `measurements_15m` remains a fully derived projection and is rebuilt transactionally so values created under superseded aggregation semantics cannot survive. Production scheduling is owned by independent `ems-history-15m.timer` and `ems-history-daily.timer` units. `ems-history-15m.service` runs both the canonical 15-minute aggregation and `build_house_energy_history.py` at :02, :17, :32 and :47 each hour, so newly push-archived cumulative counters are continuously projected into `house_energy_intervals` without Homey polling or a second raw-history writer. Failure of either derived-history builder must remain observable but must not block Homey→Pi state ingest, planning, `/control/current` or Homey execution. These builders must not poll Homey or create an alternative raw-history writer. Runtime validation on 2026-09-19 at 23:02 CEST confirmed the timer-triggered production run completed both builders successfully and advanced canonical `house_energy_intervals` automatically to 1068 intervals, with the newest derived interval ending at 23:02 CEST and quality `observed`.

## 7. Tesla production chain

Tesla charging remains split between Pi planning and Homey guarded execution. Opportunity charging uses residual PV subject to executable Easee limits; explicit deadline charging is a hard requirement and may use grid energy when required. Homey may trim within the Pi envelope but must not become a second independent planner. The guarded EV actuator remains the sole automatic physical Easee writer in the production EV chain.

Production runs EV phase writer v0.4.7 on the existing sole-writer Advanced Flow `fea23193-a03f-49dd-9780-7e72ee48747d` as `EM v2 | 60 Actuator | EV Power v0.4.7 ATOMIC-TOKENS [LIVE]`; v0.4.6 remains the confirmed pre-cutover rollback source. The bounded writer preserves the v0.4.x pause → phase command → confirmation/deadtime → temporary circuit-cap → resume/current → circuit-cap-restore sequence for true 1P↔3P transitions, while same-phase current changes remain direct bounded current writes. Electrical phase telemetry is the strongest confirmation when available, with Easee cloud phase observation used as the bounded transition command/readback path. v0.4.4 added the final pause read that avoids false timeout at the edge of the strict polling window; v0.4.5 adds typed Easee-authentication failures plus deduplicated Owner push / Timeline fallback for terminal auth incidents. Auth alerting is observability only and never bypasses fail-closed actuator behavior or creates a second writer.

EV OFF/zero-current reliability fix v0.4.6 (2026-10-11, LIVE after targeted Homey cutover) resides at `apps/homey/control/ev/ev-power-v0.4.6.off-zero-idempotent.js` with standalone Node regression tests at `tests/control/ev/ev-phase-writer-v0.4.6-off-zero.test.mjs`. It retains the v0.4.5 sole-writer/phase/auth fail-closed contracts and makes OFF idempotent using fresh charger target 0 A, offered current <=1 A, measured power <=250 W and charging=false. An already-safe OFF state is not resumed after a previous FAILED status; a positive command remains the only path allowed to resume the session. A timed-out zero-current confirmation gets one final hardware read using unchanged thresholds; true unsuccessful confirmation still uses fail-closed pause/restore and preserves pre-recovery evidence. The existing Homey Flow `fea23193-a03f-49dd-9780-7e72ee48747d` was cut over in place on 2026-10-11: enabled=true, broken=false, four cards, exactly one HomeyScript physical writer, exact v0.4.6 source readback against GitHub main, and all other cards unchanged. Homey was not manually triggered. GitHub PR #232 and main commit `a1300607c8c91643418d0393a0e6c87d93325ebd` passed architecture and security CI. This validates software deployment, not yet the absence of future OFF confirmation timeouts. The v0.4.5 canonical source in legacy `src/homey/actuators/ev-power/` is the confirmed byte-exact rollback baseline; v0.4.6 source is correctly placed under `apps/homey/control/ev/`. The script header's candidate wording records its original staging origin and does not override the verified LIVE source readback. No EV phase/threshold/deadline/planner, Gate or second-writer change is included.

EV deadline lifecycle and derived progress state are Pi-owned; Homey Core continues to push canonical charging telemetry. Since the 2026-10-09 Local Pi EV Deadline Ingress V1.1 cutover, private Invoer V2 POSTs directly through Tailscale and Caddy to the loopback Pi Status API, which validates the PIN, creates a requestId and atomically writes `/home/jeroen/ems/data/tesla-deadline-command.json`. The API immediately invokes the existing derived-state builder under a host-local file lock; the command-file and energy-state `PathChanged=` watches remain supplemental best-effort triggers. The 60-second Pi-local deadline-state watchdog remains the recovery mechanism if immediate derivation fails. The old GitHub deadline-fetch timer/service are retired and cannot overwrite the local command. Reprocessing unchanged telemetry must integrate zero additional charging energy. Derived-state freshness is distinct from canonical Homey telemetry freshness; stale telemetry still fails closed.

The 2026-10-01 GitHub-command fetch delay (approximately four minutes between Worker commit and Pi acceptance) is historical migration evidence, not current production behavior. Local Pi Ingress V1.1 replaced that route on 2026-10-09. The first real local command was accepted into derived state in ~93 ms; Easee charging began ~29 seconds after the server-side request timestamp. Complete per-request Homey Bridge/Gate event correlation and cancellation remain separate acceptance items; these observations do not imply that every deadline is feasible.

### Nu Laden — candidate (GitHub issue #340, not yet deployed)

The private Invoer V2 Tesla panel adds a PIN-authenticated **Nu Laden** / **Stop Nu Laden** command for 3 × 14 A (nominal 9660 W). The existing local Tailscale/Caddy POST route and atomic Pi Tesla command file remain the only user-command ingress. `chargeNow: true`, `active: false`, fixed `maxA: 14`, zero deadline energy and no SOC/deadline distinguish the command from a deadline; it supersedes the prior deadline. A new deadline or explicit stop supersedes the manual request. No client-supplied current or synthetic deadline is permitted. The Tesla's own charge limit and Easee/Equalizer and the existing phase-aware Adapter/Gate/sole physical writer v0.4.7 remain unchanged. The UI displays accepted/derived status separately from physical charging and polls the existing read-only commands resource when a manual request is present.

The existing Pi state builder owns a separate request-scoped `chargeNow` lifecycle in the derived deadline state file; legacy deadline consumers see INACTIVE. The candidate Pi control contract `EMS_PI_EV_CHARGE_NOW_V0.1` requires matching current command and derived request ID, a fresh state/connection sample and fixed current. A terminal DISCONNECTED/CONNECTION_UNVERIFIED/INVALID_COMMAND state cannot re-arm for the same request; a new authenticated command is required. Fresh explicit unplugged state terminates; zero measured watts or a connected pause does not. Missing/stale connection evidence, lost lifecycle state or failed control continuity fail closed. When the Pi planner is unavailable, the isolated CHARGE_NOW_ONLY envelope disables all other targets (WW hold, Quooker OFF, battery zero and PV EV disabled), with the same global authority and freshness checks. Healthy planning keeps other-load targets unchanged. Cached deadline-required slots without current deadline authority cannot restart a superseded deadline.

Candidate Bridge v1.5.10 (`apps/homey/control/ev/pi-dynamic-planner-bridge-v1.5.10.charge-now.js`) consumes the separate contract, interlocks against direct fresh Easee connection telemetry, commands a 3P/14 A intent only, and records the terminal request ID/reason in its persistent intent projection, including through failed control fetches. The existing authenticated EV-evidence archive is additionally read **only to terminate** the matching request, never to authorize or increase charging; this reconciles a Homey-observed unplug between slower Pi Core snapshots. If continuity cannot be established, the manual request terminates safely. No independent physical writer, new runtime transport, permission to exceed load limits or inferred live SOC is introduced. As with all sampled device observations, a disconnect completely unobserved by the charger/telemetry cannot be asserted retrospectively; actual detection and latency are to be checked at commissioning.

Promotion requires the complete architecture/security gate, exact current Pi and Homey readback, rollback backup, compatible Pi API/state/website deployment, then candidate Bridge promotion on the existing stable flow, a controlled connected/disconnected/reconnected test and verification of no unexpected manual resume. V1.5.9 remains the documented live/rollback source until exact runtime promotion is verified; this candidate is not a production status claim.

## 8. Warm-water production chain

WW comfort remains a hard constraint above optimization. The Pi schedules remaining required heating before the comfort deadline and prefers useful PV periods. Homey translates the Power Intent through the WW adapter/gate chain; the guarded Warm Water Actuator remains the physical boiler writer. Source mode, kill switch, freshness and current device state are checked before writes.

Electrical WW flex is now hard-gated by canonical runtime source `energy-state-v2.json -> hot_water.mode`: `true = BOILER` permits electrical WW planning, while `false = CV` and missing/ambiguous source state fail closed to zero electrical WW allocation. When source is CV or UNKNOWN, the Pi WW plan retains forecast demand only as observability but sets electrical required/allocated energy to zero and all WW plan slots to `0 W`. WW therefore cannot reserve PV or compete with EV/heating-preheat unless the active source is explicitly BOILER.

The Pi WW Seasonal Source Advisor is read-only and manual-switch-only. It runs daily at 00:05 Europe/Amsterdam against canonical Pi-local history, so the just-completed local calendar day is immediately eligible for `completeDaysOnly` analysis. It has no dependency on the retired `ems-day-history.service` or other Homey Insights polling; source-switch advice requires the configured multi-day confirmation before notification and never performs a physical source switch. Confirmation is counted once per unique analysis `asOfDate`; reruns, restarts and persistent-timer catch-up executions for the same analysis day are idempotent and must not advance the confirmation streak. On 2026-09-18 the manual BOILER→CV change was validated end-to-end: Homey `WW_Boilermodus=false` resolved to Pi `currentMode=CV`, the advisor retained `KEEP_CURRENT` because CV was economically preferable, and the prior switch-to-CV confirmation streak reset to 0 without any automatic source write.

### 8.1 Quooker flex — LIVE

Quooker is geïntegreerd als eenvoudige flexload zonder thermisch state-model. De Pi blijft planner-owner en publiceert per current slot een `targets.quooker` envelope via `/control/current`: op werkdagen `OPPORTUNITY` vóór 17:00, `FORCED_ON` van 17:00–18:00 en daarna `OFF`; in het weekend `OPPORTUNITY` vóór 13:00, `FORCED_ON` van 13:00–14:00 en daarna `OFF`. Het gemodelleerde momentane verwarmingsvermogen blijft 1580 W.

Historische P1-analyse over fysieke legacy-inschakelmomenten van 6–30 september 2026 kalibreert de normale Quooker-opwarming op ongeveer **0,25 kWh**. De planner behandelt dit daarom als een dagelijks energy-budget van `0.25 kWh`, niet als 1580 W gedurende het volledige forced uur. Met kwartierslots wordt exact één forced-slot als `1000 W` gemiddeld planvermogen gereserveerd (= 0,25 kWh); de overige forced-slots reserveren geen extra Quooker-energie. De 1580 W blijft uitsluitend de momentane heating/headroom-parameter. Dit komt overeen met circa 9,5 minuut verwarmen bij 1580 W. De Homey realtime opportunity- en forced-on envelope blijft ongewijzigd.

Homey vertaalt dit envelope via de actieve PI bridge naar `EM2_Power_Intent.targets.quooker`. `EM v2 | 60 Adapter | Quooker Power v0.1 SHADOW` gebruikt binnen `OPPORTUNITY` de bestaande `EM2_P1_Rolling` 120-secondenmeting: start bij `avgGridW <= -1250 W` en behoud ON totdat `avgGridW >= +600 W`. Het resultaat wordt gepubliceerd als `EM2_Control_Quooker`.

Voor retrospectieve shadowvalidatie publiceert de adapter numerieke Insights-signalen `EM2_Quooker_Shadow_AvgGridW`, `EM2_Quooker_Shadow_Mode_Code` (`0=OFF`, `1=OPPORTUNITY`, `2=FORCED_ON`) en `EM2_Quooker_Shadow_Target_Code` (`0=OFF`, `1=ON`). `Mode_Code` volgt de effectieve fail-closed gevalideerde mode, niet de ruwe Pi-mode. De bestaande boolean `EM2_Quooker_Shadow_Target_On` blijft beschikbaar voor actuele Logic-status, maar historische analyse gebruikt de numerieke target-code.

`EM v2 | 60 Actuator | Quooker v0.2 LIVE` (stabiele Flow ID `2d0ca017-0d35-4071-bd06-87742032c399`) is sinds 2 oktober 2026 de sole physical writer voor het Homey-device `Cooker` (device ID `42992d14-c4e4-43fc-aaf0-29a73a8e2eb9`). De actuator consumeert `EM2_Control_Quooker`, schrijft idempotent alleen bij een stateverschil en failt closed naar OFF bij ongeldig of stale control. De drie legacy tijdflows `Waterkoker weekend Aan`, `Waterkoker doordeweeks Aan` en `Waterkoker Uit` zijn in dezelfde cutover disabled en blijven uitsluitend rollback-evidence; zij mogen niet naast de LIVE-actuator actief zijn.

Quooker-vermogensobservatie wordt sinds 3 oktober 2026 geleverd door `EM v2 | 01 Quooker Detector | v0.5 LIVE OBSERVE-ONLY` (Flow ID `939a347f-0b19-4c3d-98d3-77faa01fce0b`). Deze detector verandert geen Quooker-control of planner-ownership. Cooker `onoff` blijft autoritatief voor OFF/ON; HEATING vereist een korte geïsoleerde L3-stap (start 1300..1900 W) terwijl L1/L2 binnen de side-phase guard blijven. Een EV-achtige driefasenstap wordt daardoor afgewezen. HEATING heeft daarnaast een harde 90-seconden fail-safe. De flow gebruikt geen brede `getVariables()`/`getDevices()` collection reads en verricht geen fysieke device writes. De voormalige v0.4 detector (Flow ID `e291cf14-0b92-4cef-ae8b-a699692b6c9a`) is disabled rollback; maximaal één detectorversie mag enabled zijn.

De read-only Quooker-evidenceketen naar de Pi is sinds 4 oktober 2026 LIVE-actuator-aware. `quooker_control_events` bewaart actuator-schema en -mode plus de v0.2-velden `actualOnBefore`, `actualOnAfter`, `physicalWritePerformed` en `writeError`; historische v0.1-SHADOW-velden blijven compatibel. De AI-analyse gebruikt actuator `mode` als autoriteit: een SHADOW target/would-write is geen device-write, terwijl `mode=LIVE` met `physicalWritePerformed=true` direct bewijs is van een door Homey uitgevoerde Cooker-write. Voor reeds vóór deze schemafix gearchiveerde v0.2-events mag uitsluitend het bewaarde raw evidence JSON als fallback worden gebruikt; detector-HEATING alleen bewijst verwarming, niet de fysieke control-write.

## 9. Live cutover validation

The controlled 2026-09-12 cutover validated Pi→Homey→Tesla and Pi→Homey→boiler end-to-end. The Homey→Pi state direction was validated in production on 2026-09-13 using genuinely fresh Homey Core state. Synthetic freshness must not be used as production evidence.

The 2026-09-14 history incident demonstrated that a separate Homey Insights pull chain is unsuitable as the production history transport; accepted Homey state pushes are archived locally instead.

Heating Preheat V0.3 remains shadow-only. This release additionally defines deployable Heating Preheat Progression V0.4 SHADOW downstream of V0.3 and Flex Priority Shadow V0.1. V0.4 transition metadata is event-based: when progression state/target/reach/completion is unchanged, `lastTransition` and `lastTransitionAt` are preserved rather than refreshed every minute. V0.4 now persists two bounded 48-hour histories per scoped room in the same local artifact: `opportunityHistory` retains every observed Honeywell-UP preheat window (open/close timestamps and future Honeywell target) even if no grant occurs, while `stepHistory` retains closed shadow-target intervals and their outcomes/reasons. The current active shadow step remains represented by the existing active-step fields until it closes. These are read-only analysis records for Frontend V2; historical opportunity or intent intervals must not be reconstructed heuristically in the browser. The first opportunity-history deployment may idempotently seed only the preceding 48 hours from the canonical Honeywell weekly schedule via the versioned deploy migration, after which V0.4 retains windows prospectively. Neither history nor the bootstrap migration creates a second planner/control path. V0.4 persists only hypothetical active <=0.5 C steps in `/home/jeroen/ems/data/heating-preheat-progression-shadow-v0.4.json`, advances only after measured room-temperature proof, requires a fresh/consistent central planner grant for start and advancement, and synchronizes subsequent advancement across selected grouped rooms. Loss of grant or a safety guard can hold/block progression, but LIVE rollback behavior is deliberately undefined in shadow. No Honeywell, Homey, Quatt, CV, Power Intent or other physical control is introduced, so no heating-control cutover is claimed. Runtime commissioning of the V0.4 timer remains required before the layer is treated as validated production observability.

The 2026-09-17 energy-state website incident was isolated to the GitHub observability publication path: canonical local Pi state remained fresh while `docs/data/energy-state-v2.json` stopped updating after 2026-09-14 20:03 local time. Restoring this publisher must not restore the retired Pi→Homey control-push timer.

## 10. Failure behavior

If Homey Core publication stops, local Pi state ages and planner freshness checks eventually fail closed. Freshness limits must not be relaxed merely to keep planning alive. History-only failures are observable but must not turn fresh live state or a valid planner output into a control-path outage.

If the Pi plan or `/control/current` becomes stale or invalid, the Homey PI bridge must reject production readiness and downstream adapter/gate/actuator logic remains fail closed. Loss of GitHub availability must not interrupt the live Homey↔Pi runtime transport.

Failure of `ems-energy-state-publication.service` affects website observability only. It must be visible as stale publication data but must not be treated as a runtime/control outage.

## 11. Runtime / repository discipline

Deployment pattern: **inspect → minimal change → update architecture → architecture gate → deploy → validate → monitor**.

GitHub `main` remains authoritative. Production `deploy/systemd/` must contain only units valid for the intended runtime architecture. New/touched code follows **touch it, place it correctly**.

Canonical heating placement is now:

```text
services/pi/integrations/honeywell/   # vendor schedule/state acquisition
services/pi/integrations/quatt/       # Quatt telemetry acquisition
services/pi/state/heating/             # canonical Heating Room Model / future thermal state learning
services/pi/planner/heating/           # READ_ONLY/SHADOW preheat candidate construction
```

Canonical warm-water planner placement is now:

```text
services/pi/planner/warm-water/        # WW planning + Seasonal Source Advisor
```

The production runtime path remains `/home/jeroen/ems/runtime/planner/warm-water/`. Repository placement and runtime placement are deliberately decoupled: deployment maps the target-structure source to this stable runtime path, and drift/integrity validation checks that mapping. The WW migration therefore changes repository ownership without changing systemd execution paths or runtime control ownership.

Canonical PV Forecast V2 source lives under `services/pi/forecast/` and is deployed explicitly to the stable runtime subtree `/home/jeroen/ems/runtime/forecast/`. The generic `src/pi/ems-runtime` rsync must exclude this target-managed subtree; deployment and drift validation independently map and compare the complete forecast source so `ems-pv-forecast-v2-shadow.service` cannot reference a file that deployment has deleted. This mapping closes the 2026-09-26 stale-planner incident in which the timer remained active but forecast generation failed after a Pi deployment removed `/home/jeroen/ems/runtime/forecast/pv/build_pv_forecast_v2.py`; the last valid forecast consequently remained at 19:49 CEST until the missing runtime source was diagnosed.

The former GitHub website energy-state publisher has been removed. `services/pi/integrations/github/` remains only for the separate authenticated command-transfer integration; it must not regain an energy-state publication role.

The target Frontend V2 operational-data boundary is the dedicated read-only EMS Web Data API under `services/pi/api/web-data/`. It is separate in responsibility and failure behaviour from the existing runtime/control status API. The Web Data API is presentation transport only: it has no EMS policy, optimizer, Homey/device write or actuator path. The initial resource is WW Seasonal Advice; the same boundary is intended to serve later Live, Planner, History and observability resources through explicitly versioned allowlisted contracts.

The Web Data API security baseline is mandatory and canonical in `docs/architecture/web-data-api-security.md`. The origin is private and binds locally by default. Frontend V2 is now explicitly targeted as a private Pi-hosted website: local browser access is limited to the trusted home LAN and remote access to authorized devices/users through the Tailscale tailnet. No router port-forward, public internet ingress, Tailscale Funnel or Cloudflare/public tunnel is part of the current target architecture. The preferred final browser/API path is same-origin through the Pi private web ingress while the API remains localhost-scoped. GitHub Pages is transitional during migration, not the target V2 runtime host. User command/write interfaces remain separate. Creating this foundation does not disable any existing GitHub runtime publication or change the live Homey↔Pi control path.

The canonical Pi deploy/drift boundary explicitly manages `services/pi/api/web-data/` as `/home/jeroen/ems/runtime/web-data-api`; generic runtime rsync excludes that target-managed directory so deployment cannot delete the Web Data API working directory. Drift validation compares this runtime subtree against its canonical source. The history database is opened by the read-only Web Data API with SQLite URI `mode=ro` (without `immutable=1`). The live `ems-history.sqlite` uses WAL, so immutable reads can miss newly committed schema/data in WAL and cause PV & Flex HTTP 503 errors. `mode=ro` preserves the SQL read-only boundary while allowing current WAL-backed history, including separate P1/PV quality columns, to be read. The API remains presentation-only and has no actuator or planner write authority.

History V2 is repository-defined on the same read-only boundary through `GET /web/history/day/YYYY-MM-DD`, `/week/YYYY-MM-DD`, `/month/YYYY-MM` and `/year/YYYY` using schema `EMS_WEB_HISTORY_V1`. These resources query only canonical `house_energy_intervals`, use Europe/Amsterdam calendar boundaries, expose house/PV/import/export plus all three inverter contributions, and explicitly report coverage, gaps and discontinuities. Day series are hourly, week/month series daily and year series monthly; coarse source intervals are apportioned across presentation buckets without changing canonical stored history. Query strings remain forbidden and this resource has no control/write responsibility.

**Daily PV self-use in Evaluatie (implementation prepared 2026-10-12; deploy validation pending).** The existing `GET /web/analysis/pv-flex/day/YYYY-MM-DD` response now projects a daily PV self-consumption fraction from the canonical `house_energy_intervals`: cumulative PV production minus P1 net export, divided by cumulative PV production. The added `summary.pvSelfConsumptionRate` and `summary.pvSelfConsumedKWh` are final only for a completed Europe/Amsterdam day with at least 95% *simultaneous* P1/PV coverage and physically consistent nonzero PV energy. `summary.provisionalPvSelfConsumptionRate` and `summary.provisionalPvSelfConsumedKWh` are separately named in-progress, elapsed-time-qualified values; partial/inconsistent data and zero PV fail closed to null with `quality.pvSelfUseStatus` and `quality.pvSelfUsePairedCoverage`. The `PV ZELF GEBRUIKT` percentage and daily conclusion are shown by `frontend/pv-flex/` without depending on historical planner slots or per-quarter clamping. The conclusion describes **observed PV self-consumption only**, not a constrained optimality verdict, EV missed opportunity or causal device allocation. Existing planner evidence and EV/WW/Quooker/Heating SHADOW representation are unchanged; there is no new route, Homey polling, publication, physical-write path, realtime planner control or authorization boundary. The 2026-10-11 acceptance case is 19.488001 kWh PV, 4.677998 kWh P1 export, 14.810003 kWh direct self-use and **76.0%**. CI runs isolated no-device regression and UI interaction tests.

PV & Flex V2 uses the same read-only Web Data API boundary through `GET /web/analysis/pv-flex/day/YYYY-MM-DD`. Historical household-energy intervals accept canonical `observed` and `held` quality: a `held` cumulative-counter endpoint may still preserve a valid energy delta and is therefore not discarded as a discontinuity. `coverage=0` remains missing evidence and the frontend must not present it as a physical zero. Actual Tesla and boiler device power comes from canonical `measurements_15m`; the canonical aggregation quality values for these device rows are `complete` and `partial`, and both are valid presentation evidence. Persisted Heating Preheat V0.4 `opportunityHistory` and `stepHistory`, plus the explicitly recorded current active-step interval, are projected presentation-only onto the same 15-minute PV & Flex timeline. Historical Heating opportunity or intent is never reconstructed from a current snapshot. This resource remains observability-only and does not change P1 realtime authority, planner ownership or any Homey/device write path.

Runtime validation on 2026-09-19 confirmed the initial Web Data API service on Pi localhost `127.0.0.1:3200`: the WW Seasonal Advice resource returned the canonical advisor projection, unsupported POST returned HTTP 405, and no LAN/public listener was introduced. The systemd unit intentionally contains no repository-relative `Documentation=` directive; canonical documentation remains repository-owned rather than encoded as an invalid systemd URL.

Private Pi-hosted frontend is the production EMS website. The first runtime attempt proved the same-origin `/web/*` reverse proxy but also exposed two deployment-boundary defects: a site address alone still produced a wildcard `*:80` listener, and the packaged Caddy service could not serve the webroot below `/home/jeroen`. Caddy was stopped immediately. The corrected repository definition now uses an explicit `bind 192.168.1.42` and stages static V2 files read-only under `/var/www/ems-frontend-v2`; the Web Data API remains `127.0.0.1:3200`. The reserved Wi-Fi address `192.168.1.45`, Docker interfaces and wildcard listeners remain excluded. Remote browser access is to be added separately through Tailscale without Funnel. Deployment source is `deploy/caddy/ems-frontend-v2.Caddyfile`; staging helper is `deploy/install/install_private_frontend_v2.sh`. The Debian Caddy 2.6.2 package does not provide the optional `caddy.logging.writers.journal` module; the private ingress therefore uses Caddy/systemd standard service logging rather than an explicit Caddy `output journal` writer.

Live runtime-data cutover is complete through `GET /web/state/current` (schema `EMS_WEB_STATE_CURRENT_V1`). The endpoint is an explicit allowlisted projection of canonical Pi `/home/jeroen/ems/data/energy-state-v2.json`; the production Live frontend reads this same-origin resource and has no GitHub runtime-data fallback. Runtime validation proved fresh state through both the localhost Web Data API and Caddy. The former GitHub energy-state publication path has now been fully removed from repository and deployment definitions.

Live V2 PV observability was extended and runtime-validated on 2026-09-19 without changing control ownership. `GET /web/state/current` now allowlists the canonical aggregate PV value, SolarEdge / GoodWe 4200 / GoodWe 2000 power observations, and their existing per-source freshness/age metadata. P1 remains authoritative for realtime grid import/export and flex control; inverter staleness or P1/PV source skew may suppress derived House/Other reconstruction but does not invalidate a fresh P1 measurement. The frontend uses these fields only for read-only PV source detail/freshness presentation and does not poll inverter devices or implement control policy.

Private V2 browser validation established that Web Data API resources reject query strings by design. Frontend read adapters use the stable same-origin resource URL together with `cache: "no-store"`; cache-busting query parameters are forbidden because they convert an otherwise valid resource read into HTTP 400. This preserves the fail-closed API contract without weakening it.

Invoer V2 reads operational state from the private `GET /web/state/current` boundary. `GET /web/commands/current` projects the Tesla command from the canonical Pi runtime file and the separate EMS settings command from the existing GitHub-backed settings artifact. The Web Data API stays read-only; the Tesla command writer is the authenticated Pi Status API through the Tailscale-only `POST /web/commands/tesla` route. The current canonical energy-state has no `contract` runtime section, so Invoer MUST NOT invent `contract.mode`. The website shows the exact accepted command and disables `Opslaan` unless values change. The legacy `tesla-control-config.json` deployment asset can be retired only after verifying all remaining uses; it is not the active Tesla command endpoint.

The touched legacy `src/pi/ems-runtime/thermal/` subsystem is removed in this release. Its Quatt collector moves to the canonical integration boundary and its duplicate thermal observer is retired. The active general planner remains temporarily in `src/pi/ems-runtime/planner/` because moving that production path is a separate high-risk migration and is explicitly outside this release.


### EV phase writer failed-transition recovery

The 2026-09-27 live EV incident established that planner/P1/Bridge/Adapter/Gate
were healthy while the sole Homey EV actuator remained fail-closed because a
temporary 6 A dynamic circuit cap from an interrupted phase/start transition had
not been restored. The v0.4.2 recovery path could clear its captured
`originalCircuitA` before physical circuit-limit restoration was confirmed,
leaving a later positive 1P command blocked by
`CIRCUIT_LIMIT_BELOW_REQUEST`.

The repository correction is writer v0.4.3. Failed transitions retain the
captured pre-transition circuit limit, restore it through the existing sole
Homey actuator path while the session is safely paused, confirm readback, and
only then return to STABLE. If a legacy/orphaned state has already lost the
captured baseline, runtime remains fail-closed and does not guess a value. The
guarded v0.4.3 upgrade helper can deploy in that diagnosed paused/zero-load
state; restoring the independently proven pre-transition baseline remains an
explicit operator recovery step.

This change does not alter Pi planner authority, realtime P1 authority, phase
thresholds, Adapter/Gate semantics, deadline policy, or the single-writer
boundary. The guarded v0.4.3 upgrade and the one-time recovery of the proven
20 A pre-transition baseline were completed and physically validated on
2026-09-27.


### EV bounded phase-transition execution

A natural 1P→3P opportunity on 2026-09-27 proved that the phase selector and
hysteresis were correct but that v0.4.3 continuation was not reliable. The
writer physically paused Easee and persisted `PAUSING`, but its call to
self-trigger the same Advanced Flow did not reliably produce the next actuator
invocation. Manual/external triggers advanced the writer immediately. During the
pause, changing PV caused the requested mode/current to move again, extending
the pause unnecessarily.

Repository v0.4.4 removes inter-stage self-retrigger. A phase change is executed
as one bounded HomeyScript transaction with explicit readback timeouts:
pause/confirm, phase command/confirm, 5 s deadtime, temporary circuit cap,
resume, current application, Easee command acceptance, and restoration of the
captured circuit baseline. The writer re-reads the existing
Bridge/Adapter/Gate command while safely paused so a changed PV command can be
absorbed before resume. A short RUNNING lock prevents concurrent Gate-triggered
executions from becoming a second writer.

No planner ownership, P1 authority, phase thresholds, deadline semantics,
Adapter/Gate contract, Easee physical-phase ownership, or single-writer boundary
changes. The first v0.4.4 deployment attempt rolled back automatically because
HomeyScript has no `setTimeout`; the bounded source now uses the native global
`await wait(ms)` primitive and the upgrader rejects unsupported timer usage.
A second guarded v0.4.4 attempt then showed that the deployment helper had accumulated runtime-policy checks that were not deployment safety requirements. The v0.4.4 deploy guard is now deliberately minimal: it refuses replacement only while the sole writer has an active `RUNNING` bounded transition or while the Easee circuit target is within the temporary EV transition-cap range (6..16 A). A circuit target above 16 A proves that no temporary transition cap is active without hard-coding the household baseline. Charging state, pause state, phase alignment, PV export, current target and a timed quiescence window are not deployment prerequisites. The helper verifies the exact installed HomeyScript source, triggers it once, and rolls back only on source/deployment validation failure; a runtime actuator `FAILED` result remains a runtime diagnosis and does not revert a successfully installed source. Production EV writer is v0.4.4. Opportunistic charging is explicitly an offer contract: EMS exposes phase/current/session availability through Easee; Tesla consumption is not controlled by EMS and is not a success condition. Zero Tesla draw is healthy and must not create a timeout, retry or fail-closed event.

Live 3P→1P validation on 2026-09-27 exposed a separate false pause-timeout boundary: the native Easee pause command completed physically, but Homey only exposed the final `plugged_in_paused / 0 A / 0 W` state at the edge of the existing 6 s bounded polling window. The writer therefore recorded `PAUSE_CONFIRM_TIMEOUT` even though the required safe paused state was already present immediately afterwards. v0.4.4 keeps the 6 s bounded polling window unchanged, then performs exactly one final hardware read before declaring that timeout. If that read satisfies the existing strict paused predicate, the transaction continues; otherwise fail-closed behavior is unchanged. This does not extend the polling loop, weaken pause criteria, alter the 5 s phase deadtime, or change planner/P1/phase authority.


## 12. Battery boundary

**Commissioned hardware (14 November 2026):** 1 x AlphaESS VitaPower 3600 AC — 8 kWh (Master + VitaMate 4000) with AlphaESS P1 Meter, replacing the earlier Victron/DESS battery-optimizer assumption. AlphaESS autonomously charges on PV surplus, discharges on grid demand and owns **all realtime battery control, BMS and safety**. The 3600 W authorization has been completed. HomeWizard P1 remains the canonical household net-metering authority. Victron Cerbo GX / VM-3P75CT independently monitor the *shared shed feeder* and do not isolate battery power. Homey is not a competing battery planner/writer.

**Read-only Pi interface candidate (source only):** services/pi/integrations/alphaess/collect_readonly.py, schema EMS_PI_ALPHAESS_MODBUS_READONLY_V0.1. Physical Ethernet via U6 Lite wireless mesh was proven; local Modbus TCP on the private LAN accepts unit 85 on port 502. On 14 November read-only register values matched the Energy Life app: SOC 61.2%, 2 modules, 8.0 kWh nominal, SOH reported 100%; inverter AC +798 W was consistent with approximately 800 W in the app two minutes later. DC battery power was +862 W. Cumulative discharge increased from 38.7 to 39.2 kWh. The grid-charge counter's semantics are **not validated** (reported 49.3 kWh versus total charge 44.4 kWh); it must never be treated as validated energy accounting. Live battery usable AC capacity and charging-direction AC sign are not yet measured/validated.

The implementation uses only Modbus **FC03 reads**, two blocks per TCP session and no control API. Missing/invalid data stay UNKNOWN, never 0. It is a **manually invoked READ_ONLY_SHADOW candidate**, not yet deployed as a production runtime service, timer, publisher, Homey flow, planner input or battery writer. A manually specified opt-in archive path may write only isolated AlphaESS evidence to the existing private Pi ems-history.sqlite; no production history cutover has been approved. The earlier proposed EMS_ALPHAESS_BATTERY_STATE_V0.1 remains an unimplemented candidate contract; do not confuse it with the concrete read-only observation schema.

**V0.2 historical observation candidate, not yet deployed to the Pi:** the existing FC03 read-only collector can write eight source-isolated metrics (SOC, module count, capacity, SOH, DC/AC watts and two cumulative counters) to the existing ems-history.sqlite using the canonical (ts_utc, device_id, metric_id) uniqueness contract. The ambiguous grid-charge counter remains excluded. A manually invoked archive defaults to 60-second validity; the installed one-shot service uses a 300-second maximum validity matching an optional five-minute timer. Failed SQLite archiving exits nonzero rather than reporting a false success. The generic 15-minute history builder can independently project these source-isolated power metrics, but no control or household accounting is promoted. Dedicated AlphaESS source↔runtime mapping and drift comparison are defined in the existing deploy scripts; the AlphaESS-only installer backs up and copies only the new integration and two systemd units. The timer remains **disabled unless explicitly enabled after live archival verification** and the service requires private host-local /etc/ems/alphaess-readonly.env. No Pi runtime or timer has yet been installed or enabled by this source change. The existing minimum SOC is confirmed at 10%, and stays AlphaESS-owned. AlphaESS remains autonomous on communication failure. Current import + PV - export household energy accounting is not battery-adjusted; new battery evidence is **eligibleForControl=false**, **eligibleForHouseBalance=false** until separately validated. The reserved targets.battery.target_W is NOT a physical command. Any future bounded strategic-write interface requires separate documented approval, single-writer gate, freshness, per-phase 3x25 A, Tesla/WW priorities, rollback and autonomous fail-safe.

**Live V0.4 bidirectional compact dashboard — source candidate, NOT Pi-deployed:** See docs/architecture/ems-live-v0-4-layout.md. The read-only Live frontend reflows four operational sections into a desktop 2x2 single-screen dashboard: independent PV/P1 direction and quality flow, AlphaESS telemetry, appliance status and canonical signed P1 phases. P1 is the only import/export authority, battery direction remains neutral and unverified, and the old PV + signed P1 house derivation is deliberately NOT rendered as household consumption while battery AC accounting is unvalidated. House/Other display null, not invented zeros or battery-corrected totals. Existing Web Data API resources, planner, history, Homey and all AlphaESS physical controls remain unchanged. A dedicated frontend-only installer defaults to preflight and requires explicit --apply, per-file drift gate and backup; CI contract is mandatory. Visual no-scroll acceptance still requires a real Safari viewport test after deployment.

**V0.3 EMS Live read-only battery panel — Pi-deployed and endpoint validated on 14 November 2026:** The independent Web Data API resource `/web/live/battery` reads only the last complete eight-field `battery_alphaess` raw observation from `ems-history.sqlite`. It enforces the 300-second source-validity limit independently of P1/PV. Missing, expired, partial or invalid rows return explicit status with null metrics; no stale SOC or battery watts are represented as live. The Live website displays SOC, AC watts, cumulative charged/discharged battery counters, source age and quality in a separate card outside the existing net/PV/house flows. Negative AC wattage is not yet independently confirmed as charging, and counters are not AC grid energy. `/web/state/current`, planning, P1 authority, PV self-use accounting and physical battery command paths are unchanged. Web Data API deployment/drift mapping already exists. Live user validation on 14 November at ~22:18 CET showed ems-web-data-api.service active, 127.0.0.1:3200 listening, /web/state/current HTTP 200, and /web/live/battery status FRESH with 10.8% SOC, -18 W AC, and 218 s source age. A single immediate curl after the prior successful systemd restart initially failed with connection refused: Type=simple service activation is not an HTTP readiness guarantee. The installer now waits a bounded 20 checks for both the pre-existing and battery endpoints, verifies the battery API response schema/status, and refuses to claim PASS or performs a targeted backup rollback if HTTP readiness never occurs. This is a deployment gate only: no new battery or control authority.

### AlphaESS Live V1 extension-tolerant metric projection (18 November 2026)

The Pi's active five-minute read-only collector was observed archiving ten `battery_alphaess` metrics per fresh timestamp, including the two cell-temperature fields introduced on 16 November; the existing eight core metrics had 988 observations each, with 406 observations per temperature metric. On 18 November the existing `/web/live/battery` endpoint incorrectly returned `PARTIAL` and null measurements despite an 82-second-old, ten-field `observed` sample. Root cause: the Live API rejected any archived metric outside its fixed eight-field response contract.

The read-only Web Data API now **ignores additional source metrics when projecting the existing eight fields**, while requiring all eight expected fields to be present at the freshest source timestamp with `quality=observed`, finite values, valid ranges and age at most 300 seconds. Duplicate, missing, stale, invalid-quality or implausible required measurements still fail closed; extra archived cell temperatures do not independently become Live response fields. The existing `EMS_WEB_LIVE_BATTERY_V1` schema, P1/PV accounting boundaries, battery autonomy, Homey execution, AlphaESS Modbus collector, polling timer and control eligibility remain unchanged. An existing isolated API regression test covers the ten-field source alongside the pre-existing stale/partial/missing controls.

This GitHub code change **does not deploy to the Pi**. A narrowly scoped, source/runtime-drift-checked Web Data API deployment and HTTP-readiness validation are separately required before claiming the Pi's Live endpoint is fixed. Retain the API's established file path `services/pi/api/web-data/server.py` to avoid breaking its currently deployed and guarded installer mappings; the test remains in `tests/api/` and canonical governance in `docs/architecture/`.

## 13. Known technical debt / next validation

- The hardened planner still contains historical compatibility code in `deadline_requirement()` with local `max_a = 16`; current authority uses runtime `deadline_max_a`.
- WW ownership remains more distributed than EV ownership because Homey still carries substantial realtime WW state/safety policy.
- PV forecast quality remains a follow-up item.
- Planner schema V0.3 does not yet embed Homey `state_revision` / `source_sample_at` in the final decision output.
- Constrained Replay V0.1.1 is runtime validated read-only EV-only analysis. The 2026-10-04 replay produced 6.8958 kWh observed export with 5.1359 kWh constraint-driven, 1.3829 kWh EV-unavoidable, 0.2200 kWh real-missed and 0.0000 kWh insufficient evidence; bounded additional feasible capture was 0.1887 kWh. Bounded AI-evidence integration is the current candidate next step.
- Legacy backfill collectors remain source-only diagnostic/recovery tooling, not production live collectors.
- Honeywell deployment must continue preserving host-local venv, credentials and OAuth cache.
- Heating Thermal Learning still needs fine-grained empirical room-response data. The provisional 180-minute preheat horizon and <=0.5 °C steps must be evaluated in shadow against actual room temperature, Quatt activity, PV-export capture and rebound/reduced heating around the original Honeywell comfort time before any LIVE heating control is considered.
- Woonkamer/eetkamer grouping is planning metadata and must not be treated as proof of a learned thermal coupling coefficient.

## 14. Architecture enforcement

`scripts/ems_architecture_gate.sh` must continue to enforce at least:

- valid fixed-contract invariants and fail-closed behavior;
- same-release update of this canonical document for architecture-sensitive runtime/systemd/deployment changes;
- no second independent planner-generation owner or physical writer;
- no GitHub dependency in the live Homey↔Pi state/control path;
- target-structure placement for touched Pi code;
- the retired GitHub energy-state publication must not be re-enabled as production Live transport or reintroduce the retired Pi→Homey control-push path;
- Honeywell remains baseline/comfort authority;
- canonical room-heating interpretation remains under `services/pi/state/heating/`;
- canonical preheat candidate construction remains under `services/pi/planner/heating/`, READ_ONLY/SHADOW;
- only Honeywell `UP` demand may be advanced; `DOWN`/`NONE` may not be advanced and Honeywell targets may not be exceeded;
- measured room temperature can suppress unnecessary preheat;
- forecast PV-export evaluation and joint flexible-load allocation remain owned by the Dynamic Pi Planner, not a parallel heating PV schema;
- Quatt acquisition belongs under `services/pi/integrations/quatt/` and is observational for Thermal Learning;
- the retired legacy thermal observer must not reappear as a competing thermal state model;
- no automatic production timers for legacy Homey Insights/day-history polling or alternative Pi-side Homey control publishers.

A failed architecture gate is a hard deployment stop and must not be bypassed in normal operation.

The 2026-09-27 opportunity-only EV cutover exposed a stale/invalid Easee access token during a 1P→3P phase command. The v0.4.4 writer added exactly one forced Easee token refresh and one retry on HTTP 401 for the phase-command/phase-observation REST boundary. Live validation on 2026-10-02 then proved that this recovery itself can fail when the separately provisioned Easee refresh session is no longer valid: Pi realtime opportunity, Homey Bridge, EV Adapter and EV Gate were all healthy (`PASS`, 1P request), while the actuator failed closed on `EASEE_HTTP_401` and the Tesla remained paused.

EV writer v0.4.5 makes that boundary explicit. Cloud HTTP failures are operation-qualified (`EASEE_REFRESH_HTTP_*`, `EASEE_PHASE_COMMAND_HTTP_*`, `EASEE_PHASE_COMMAND_RETRY_HTTP_*`, and equivalent observation codes). A recoverable first phase-command HTTP 401 remains silent if the single refresh + retry succeeds. Terminal authentication failures such as refresh 400/401/403, missing/invalid token pair, primary phase 403, or a 401/403 on the post-refresh retry remain fail-closed and additionally emit one deduplicated operational alert for the active incident. Alert delivery is best-effort: push to the Homey Owner is preferred; if push cannot be delivered, a Homey Timeline notification is attempted. Alert delivery never changes Gate authority, never resumes charging, never bypasses `safeAbort`, and contains no token, user ID or other secret material. The remediation is re-running the private Pi commissioning bootstrap `services/pi/commissioning/bootstrap_easee_homey_tokens.py`.


## Constrained Replay -> AI bounded evidence candidate

The current candidate adds `constrainedReplay` to AI V0.4 evidence for EV,
PV/Flex or generic performance questions. The AI service invokes only the
read-only `ems-constrained-replay` command, validates schema
`EMS_PI_CONSTRAINED_REPLAY_V0.1.1`, keeps day totals, and projects at most
12 bounded windows. Explicit/context clock-time questions receive only replay
windows around the selected time. The system prompt forbids model-side
reclassification or inflation of bounded feasible capture. Replay remains
outside planner/Gate/actuator authority.

KISS AI interpretation rule (2026-10-14): actual daily grid import/export
and cost accounting use `performance.energyAccounting.importKWh/exportKWh`
from cumulative P1 counters (subject to P1 coverage); the EV-only replay
keeps deterministic classification and control-reason evidence, but its
power-integrated export, classification kWh and bounded feasible EV-capture kWh
are **estimates**, not meter-accurate daily energy or proven financial savings.
No replay schema/logic, timer, SQLite, realtime planning, Gate, or Homey writes
change.

## EV energy accounting semantics

EV energy evidence distinguishes measured authority from analysis
derivations. `metrics.tesla_kwh` in the day-performance report remains a
`DERIVED_POWER_INTEGRAL` of sampled Tesla power. Combined-flex PV/grid capture
metrics remain `DERIVED_ALLOCATION`. The canonical Homey → Pi state archive now
persists Tesla/Easee `meter_kwh` as cumulative `energy_delivered_kwh` in
`ems-history.sqlite`. `ems-performance` exposes its bounded day-boundary delta
as `evEnergyAccounting.authoritativeChargedEnergy` only when cumulative-meter
coverage is complete enough for that interval; otherwise the authoritative
charged-kWh value remains unavailable rather than falling back to the sampled
power integral. EV PV/grid coverage is exposed separately as
`derivedSourceAllocation` and remains an **Afleiding**, never a directly
metered source-energy fact. This changes evidence/accounting semantics only:
EV planning, Gate, actuator, Homey control and Constrained Replay V0.1.1 are
unchanged.

## Daily EMS performance evaluation V0.1 (deterministic)

The existing `ems-history-daily.service` (00:20 Europe/Amsterdam) now
builds its original daily energy history and then runs
`services/pi/history/daily_performance_evaluation.py` for the **previous
completed local day**. No extra timer or AI-model call is added.
The small report is atomically stored only on the private Pi at
`/home/jeroen/ems/data/daily-performance-evaluation.json`;
a CLI `--no-write-output` mode supports one-off checks without changing files.

It reuses `ems-performance` for authoritative P1 cumulative import/export,
PV energy and paired-coverage checks, and `ems-constrained-replay --no-write-output`
for EV-only deterministic classification and **estimated** kWh opportunities.
P1 cumulative energy is never replaced by replay sampled-power totals.
Poor/missing evidence yields unavailable/null fields, not invented energy.
Missing replay yields a partial report with independently measured P1 totals.
All model/replay figures remain diagnostic; no financial savings are calculated
from them. PV/P1 power-snapshot mismatch is a review flag, not an EMS fault.
No Homey publisher, control writes, new database, AI scheduling, planner or
new execution authority.

### PV & Flex selected-day daily evaluation presentation (2026-10-14)

The PV & Flex Evaluatie page now removes the duplicate six-room
`Voorverwarming` shadow panel (Heating remains on the dedicated Verwarming page)
and presents the compact measured/estimated daily evaluation in its place.
Existing 15-minute planner-versus-actual graph, decision evidence and
Heating opportunity/intent historical chart annotations remain unchanged.

For date navigation the **existing** `ems-history-daily.service` also atomically
appends each completed-day digest to a fixed private Pi JSON archive at
`/home/jeroen/ems/data/daily-performance-archive.json`. The existing
`daily-performance-evaluation.json` latest-day contract is preserved.
A controlled `--archive-only YYYY-MM-DD` backfill mode records an older
completed day without changing the latest-day artifact. The existing
`--no-write-output` remains side-effect-free.

The existing localhost Web Data API reads that **one fixed archive path** and
projects only allowlisted daily fields via
`GET /web/analysis/performance/day/YYYY-MM-DD` for an already-archived,
completed Europe/Amsterdam day. It performs no subprocess invocation,
DB/report calculation, variable filesystem access, device writes, or model
call. Missing historical days are explicitly unavailable; today's day report
remains pending until tomorrow's 00:20 processing. PV & Flex uses its existing
day navigation and displays no stale prior-day values.

2026-10-14 UI consolidation: remove the redundant top five-KPI row and its
duplicate daily PV conclusion. The only completed-day KPI cards are now inside
`Dagrapport`: PV production, **own PV consumed kWh** from
`accounting.pvSelfConsumedKWh`, PV self-consumption percentage, cumulative
P1 import and cumulative P1 export. This presentation-only change retains
the day selector, archived-V1 planner chart, quarterly decision evidence,
the read-only day-report API and the original measurement authorities.
For an unfinished or unavailable day, the final daily cards show unknown
instead of extrapolating incomplete interval measurements.

2026-10-14 presentation simplification: drop the introductory title/subtitle
above the day selector and the entire explanatory / `Beslissing per kwartier`
section below the 15-minute PV/flex graph. Remove the now-dead click-to-select
quarter implementation; hover remains available for a single graph value.
Historical planner/archive data and calculation, the selected day, current
coverage indicator, chart legend, the graph itself and the daily report remain
unchanged and read-only. No Web Data API, DB, timer, control or policy changes.

### Evaluatie provisional daily subtotal (2026-10-14; PR #263, pending Pi deployment)

The selected **current Amsterdam day** shows a **provisional** day subtotal,
computed by the already existing read-only PV/Flex analysis API from persisted
`house_energy_intervals`; no additional polling, timer or policy layer is added.
This in-progress projection (`provisionalDailyReport` on
`GET /web/analysis/pv-flex/day/YYYY-MM-DD`) returns the five existing day
cards from the last **fully closed 15-minute slot** with valid, paired P1/PV
meter evidence, explicitly labeled `Voorlopig · t/m HH:mm`.

Only closed and sufficiently paired intervals are eligible (at least 95%
P1 coverage, PV coverage and paired evidence for each counted interval).
A minimum of two closed quarters and 95% paired coverage from midnight
through that cutoff are required before reporting any subtotal.
The same source window supplies measured P1 import/export and the three
inverter counters; own PV use is derived as PV production minus P1 export.
A physically invalid energy balance does not generate self-use kWh/%.
Missing/unpaired data does not become fabricated zero or a completed day.
The API returns `INSUFFICIENT_EVIDENCE` plus coverage notes when a trustworthy
subtotal cannot be formed.

The completed-day `GET /web/analysis/performance/day/YYYY-MM-DD`, private
archive, 00:20 daily evaluation and P1 energy authority are **unchanged**.
Past-date navigation continues to read that immutable/archive source and
never relabels preliminary evidence as definitive. This is a read-only
presentation addition, not a deploy, and introduces no actuators or Homey
control writes. After review, the normal Pi deploy and targeted API/frontend
regression plus visual proof remain required.

### PV & Flex HTTP 503 diagnostics (2026-10-14)

The read-only `GET /web/analysis/pv-flex/day/YYYY-MM-DD` sometimes
returns HTTP 503 even when a repeat request or the equivalent direct
projection succeeds. The existing HTTP error contract remains unchanged,
but the caught `OSError` / `sqlite3.Error` is now logged with traceback
to the private `ems-web-data-api.service` systemd journal. This enables
diagnosis of the underlying intermittent I/O or SQLite error; no retries,
schema changes, database writes, API disclosures, or control changes are
introduced. Repair requires collecting the concrete failure evidence.

On 2026-10-14 the Pi journal proved `sqlite3.OperationalError: unable to open
database file` at the actual SELECT in `pv_flex_analysis_resource`, while
Historie and Heating temperature history simultaneously returned HTTP 503.
`ems-history.sqlite` is in WAL mode; neither `-wal` nor `-shm` sidecar
was present at the time of inspection. A read-only connection can still need
directory write access for WAL sidecar creation. The canonical
`ems-web-data-api.service` therefore now uses
`ReadWritePaths=/home/jeroen/ems/data` only for the SQLite data directory,
with nested `ReadOnlyPaths` protecting the existing
`ems-history.sqlite` and `planner-history.sqlite` database files in the
API mount namespace. `ProtectSystem=strict`, `ProtectHome=read-only`,
localhost binding, explicit API allowlists and all SQLite `mode=ro` reads
remain. No journal-mode switch, `immutable=1`, new service or device writes.
**Security trade-off:** the read-write directory exception grants filesystem
write access to other files in that directory when Unix permissions allow;
database-file mount protection alone is not full read-only enforcement for
all runtime JSON. Check its scope on Pi before acceptance; review tighter
filesystem isolation separately if needed. Verify API 200 on history, PV/flex
and heating twice under the active sandbox after deployment, and confirm the
service has not started writing state or changing control behavior.

### 2026-10-14 — Live Quooker status is switch + last heat (read-only)

The existing 15-second V0.5 Homey Quooker detector archives transition
evidence to Pi SQLite `quooker_control_events`; the two-minute Core
snapshot may miss short active-heating cycles. The Live Quooker card
therefore reads the **separate** allowlisted
`GET /web/live/quooker` projection from the canonical Web Data API
every 15 seconds; this does not change the Core push cadence,
`/web/state/current`, planner, detector, Homey actuator or history ingest.
The card displays only:
- `Quooker` + `EMS-modus: Opportunistisch/Geforceerd aan/Uit/Onbekend`
  from the latest archived control event (mode is labelled as last-known
  when its latest event is older than 30 minutes);
- `Schakelaar aan/uit`, selected from the most recent *fresh* detector
  event or Core snapshot (maximum 180-second sample age); unknown otherwise;
- `Laatst verwarmd: HH:MM` for today, or date + local time for older
  recorded heating starts.

No dynamic `Verwarming: actief/niet verwarmend` row: that state is
transient and no longer presents a potentially false negative between
Core snapshots. No API, Homey or actuation write is added. When the
Quooker endpoint fails, only its three display fields become unknown,
not the P1/PV/Tesla Live state. This implements the existing
`touch-it-place-it` rule and the private Web Data API architecture.

## Read-only AI analysis layer — V0.4

The Pi exposes an optional read-only EMS AI analysis service for human-facing
diagnosis through Frontend V2. Canonical source is
`services/pi/api/analysis/server.py`; managed runtime is
`/home/jeroen/ems/runtime/analysis-api/`.

This service is **outside the realtime control direction**. It has no Homey,
Easee, Tesla, boiler, Honeywell or other physical-write client and does not call
the Pi control endpoint. Model output is explanatory only and is never converted
into an EMS command.

V0.2 retains the V0.1 performance and 5-minute P1/PV/Tesla-power evidence and
adds two historical EV evidence paths:

1. the existing canonical Homey -> Pi state push now archives EV connected /
   charging state, requested/offered current, measured phase currents, charge
   state, deadline context and EMS manager decision/reason/priority into
   `ems-history.sqlite`;
2. a dedicated control-neutral Homey observability push, sourced from existing
   Power Intent / Adapter / Gate / Actuator Status / Device Health Logic
   contracts, posts to `POST /state/ev-control` and archives
   `ev_control_events` locally.

The Homey EV evidence push is canonical new Homey source under
`apps/homey/observability/ev/`. It uses targeted Logic reads only: no device
reads, Logic writes, device writes or planning decisions. The Pi HTTP route
remains in `services/pi/api/status/server.py`; Homey-specific validation and
archive semantics live under
`services/pi/integrations/homey/ingress/ev_control_ingest.py`. GitHub is not
a runtime evidence transport.

The event archive records Gate result/errors, actuator status/reason, target
current/phase, confirmed phase, transition stage/failure, charge-state/device
health context and whether a physical write was reported. The full normalized
Homey evidence payload is also retained in `raw_json`. The AI reader projects
from that stored payload only the bounded realtime decision context needed for
historical EV diagnosis: Power Intent reason/source plus `phaseReason`,
`currentReason`, available total power, 2-minute rolling available power,
rolling readiness and coverage. These are recorded control reasons, not model
inference. This evidence is analysis-only and must never become an upstream
input to planner, Power Intent, Adapter, Gate or Actuator.

Repeated transport triggers with unchanged runtime evidence are deduplicated
semantically. The event hash is built from the normalized evidence fields that
are persisted, rather than from the raw transport payload. This excludes both
top-level and nested volatile timestamps such as `generatedAt`, `updatedAt`
and `sampledAt` from dedupe identity, while any actual change in Gate,
Actuator, transition, charge-state or device-health evidence remains a distinct
historical event.
 The ingest also compares each incoming normalized snapshot with the
latest persisted normalized event before relying on hash uniqueness. This keeps
dedupe correct across hash-algorithm upgrades without rewriting historical rows.

Pi operational health becomes a separate reusable read-only capability under
`services/pi/health/ems_health.py`, installed as `/usr/local/bin/ems-health`.
Schema `EMS_PI_HEALTH_V0.1` reports SYSTEM, EMS DATA, EMS FUNCTIONS and RECENT
INCIDENT SIGNALS, with overall state `HEALTHY`,
`HEALTHY_WITH_RECENT_INCIDENTS` or `DEGRADED`. Data freshness and expected
active service state are explicit. Timer-driven functions must report both an
active timer and the last triggered `.service` execution/result; an active
timer by itself is not functional-health proof. Recent incidents are a best-effort
24-hour journal view, not yet durable incident history. The collector includes
both warnings attributed directly to `ems-*` units and systemd-manager failure
messages that explicitly name an `ems-*.service` or `ems-*.timer`. Duplicate
systemd failure messages for the same unit within 10 seconds are collapsed.
A recovered recent incident therefore yields `HEALTHY_WITH_RECENT_INCIDENTS`
when current data/functions are healthy; current degradation always remains
`DEGRADED`. Current health may provide context but is not proof of health at a
historical decision timestamp.

Richer EV telemetry and event history exists only from V0.2 commissioning
forward. Missing earlier evidence must remain missing; it must not be backfilled
by inference.

V0.3 broadens the same read-only analysis boundary without adding any control
authority. The bounded 5-minute evidence timeline now includes boiler and Quatt
power plus washer/dryer active state where canonical history exists. For
question-relevant timestamps, the AI reader selects the latest frozen
`planner-history.sqlite` decision snapshot generated at or before the anchor
and projects only the relevant canonical planner slot, allocation targets and reasons. It also compares archived
PV forecast with canonical 15-minute actuals using the fixed 12-hour
no-hindsight forecast selection already used by PV & Flex. Later forecasts may
not be used to explain or judge earlier planner decisions.

The added planner and forecast readers remain SQLite `mode=ro` with
`PRAGMA query_only=ON`, feed model context only, and are never consumed
upstream by planner, Gate, actuator or any device writer.

V0.4 adds two retrospective evidence paths without changing control ownership.
A Pi-local timer archives bounded Heating Preheat V0.3 eligibility/CV guards,
Flex Priority V0.1 decisions, Heating Preheat V0.4 progression SHADOW state and
WW input/source/advice into
`planner-history.sqlite/flex_context_snapshots`. The archive is semantic,
deduplicated and read-only with respect to EMS control; it consumes only already
derived local artifacts and performs no Homey, network or device calls.

Quooker remains deliberately outside the canonical Core snapshot. A dedicated
Homey observability push under `apps/homey/observability/quooker/` reads only
the existing Quooker Control, SHADOW Actuator Status and detector-diagnostic
Logic contracts and posts authenticated evidence to `POST /state/quooker`.
The Pi persists normalized events in
`ems-history.sqlite/quooker_control_events`. The transport performs no device
reads or Logic/device writes and does not make planning decisions.

Heating progression and the current Quooker actuator are SHADOW. AI evidence
must therefore keep eligibility, planner grant, desired/would-write state and
measured physical behavior separate. A `SHADOW_GRANT`, `desiredOn` or
`wouldWrite` value is not proof that a device command occurred. Historical
Heating/WW and Quooker coverage begins only at V0.4 commissioning; earlier
missing evidence is never reconstructed from present state.

V0.4.1 hardens evidence interpretation without changing control ownership.
For an in-progress day, `ems-performance` now distinguishes calendar-day
progress from completeness of the elapsed measurement interval:
`dayProgressPct`, `coveragePctFullDay`, `coveragePctElapsed` and
`elapsedCoverageStatus`. The existing `PARTIAL_TODAY` state means the day is
not complete; it must not by itself be interpreted as missing measurements.

The AI evidence layer also adds explicit EV `deadlineSemantics` at each
historical reference time. Old `deadlineAt` and `remainingKWh` values remain
available for audit, but only evidence with
`deadlineSemantics.effective=true` may be treated as an active deadline
constraint. This is analysis-only normalization; the canonical EV deadline
state machine, planner constraint logic, Homey executor and physical control
paths are unchanged.

AI battery own use (23 December 2026; live on the Pi since that day): the AI
service reports the battery's own use per period and repeated mini-cycles near the
lower limit. Read-only analysis change; the battery keeps regulating itself.

AI local times (23 December 2026; source change, Pi deployment pending): all times in
the evidence are converted to local time before the model call. The model once reported
a deadline of 18:30 as 17:30. Stored data is unchanged.

AI answer check (23 December 2026): `tools/validation/ai_agent_answers.py` asks the
running agent 15 fixed questions and checks the answers. It is started by hand only.

AI Quatt with gas boiler (23 December 2026; source change, Pi deployment pending): the
AI service reports how long the Quatt asked for the gas boiler and estimates its share.
Surplus now includes the export meter, and gas use is known after a night without use.
Read-only analysis change only.

AI answer form and solar overview (23 December 2026; live on the Pi since that
day): answers start with the conclusion in plain language and give a supported
expectation when exact data is missing. The evidence now has solar production and
surplus per day, week and month and the planner's 24-hour outlook. Read-only analysis
change only.

AI period questions (23 December 2026; live on the Pi since that day): a
question about "deze week" or "afgelopen maand" now ends today, also when an earlier
question in the conversation named another day. A comparison such as "slechter dan" is
no longer read as a reference to that day. Read-only analysis change only.

AI Quatt performance (23 December 2026; live on the Pi since that day): the AI
service compares heat per kWh of electricity with other days at the same outside
temperature. Read-only analysis change only.

AI unrecorded charging (23 December 2026; live on the Pi since that day): on
days with incomplete Tesla data the AI service marks periods in which the car was
probably charging without charger data. On 22 December between 11:00 and 12:50 the
control path recorded a failed resume while the grid meter showed three-phase load.
The cause of the missing charger data is not known. Read-only analysis change only.

AI consumer overview (23 December 2026; live on the Pi since that day): the AI
service ranks the known consumers per day, week and month and reports days on which
recorded Tesla power is incomplete. Read-only analysis change only.

GoodWe night quarters (23 December 2026; live on the Pi since that day): SEMS+
sends no data while the inverters sleep, so solar power was unknown for every night
and no day since 25 October 2026 could reach the 95% coverage for daily solar
accounting. The history builder now counts a missing SEMS+ quarter as zero only when
the sun is below the horizon for the whole quarter. Missing daylight stays unknown.
The table is fully rebuilt on every run, so earlier days are corrected as well.
On 22 December coverage was 32%, with daylight known from 09:15 to 17:00.

AI battery day values (23 December 2026; live on the Pi since that day):
charged and discharged energy per day now has one source, `energyPeriods.days`,
including own use. The agent no longer suggests a cause for mini-cycles: the backup
reserve was off when the user checked it. Read-only analysis change.

Day performance solar source (23 December 2026; live on the Pi since that
day): from 25 October 2026 `ems-performance` takes solar power from
`house_energy_intervals` instead of the frozen Homey values. Solar, house and flex
allocation values, the benchmark and the verdict are empty when solar power is known
for less than 95% of the measured time. That includes most days between 3 November
and 21 December 2026, when SolarEdge data was missing.

AI solar power source (23 December 2026; live on the Pi since that day): the
AI service uses `house_energy_intervals` for solar power from 25 October 2026 and no
longer the frozen GoodWe power from Homey. Before this change its solar power and
calculated house load were too high, also at night. The constrained
replay still stores the raw power as context; its export results do not depend on it.

AI energy over several days (23 December 2026; live on the Pi since that day): the AI service adds `energyPeriods` with weekly and monthly battery,
Tesla and grid energy from cumulative meters. Read-only analysis change only.

AI day-wide surplus (23 December 2026; live on the Pi since that day): the
AI service summarises for the whole day when the surplus reached the EV start value
and whether the car was connected (`evSurplusDay`), and explains controller codes
such as `MODE_OFF` as results. Read-only analysis change only.

EV deadline energy calibration (23 December 2026; live on the Pi since that
day): new deadline commands use 0.66 instead of 0.62 kWh per SoC percent.
Progress is measured at the charger (AC), so the goal must include charging loss.
Seven charging periods between 24 October and 13 December 2026, each at least 10
percentage points, had a median of 0.649 kWh per percent, or 0.675 when energy
metered after the last SoC entry is included. Existing commands keep their goal.

AI battery evidence (23 December 2026; live on the Pi since that day): the
AI service reads the archived AlphaESS observations as `batteryTelemetry5m` and
`batterySummary`. This is explanation only. `eligibleForControl=false` and
`eligibleForHouseBalance=false` stay in force: house consumption, performance,
replay, planner and control are unchanged.

AI deadline stop cause (23 December 2026; live on the Pi since that day):
`deadlineOutcomes` now records whether the end of a deadline itself set the
charging target to zero, so a later `REALTIME_P1_HOLD` is not reported as the
cause. The model is also told that five-minute points are intervals. Read-only
analysis change only.

AI evidence day selection (23 December 2026; live on the Pi since that day): the web page always requests `today`, so questions about an earlier day
were answered with evidence of the current day. The AI service now takes a past
date from the question, or from the last user message for a follow-up, and records
the choice in `daySelection`. Read-only analysis change only.

AI deadline evidence correction (23 December 2026; live on the Pi since that day): the AI layer no longer reads the legacy `ev_deadline_active`,
`ev_deadline_max_a` and `ev_remaining_kwh` metrics, because the first stayed zero
while deadlines were executed. EV control and telemetry evidence now carries
`deadlineExecution`, based on the executed deadline-guard intent, and
`deadlineOutcomes` reports per request whether the goal was reached, the deadline
expired with a shortfall, or the request was cancelled or replaced. An inactive
legacy flag in a planner snapshot is reported as unknown. Details:
`docs/architecture/ems-ai-analysis-agent.md`. Read-only analysis change only;
archives, planner, deadline state, Homey executor and control are unchanged.

Semantic Event History V0.1 adds durable, sparse state-change evidence
without adding control authority. A Pi-local observer at `:50` reads only
already-derived local artifacts and stores transitions in
`ems-history.sqlite/semantic_events`. Initial observations establish a
baseline only; no event is invented at commissioning and no earlier state is
backfilled.

The first bounded event classes are EV connect/charge transitions, EV deadline
command and deadline-state transitions, warm-water source-mode changes, Flex
Priority changes and per-room Heating SHADOW progression changes. Warm-water
source state is normalized at the semantic boundary from the canonical Homey
boolean contract (`false = CV`, `true = BOILER`) to explicit `CV` /
`BOILER` values. A pre-normalization boolean baseline is upgraded in place;
that representation-only migration must not create a synthetic
`WW_SOURCE_CHANGED` event.

Every event carries explicit provenance:
`USER_INTENT_COMMAND`, `OBSERVED_STATE`, `DERIVED_STATE` or
`SHADOW_DECISION`. A user-intent command is not proof of physical execution,
an observed state change does not identify its actor, and a SHADOW decision is
never a physical write. The AI exposes the commissioning boundary separately as
`semanticEventCoverage`.

The semantic observer contains no Homey/network client, creates no planner
decision and performs no Logic/device/control writes. Realtime planner, Gate,
actuator and physical-control ownership remain unchanged. `ems-health`
monitors the semantic-event timer and its last oneshot execution.

For latest/current EV-deadline questions, the AI evidence package also reads
the canonical Pi runtime command
`/home/jeroen/ems/data/tesla-deadline-command.json` directly as
`currentDeadlineCommand`. This is the authority for the currently accepted
user-intent command and is explicitly separate from Homey executor/realtime
`evControlEvents`. Executor targets such as W/A/phase mode are never promoted
to a user deadline command. Historical deadline changes remain sourced from
`semanticEvents`; the current command is not projected backwards into earlier
times or non-current days. This direct read is analysis-only and adds no write,
planner or control authority.

The current V0.4 evidence-quality semantics also require directly observed
appliance state in `timeline5m` to be used when relevant to a power-event
question. For example, `washerActive=true` is a recorded **Feit** that must
not be omitted when it is relevant to explaining a household power event.
Relevance is now explicit: unrelated device-state observations must not be
included merely because they are present in the evidence. In a Tesla-specific
status question, washer/dryer state is omitted unless it materially explains or
constrains the Tesla event. Device-active state remains distinct from power
attribution: without separate measured washer power, the AI may identify the
active washer as a supported possible explanation but must not claim that it
caused the measured P1 change.

For questions containing explicit local clock times, V0.4 applies
question-aware evidence selection to the large day-wide arrays:
`timeline5m`, `evTelemetry5m`, `evControlEvents`, `quookerEvents`
and `semanticEvents`. Only points within ±30 minutes of the explicit user
times are transported to the model. A referential follow-up such as "dit tijdslot" may resolve one of
those windows from the bounded recent conversation context and is then marked
`CONTEXT_TIME_WINDOW`. Topic filtering now runs after either explicit or
contextual time scoping, so the window determines *when* while the detected
topic set determines *which subsystem streams* remain. A PV/Flex-only time
window therefore does not retain unrelated EV or Quooker evidence.

Without an explicit/contextual time anchor, day-scope evidence is now bounded
and topic-aware instead of transporting every available event. The five day-wide
streams retain all eligible day-reader candidates before time/topic selection;
recent-N truncation at the reader boundary is prohibited. Topic relevance
precedes deterministic day compaction, including semantic-domain filtering.
Unrelated EV or Quooker streams are omitted for topic-specific questions.
Original counts for these streams precede selection; compaction diagnostics
exclude pure topic omissions. Existing daily limits and model budgets remain
unchanged. This read-only correction does not change control or history sources. `evidenceSelection` records the mode, topics,
context-anchor use, compacted/omitted fields and original/selected counts. The
browser supplies at most four recent non-error messages (1200 characters each)
as referential context only; prior chat text is not EMS evidence.

A final pre-flight input budget now protects the model boundary. The service
targets 80,000 estimated input tokens and fails closed above 100,000 estimated
tokens after deterministic budget compaction. The estimate is intentionally
conservative and uses UTF-8 bytes / 2.5 rather than introducing a tokenizer
runtime dependency; `exactTokenizer=false` is exposed with the budget
metadata. If the target is exceeded, already-selected event/window collections
are reduced in documented steps and `budgetCompactedFields` records what was
reduced. If the hard limit still cannot be met,
`MODEL_INPUT_BUDGET_EXCEEDED` is returned before any OpenAI request. This
limits oversized single requests but does not replace provider rolling
rate-limit handling. Canonical history, source authority, polling, planner,
Homey and physical-control paths are unchanged.

Frontend V2 exposes the human interface at `/ai/`. Private Caddy ingress
proxies `/agent/*` only to the loopback analysis service. Model credentials
remain host-local under `/etc/ems/ai-agent.env` and must never be committed.
Missing credentials fail explicitly rather than degrading to fabricated
analysis.

AI model-response handling now preserves the distinction between an actually
empty completed response and other non-text Responses API outcomes. Incomplete
responses caused by the configured output budget are reported as
`MODEL_INCOMPLETE_MAX_OUTPUT_TOKENS`; refusal, content-filter and explicit
response-error paths remain separately identifiable. A bounded journal event
records only model response ID, response status/reason and aggregate token
counts. It never records the question, EMS evidence, model/refusal text or
credentials. No automatic retry or output-budget increase is part of this
observability hardening. The deployed AI service now runs with
`EMS_AI_REASONING_EFFORT=medium` and retains the 4096-token ceiling. This
follows a measured successful 2026-10-04 request of about 198 seconds
end-to-end while the same evidence build completed in about 0.68 seconds.

Successful model responses additionally emit a bounded journal record with
response ID, model-call duration and aggregate token counts. A locally active
request ID remains PENDING regardless of the 180-second stale threshold, so a
long-running valid model request cannot be reclaimed into a duplicate call.
Only an old PENDING row with no active owner in the current service process may
become STALE/reclaimable, preserving restart/crash recovery.

V2 AI navigation is resumable. The browser keeps the visible conversation in
tab-scoped `sessionStorage` and attaches a generated `requestId` to an
analysis request. New requests also carry a bounded four-message recent
conversation context for referent resolution; model/API error messages are
excluded and the current request is not duplicated in that context. The Pi
persists only the corresponding short-lived UI job/result in
`/home/jeroen/ems/data/ai-analysis-jobs.sqlite` (24-hour retention). `GET /agent/result?requestId=...` lets the browser recover an
answer after navigating to another V2 page and returning. Duplicate POSTs with
the same ID are idempotent and therefore do not create a second OpenAI model
call while a job is pending or after it has completed.

This UI job cache is not EMS history, planner state or control state and is
never an input to realtime control. The analysis service remains read-only
toward EMS state and physical devices; its only mutable state is this bounded
human-interface result cache.

The AI evidence path preserves read-only query semantics. `ems-performance`
and the AI timeline/event readers open live SQLite with `mode=ro` and
`PRAGMA query_only=ON`. Because `ems-history.sqlite` runs in WAL mode, the
hardened AI systemd sandbox grants the bounded filesystem carve-out
`ReadWritePaths=/home/jeroen/ems/data` for WAL/SHM coordination. This does not
make the SQL connections writable. `immutable=1` is forbidden for AI reads of
the live operational history.


### EV Deadline Local Ingress V1.1 — LIVE (2026-10-09)

Private Invoer V2 is the single live user command UI, used from desktop and from the iPhone
home-screen web app. It uses the existing PIN-protected ingress and does not create a second
command source. Pi validation, command persistence, deadline derivation, `/control/current`,
Homey Bridge/Adapter/Gate and the sole Easee writer remain unchanged.
PR #213 merged to `main` at `6b2a2de8da64d542232c1cb42c0658e6eb50fc07`. Pi runtime deployed: only the Tailscale-hosted website on `100.127.130.0:80`; restricted-PIN local Pi Tesla command ingress; a common runtime command file now used by `/web/commands/current` and Pi deadline derivation. Runtime backup `/home/jeroen/ems/backup/ev-ingress-v11-20261009-222745`. Preflight 18/18 PASS, architecture gate PASS, `caddy validate` valid; API negative auth/deadline tests HTTP 401/400 and no command mutation. GitHub fetch timer disabled, fetch service stopped, and existing derived-state timer/API services remain active. One physical Homey Easee writer and Pi plan authority unchanged. The old GitHub/Worker path must never be reintroduced as a concurrent command source.

**First live validation 2026-10-09:** request `e7f60e72-526f-49b6-b89a-12eb4544dbd6`, user 40%→60%, 12.4kWh, maxA10. Pi request persisted at `20:38:47.502Z`, derived-state same ID and `TRACKING` at `20:38:47.595Z` (93ms); `/control/current` `READY/PLANNER` with `deadline.valid=true`, `active=true`. Homey Insights Easee `evcharger_charging` changed to true at `20:39:16.701Z` (29.199s from request), Homey device showed Charging at 5,467 W with 10 A target/offered. This is strong end-to-end timing evidence, though individual Bridge/Gate requestId correlation is still pending. Compared with prior 4m39s, response improved ~89.5%. Submitted deadline 23:15 CEST was not physically feasible: 12.4kWh at 3×10A needs ~108min with only ~36min available. Open validation: cancellation and exact Homey Bridge/Gate trace. The iPhone home-screen website was validated on 2026-10-13 through the same private Tailscale HTTP ingress; no native SwiftUI/ATS path remains.


### History / PV-source quality and CI compatibility (PR #215 — prepared, not deployed)

The 2026-10-09 investigation showed **29.08 kWh P1 net import**
06:00–12:00 CEST, when Homey Easee Insights independently indicated
substantial EV charging, while historical `house_kwh` was NULL for
all six hours due to unlocatable slow inverter counter increases.
History V2 incorrectly plotted NULL as zero and showed the partial
12.73 kWh house sum as a complete day total. The read-only fix keeps
P1 import/export independent, retains known PV source values when
another inverter's late counter change is unlocatable, and adds
per-metric known coverage to the API. The frontend marks unknown or
partial house/PV hours explicitly instead of silently treating them
as zero; no fabricated inverter production or EV energy is added.

The PR also reconciles four previously red CI integration checks:
very short (<5s) duplicate inverter samples no longer downgrade
fully observed intervals to reconstructed quality; the held GoodWe
test checks conserved time-distributed energy instead of a stale
single-slot spike; the Web Data API test database now contains the
existing canonical `p1_quality` and `pv_quality` fields. All tests
operate on temporary SQLite fixtures; raw production history, Pi
planner and Homey writer remain unchanged until a separate guarded
runtime promotion.

The CI regression also detected mixed-precision UTC timestamp ordering:
SQL string sort placed `T20:00:00.481Z` before `T20:00:00Z`.
Canonical counter-history ingestion now sorts source snapshots by parsed
SQLite `julianday(ts_utc)` before the original text as a tie breaker;
sub-second duplicate samples are coalesced and do not produce false
`NON_FORWARD_TIME` discontinuities. The standalone regression retains
mixed-precision inputs specifically to prove this case.

### History P1 lower-bound chart repair (2026-10-09; pending Pi deployment)

The prior History V2 question-mark chart was technically explicit but
operationally unusable: 29.078 kWh measured P1 import 06:00–12:00 local
disappeared from the *house* series when the three inverter production
counters could not be time-attributed. History API now adds read-only
`houseMinimumKWh` at bucket and summary level plus
`houseMinimumCoverage` / `quality.houseMinimumFraction`. Per interval,
a valid exact house measurement wins; otherwise, when both P1 counters
are available, `max(0, importKWh - exportKWh)` provides a **lower bound**,
not an estimate of total PV or exact house use.
The frontend renders the bound as a visually distinct dashed blue bar
and shows `≥ ... kWh` in the KPI, explicitly "minimum uit P1"; known
house values remain exact. Unknown PV is absent with explanatory tooltip,
not fabricated as 0 and not represented by walls of question marks.
A regression covers full unknown, exact, and import-with-export buckets.
No control write paths or raw production measurements change.

### KISS household-energy history rollback — 2026-10-10 (not yet deployed on Pi)

A read-only replay on a copy of the real Pi history SQLite with the
2026-10-02 historical builder gave 51.01 kWh house use for
2026-10-09, versus 18.22 kWh known from the October 8+ withheld
PV reconstruction. P1 import was **47.02 kWh in both runs**.
This regression originated in the subsequent counter interpolation
and long-gap withholding, not from a P1 measurement failure.

History is intentionally reverted to the four-series 2 October
counter-delta semantics and UI:
`house = P1 import + SolarEdge PV + GoodWe4200 PV + GoodWe2000 PV - P1 export`.
No retrospective PV distribution, 3h withholding, partial/missing
history API, or `>=` minimum bar. The two retained compatibility
exceptions are chronological timestamp ordering, including mixed
fractional precision, and retained `p1_quality`/`pv_quality`
columns needed by the PV/Flex API. The API uses WAL-safe `mode=ro`.

A late cumulative PV increment can appear in the hour it arrives
rather than its actual production hour; this known limitation is
preferred over losing reliably measured house/P1 intervals. This
entry supersedes PR #215/#216 history presentation policy.
No live Pi runtime or raw measurement tables are changed by this
repository change; separate guarded runtime promotion is required.

## 2026-10-10 — Frontend Planner uses canonical Dynamic Pi Planner V1 forecast

The Frontend V2 Planner now reads a read-only, allowlisted projection of the
existing canonical `dynamic-shadow-plan.json` at `GET /web/planner/current`,
schema `EMS_WEB_DYNAMIC_PLAN_V1`. This exposes the **PV V1 input actually
embedded in the Dynamic Pi Planner decision**, EV/WW targets, projected grid
import/export and reasons on the same 96 × 15-minute axis. The endpoint checks
source schema, shadow/write prohibition, axis and `validUntil` before serving;
expired or invalid data fail closed. The UI does not run a planner, infer
allocation or perform writes. P1 remains the realtime execution authority.

The separate V2 forecast file, generation timer, historical SQLite archive
and old `/web/planner/pv-forecast` API are **unchanged and available for rollback**.
Historical Evaluatie cutover and eventual V2 retirement require separate
snapshot validation and release gates. No forecast- or control-path changes
are part of this implementation.


## 2026-10-10 — Canonical V1 retrospective evaluation

Evaluatie reads frozen V1 forecast evidence at 12-hour lead from the planner snapshot archive, separate from the last valid EV/WW plan recorded before each quarter-hour. Missing archival evidence remains missing while P1/PV actuals remain visible. The original V2 archive and shadow generation remain unchanged for rollback and research; original historic forecast records are not rewritten. No physical control or planner sources are changed.

## 2026-10-10 — V2 shadow-only array azimuth correction

The V2-only Open-Meteo geometry inputs have been corrected to GoodWe2000 southeast -45 degrees and GoodWe4200/SolarEdge southwest +45 degrees; Open-Meteo uses zero=south. The source V2 forecast model and matching PV array config now agree. V2 newly generated forecast records use an `AZIMUTH_FIXED_V2` modelBasis suffix in the unchanged archive schema, separating them from earlier forecasts generated with incorrect NE/NW orientations. No old forecast archive rows are rewritten. The active V1 Dynamic Pi Planner and all physical control remain unchanged; retirement of V2 shadow generation remains gated on Pi website verification.

## 2026-10-10 — Decision-centric PV & Flex Evaluatie; Quooker observability

Frontend V2 Evaluatie is now primarily a retrospective **decision-versus-outcome**
view rather than a fixed-12-hour PV weather forecast accuracy report. The read-only
`EMS_WEB_PLANNER_EVALUATION_V2` projection chooses the latest valid archived
Dynamic Pi Planner decision at or before each target 15-minute slot, and exposes
the V1 PV forecast **from that same original snapshot** with its generation time,
EV/boiler/Quooker plan, Quooker opportunity/mode, expected grid consequences and
documented constraints/reasons. No future/hindsight plan is allowed.

Measured P1/PV, independently observed Tesla/boiler power and existing persisted
Heating shadow history remain independent evidence. No historical Quooker power
measurement is claimed from a Quooker plan or detector event. Missing evidence
is unknown; no automatic judgement of optimality or missed PV capture without a
feasible benchmark. The website Planner also displays the existing Quooker plan.
No planner control, Homey writes, V1 forecast model or V2 archive/timer is changed.

## 2026-10-10 — Evaluatie provisional-interval and series-only interaction guard

Frontend V2 Evaluatie now keeps mouse hover read-only to **one closest visible
forecast/plan line or one measured PV-allocation bar** (time and value only),
while clicking a 15-minute slot selects its full five-step evidence chain.
The selected quarter remains stable during hover. A currently open quarter is
visually provisional and never treated as completed measured outcome.

Decision-time PV versus actual PV dashboard KPIs compare **the same closed
quarter-hour slots**, requiring both independent P1 and PV coverage >= 95% and
a valid original planner decision; insufficient evidence produces an explicit
unknown value, not a fabricated physical zero. Direct PV-use KPI keeps the
canonical independent coverage restriction of its underlying validated
metered self-use evidence. Tesla/boiler observed power during open slots is
shown as provisional, not proof of an actuator failure. No interpretation of
a missed opportunity or control cause is inferred from a planner-versus-meter
difference. Change is frontend-only, no Homey/Pi planner/forecast writes.


### EV 1P start threshold 1350 W — approved policy, Pi runtime cutover pending (2026-10-11)

The user approved reducing the OFF→1P start threshold from 1500 W to **1350 W** and relaxing the absolute "no intentional grid import for opportunity EV" policy into **PV-primary, small bounded start import**. Strategic 15-minute planning may nominate the nominal 6 A / 230 V = 1380 W 1P minimum when forecast residual PV is 1350–1379 W, with a maximum nominal 30 W shortfall at 1350 W and correct PV benefit limited to forecast residual PV. The permitted strategic import exception applies **only** to this 1P minimum start band and is not carte-blanche grid charging. The Pi `/control/current` phasePolicy declares `start1p_W=1350`; Bridge v1.5.9 consumes the phasePolicy without changing bridge or Homey writer code. Realtime instantaneous viability retains the 250 W deadband, 120 s time-weighted rolling average, 90 s coverage, OFF re-entry dwell 120 s, 1P stop 1100 W, and same-phase current limit around +300 W import. The phasePolicy `nominalStartImportAllowance_W=30` is nominal planning metadata, *not* the realtime grid import limit. Deadline charging and physical EV writer phase/current/safety policy remain unchanged; only Easee auth persistence changed at v0.4.7.

This GitHub change does not itself install updated Pi runtime binaries. Apply only through the canonical Pi deploy/validation workflow, compare `/control/current` phasePolicy and freshly rebuilt plan after deployment, then verify naturally occurring Homey Gate/EV/Easee/P1 evidence. Do not claim the 1350 W threshold is live until the Pi runtime is validated. The materially touched `src/pi/ems-runtime/planner/dynamic-plan/build_dynamic_shadow_plan.py` remains at its existing deployed legacy path due to the active `scripts/deploy_ems_pi.sh` source-layout dependency; unrelated relocation would risk deployment and is deferred.

### AlphaESS cell-temperature historical observation (16 November 2026; proposed, read-only)

The existing Pi-owned AlphaESS Modbus FC03 read of 0x0102 (37 registers) already includes 0x010D and 0x0110. Interpret them as signed 16-bit minimum and maximum cell temperatures in tenths of °C, respectively. Decode and validate min <= max and -40..100 °C, then archive the observed values under `battery_alphaess` as `battery_cell_temp_min_c` and `battery_cell_temp_max_c` in the existing `ems-history.sqlite` measurements table alongside existing battery metrics. The historical fields use the same Pi observation timestamp and validity as the current collector. Invalid values fail closed; no retrospective measurements or fabricated zeroes. No new polling, Modbus calls, service, database, Homey flow, control authority, or deployment activation. The scheduled read-only collector remains separately governed by its existing installation procedure.

A manual read on 16 November 2026 at SoC 10.8% found min 16.0 °C and max 20.0 °C. These readings do **not** retrospectively establish battery temperature during the earlier minimum-SoC charging pulses. The reserve/SoC behavior remains a hypothesis pending comparative temperature, SoC, and AC-power history. Preserve AlphaESS autonomous BMS and charge/discharge control, P1 net authority and `eligibleForHouseBalance=false` for unvalidated battery accounting. Production deployment requires a separate Pi acceptance, not merely GitHub merge.

### Decision: P1 + AlphaESS as operational net/battery evidence; PV cloud for forecasting and evaluation (17 November 2026; architecture-only)

**Objective:** optimize useful local solar energy, energy cost, comfort, deadlines and safety. Prioritize **decision quality over artificial timestamp alignment**. This records a design decision; it does not change the currently deployed controllers, EMS state schema, EV/Quooker thresholds, battery settings, database, timers or source authority.

**Operational control evidence (future design target):**
- HomeWizard P1 remains authoritative for signed **net exchange** and per-phase grid readings; positive is grid import, negative grid export. P1 alone does not identify the physical source of energy behind the meter.
- The read-only AlphaESS *AC* inverter power from local Modbus `0x040C–0x040D` is signed positive for discharge and negative for charge, as supported by 16 November 2026 observations. Use timestamped, quality-gated AC measurements, **not** DC power or cumulative DC charge/discharge counters, in the future battery-aware operational calculation. It currently remains `eligibleForHouseBalance=false` until a separate validated implementation is accepted.
- At the same physical instant, with consistent sign conventions and the understood single AC-coupled storage topology: `PV_power - house_load = -(P1_signed_grid_power + battery_signed_AC_power)`. This derives **PV minus load**, never absolute PV output, own-use percentage, household consumption, or grid-to-battery energy provenance. Do not label this residual "measured PV".
- For opportunity-load admission, a **conservative initial estimate** of currently uncommitted *net export* is `max(0, -P1_signed_grid_power - max(0, battery_signed_AC_power))`, subject to all quality and device gates. When the battery is charging this estimate leaves that charging allocation untouched and uses at most observed net export. It is not a guarantee that subsequent incremental load cannot provoke **new autonomous battery discharge**; after each step monitor P1 and AlphaESS response and back off or suspend opportunity loads if battery energy begins supporting them contrary to strategy. Battery-aware dispatch prevention may require additional validated AlphaESS control authority in a future separately approved release.
- The battery is autonomous and its present five-minute snapshot cadence is **not equivalent to a fresh realtime signal**. Define source age, alignment and transition guards explicitly before promoting the estimate into EV/Quooker execution. Stale/absent/contradictory AlphaESS evidence must not be interpreted as 0 W or as free PV; fail closed for new battery-sensitive opportunity starts and preserve independent P1 current/phase and existing EV/WW/Quooker safety protections. Deadline/comfort-driven activities remain explicitly policy-constrained, not silently recategorized as PV opportunity.
- Keep the Victron shed feeder a separate cross-check; its feeder measurement is not battery-only power and the still-unvalidated L2 is not reliable battery accounting.

**Separate time horizons:**
1. Realtime: P1 and eventually validated AlphaESS evidence; existing actuators continue unchanged until acceptance of a specific battery-aware design and measured behavior.
2. Strategic planning: PV generation forecast, room thermal dynamics, Quatt, EV deadlines, battery SoC/constraints and costs. This does not require artificial sub-minute co-timing of SEMS+/SolarEdge cloud samples.
3. Historical evaluation: preserve original energy counter intervals, quality, provenance, and reasonably aligned 15-minute/day energy summaries; missing/incomplete observations remain unknown, not 0. Do not infer exact minute attribution or PV self-use from interpolated cloud power. Do not remove existing canonical historical pipelines without separate impact and regression assessment.

**Acceptance before controller promotion:** compare synchronous/high-freshness P1 and AC battery transitions in shadow; quantify age and uncertainty during autonomous 10–11% reserve pulses; verify no mistaken opportunity starts, no battery-to-Tesla load transfer as an unintended consequence, phase protection, bounded import, fallbacks, and replay/regression tests. Document the decided priority policy (battery charging versus EV/Quooker) and battery behavior under new loads. The objective is good decisions rather than exact matching of cloud PV samples.


**Verified commissioning context (20–21 November 2026, read-only):** The AlphaESS five-minute observation timer, Pi Status API, Pi Web Data API and forecast-chain timer were observed active on 20 November. Both `/control/current` and `/web/live/battery` responded HTTP 200; HTTP reachability alone does not prove a FRESH battery observation. The repository checkout and the Pi runtime passed the full existing drift check against `main` at `be14546fc3e4` after synchronizing the AlphaESS README on 20 November. Earlier "not yet deployed" paragraphs in this document reflect historical commissioning checkpoints: the battery collector is now scheduled read-only observation, not an approved battery controller. No Modbus control write, battery dispatch, or second AlphaESS controller was commissioned.

**Provisional priority rules (design only, no changes to LIVE control):**
- Physical safety, electrical phase/current limits, device BMS and AlphaESS autonomous protections always override optimization. Existing Tesla deadline and hot-water/comfort obligations remain separate from optional PV-opportunity operation.
- For optional EV/Quooker PV opportunities, prefer contemporaneous *grid export remaining after autonomous battery operation*. Do not deliberately discharge the battery to feed opportunity charging or quietly replace observed PV surplus with battery energy. Respect the current single Pi planning allocation of flexible loads and do not let EV and Quooker count the same available export twice.
- If autonomous storage is charging, preserve that charging choice for the initial design; treat only demonstrable remaining net export as a candidate for opportunity loads. If the battery begins discharging in response to a new flexible load, the candidate is invalidated until further observation. This priority is provisional pending operator approval and empirical verification; it is **not** a promise of preventing discharge without AlphaESS control.
- Mandatory Tesla deadline charging and comfort/safety-driven heating or hot water may legitimately use grid energy under explicit user constraints and contract policy. Their energy source and economic outcome must be reported honestly. A deliberately initiated manual Easee backup is a separately governed operator override, not a second automatic optimizer; this PR does not modify those flows.

**Strict evidence and promotion gate:**
1. First complete a source-isolated, read-only review of P1 timestamps and phase power, AlphaESS AC power/SoC and temperature, and independently observed EV/Quooker operation. Validate AC sign under actual charge/discharge transitions, energy-counter interpretation, meter topology and measurement time alignment. No unmeasured battery-to-load or grid-to-battery provenance is asserted.
2. Evaluate battery reserve charging events near 10–11% SoC, start/stop transitions and unavailable/partial samples. Five-minute AlphaESS snapshots cannot justify sub-minute EV control; quantify the sampling gap before defining any alternative high-freshness signal. Unknown or delayed inputs must remain unknown, not zero.
3. Use a bounded SHADOW/replay evaluation against authentic history: opportunity start, current changes, phase limits, EV deadline, simultaneous Quooker allocation, P1 response, potential battery discharge and restart/failure cases. State the feasibility and error bounds; do not mark all export as missed opportunity or all charging as PV.
4. Only after explicit operator acceptance may a **separate** implementation PR propose battery-aware control, with dedicated fail-closed guards, one writer per physical actuator, tests for distinct risks and rollback. AlphaESS BMS and autonomous charging/discharging remain the sole battery authority unless a further separately approved design is commissioned. The current `eligibleForControl=false` and `eligibleForHouseBalance=false` boundaries stay unchanged.
5. Preserve fixed ENGIE production policy (`ENGIE_3Y_2026_2029`). Study post-saldering economic choices separately, using actual contract terms; do not promote dynamic-price behavior from SHADOW.

**No deployment in this PR.** This is architecture/documentation only: no control threshold, Homey flow, Pi timer, API, collector, database, physical writer, source-of-truth boundary or runtime contract is changed. A GitHub architecture-gate PASS is not evidence of production promotion.

### 2026-11-21 — Step 7: fixed ENGIE 2027 economics, one canonical architecture and manual Easee backup

**Contract evidence (read-only economic evaluation; not production control):**
The three-year fixed ENGIE Opgewekt contract covers 2026-10-10 through 2029-10-10.
Contract price schedule, pages 4–5, supplies these electricity values:
- Electricity delivery excluding government levies, **including VAT**: EUR 0.14768/kWh (equal normal and off-peak).
- From 2027-01-01 export compensation **VAT not applicable**: EUR 0.12205/kWh.
- Variable export charge **including VAT**: EUR 0.11666/kWh.
- Net contracted export credit: EUR 0.00539/kWh (before any later lawful contract changes).
- 2026 grid purchase including 2026 government levies: EUR 0.25853/kWh. **Not** a confirmed 2027 total grid price.
No customer agreement PDF, address, account details or identifying contract reference is committed to GitHub.

The existing `ems-performance` report may expose additive
`financialAccounting` only as a read-only grid supplier *variable subtotal*
from canonical P1 cumulative-counter-derived `house_energy_intervals`.
Day coverage below 95%, missing/invalid import or export, outside the verified
contract period, and annual 2026 saldering fail closed to **unknown** financial
figures. From 2027, the supplier subtotal excludes **2027 government energy
taxes**, fixed charges, network cost, gas, depreciation, battery degradation
and other invoice items. Do not claim bill totals, realised AlphaESS battery
savings, exact PV self-use, grid-to-battery causality or Tesla/PV energy
provenance from the subtotal. Do not integrate 5-minute AlphaESS pulse power
as a metered energy source or turn financial evidence into planner authority.
No new timer, database, network integration, Homey flow, web API, or control
threshold is introduced. Pi code deployment requires a separate runtime
acceptance after GitHub review, despite this read-only extension.

**Architecture documentation authority:** `CURRENT-EMS-STATE.md` is canonical
current state; `ems-software-architecture-live.md` is a dated code synopsis,
not a competing canonical baseline. `ems-architecture-governance.md` agrees
with README and the live architecture synopsis on this distinction.

**Manual Easee operator backup:** The two enabled, programmatically triggered
standard Homey flows `Start laden Tesla 16A` and
`Handmatig laden starten (10A)` are **intentional emergency/manual overrides**,
not a second unattended EMS planner. During the November 2026 audit the
flow labels did not reflect observed assigned current (respectively 8 A and
16 A); actual intended fallback amperage should be verified before use.
Retain both flows; do not disable, rename, rewrite or automatically invoke
them in an EMS cleanup. Explicit operator return to normal EMS ownership and
the pre-existing Easee writer/gate safety protections remain required.
No override change is approved by this documentation.

### 2026-11-21 — Evaluatie: ENGIE financial read-only day report; GoodWe card retired

The private Evaluatie view at `frontend/pv-flex/` now exposes a small
`Financieel · ENGIE` subsection within the existing daily report, with
a read-only, P1 cumulative-counter-derived supplier variable subtotal
for completed days from 2027 onward. The GoodWe `Nieuwe GoodWe-meetbron`
card and the page's corresponding SHADOW evidence fetch are removed; all
existing SEMS+ collectors, archived complete PV quarters and the independent
read-only `/web/analysis/pv-cloud/day` resource remain intact.

The allowlisted `GET /web/analysis/financial/day/YYYY-MM-DD` Web Data API
reuses the installed Pi `runtime/history/ems_performance.py` functions
`load_energy_interval_accounting` and `financial_accounting`. It does
not maintain a second copy of tariff settings or introduce a new database,
scheduler, Homey integration, planner or actuator. Only completed
Europe/Amsterdam dates are accepted, and P1 coverage below 95% is UNKNOWN,
not zero. For pre-2027 periods with annual saldering no daily cost is claimed.
2027 output excludes government energy taxes, fixed charges, grid/network
fees, battery degradation and unproven battery-to-EV or PV source savings.
Existing archived daily-report and provisional-today contracts remain unchanged.

Production acceptance is separate from GitHub merge: test source, install only
the updated Web Data API Python file and four Evaluatie frontend assets on
the Pi, restart only read-only `ems-web-data-api.service` and validate
private HTTP resources. No Homey, Caddy or control-chain restart is needed.


## 2026-12-09 — AlphaESS read-only BMS diagnostics V0.3 (source candidate)

The existing Pi AlphaESS collector expands its battery read from 0x0102 / 37 registers to 0x0100 / 46 registers, validated by one one-shot FC03 observation on the installed two-module unit. The second AC-power read (0x040C / 2) is unchanged: one connection, two FC03 requests and the existing five-minute timer. The additive snapshot contract and ten existing archive metrics remain unchanged. Twelve optional diagnostic observations are added to the same battery_alphaess device: aggregate reported voltage, cell-voltage extrema, temperature-extrema module IDs, BMS current and DC power limits, raw BMS version, warning and fault masks. Invalid optional fields are null/omitted, genuine zero limits retained, no backfill. Raw masks are not decoded as undocumented faults. DC limits are not AC headroom; temperature causality is unproven. See [integration details](../../services/pi/integrations/alphaess/README.md).

READ_ONLY/SHADOW, ineligible for control and house balance; no additional collector, timer, service, API field, planner input, Modbus write or Homey change. Existing Live API ignores extra archive fields. Unverified 0x0124 remains excluded. AlphaESS remains sole autonomous controller. Repository placement is canonical. Existing installer/systemd contracts unchanged. Source preparation is not Pi deployment: require green architecture gate, targeted backup, existing runtime mapping and actual archive verification.
