# AlphaESS VitaPower 3600 AC — Pi interface V0.2 (historical monitoring candidate)

**Repository status: READ_ONLY / SHADOW. V0.2 history code is prepared, with scheduled polling OFF by default.**
The 8 kWh VitaPower (Master + VitaMate 4000), AlphaESS P1, 3600 W activation and autonomous PV-surplus charging/grid-import discharging have been commissioned physically. This repository integration is **not deployed or scheduled in production**. Installation/Modbus verification is not EMS promotion.

## Authority and physical network

- **AlphaESS** is the only autonomous realtime charge/discharge optimizer and BMS/safety authority. Keep its existing P1 meter and reserve policy.
- **HomeWizard P1** remains the household grid import/export authority; AlphaESS battery observations must not overwrite P1 or be interpreted as solar generation.
- **Raspberry Pi** owns local Modbus observation and later analysis; **Homey** is not a second battery controller.
- **Victron Cerbo GX / VM-3P75CT** independently observe the shared three-phase shed feeder, not battery power in isolation.
- Local Modbus TCP has been verified through the VitaPower's *physical Ethernet port*, bridged via the existing U6 Lite wireless mesh/PoE injector to the home LAN. The wifi communication module's address did not expose port 502.
- Use **one Pi-owned Modbus client** only; rapid new TCP connections sometimes return Connection refused.

Private host addresses and any future secrets belong in host-local settings, **never** in the public repository. Do not publish battery serials, owner identifiers, network inventory or household telemetry to GitHub.

## Confirmed read-only register map

Register definitions: *AlphaESS - Alpha Micro Modbus Register Reference*, pp. 3–9. Firmware on the physical device was observed as inverter V3.05.011 / EMS V1.01.24CFU. Not every field in the general Alpha Micro document is necessarily valid on this firmware.

| Hex register | Metric | Scale / meaning | Verified evidence |
| --- | --- | --- | --- |
| 0102 | SOC | 0.1% | exact Energy Life match: 61.2% |
| 0118 | Battery num | count | 2 |
| 0119 | Battery capacity | 0.1 kWh | 8.0 kWh nominal |
| 011B | SOH | 0.1% | BMS reported 100%, not measured usable capacity |
| 0120–0121 | Charge energy | unsigned 32, 0.1 kWh | 44.4 kWh reported |
| 0122–0123 | Discharge energy | unsigned 32, 0.1 kWh | 38.7 → 39.2 kWh while discharging |
| 0124–0125 | Charge-from-grid energy | unsigned 32, 0.1 kWh | **UNVERIFIED** (49.3 > charge 44.4) |
| 0126 | Battery DC power | signed 16, W; positive discharge | +862 W |
| 040C–040D | Inverter total AC power | signed 32, W | +798 W vs ~800 W Energy Life two minutes later |

The normal (high-word first) 32-bit word order is plausible; swapped-word interpretations were unrealistic. AC-power sign while **charging** and device cumulative counter reset behaviour still require explicit testing.

The DC charge/discharge counters are not verified AC delivered-energy counters. For battery usable AC capacity, use a quality-gated time-integral of signed AC power over a measured SOC interval **after charge-direction verification**. A 100% SOH reading does not prove 8 kWh usable AC capacity.

## Interface implementation

Source: services/pi/integrations/alphaess/collect_readonly.py

- Protocol **Modbus TCP unit 85, function 03 only**; no Modbus writes or device-control API. V0.2 supplies disabled-by-default systemd units.
- Reads 0x0102 (37 registers) and 0x040C (2 registers) on **one** connection. Missing or invalid replies return unavailable/null data; no last-known data is silently treated as fresh or zero.
- Schema: EMS_PI_ALPHAESS_MODBUS_READONLY_V0.1; eligibleForControl=false, eligibleForHouseBalance=false, controlWrites=false, readOnly=true.
- sampledAtUtc is the **Pi polling time**, not a device-supplied timestamp. quality=OBSERVED_PI_POLL_TIME identifies that limitation.
- gridChargeReportedKWh is visible for diagnosis but excluded from the archive until its semantics are independently confirmed.
- Only opt-in --archive-db appends eight isolated metrics for device key battery_alphaess to the **existing** EMS SQLite database. It creates no extra database or historical reprocessing, is idempotent for the same timestamp, and does not affect existing Homey Core ingest or household-energy computations.

### Manual invocation from repo checkout

Run with a private LAN address resolved on the Pi (placeholder):

~~~bash
python3 services/pi/integrations/alphaess/collect_readonly.py --host YOUR_VITAPOWER_LAN_IP
python3 tests/integrations/alphaess/test_alphaess_readonly.py
~~~

The --archive-db argument is opt-in. First verify the new collector in a one-shot test on the Pi; it writes eight isolated metrics to the existing ems-history.sqlite only when explicitly requested. Archive failure exits nonzero. The --sample-validity-sec option defaults to 60 seconds for manual testing and is 300 seconds for five-minute collection. Missing data is never backfilled or treated as zero.

If the TCP socket refuses a connection, record the failure and retry later as a deliberate separate check rather than creating parallel clients or tight loops. Do not reset the battery or relax safety limits just to get an observation.

## V0.2 controlled installation (no automatic timer enable)

The new source-managed unit files deploy/systemd/ems-alphaess-readonly.service and .timer are installed **disabled by default**. The source/runtime mapping is services/pi/integrations/alphaess/ to /home/jeroen/ems/runtime/integrations/alphaess/; the Pi drift checker validates the mapping.

A guarded **AlphaESS-only** installer, avoiding a full EMS deployment, is provided:

~~~bash
sudo bash deploy/install/install_alphaess_readonly_v0_2.sh
~~~

The installer checks a clean synced main, runs offline tests, refuses an active AlphaESS service/timer, backs up existing AlphaESS installation, then copies only AlphaESS source and units. It does not start or enable a timer, does not create a P1/EV/Homey control path and does not include a host address.

An operator separately creates private /etc/ems/alphaess-readonly.env with ALPHAESS_HOST set to the LAN address (do not commit the IP). The oneshot service runs with User=jeroen and EnvironmentFile set to that host-private file; it writes eight device-scoped observations into the existing ems-history.sqlite and uses a maximum validity of 300 seconds. It is not an authoritative P1, PV or household-accounting input, and no battery reserve/setpoint can be changed.

**Commissioning gate:** perform one intentional service execution and confirm both output and actual SQLite row counts, then verify the existing history builder and Homey/P1 chain remain healthy. Only then can an operator separately choose to enable the five-minute timer. A failed Modbus connection or archive is never silently retried. The battery minimum SOC remains an autonomous AlphaESS setting (currently 10%).

## V0.3 EMS Live battery presentation (separate observation only)

The additional endpoint /web/live/battery is implemented in the already existing
services/pi/api/web-data/server.py, not in the physical battery controller.
It reads only the freshest complete eight-measurement AlphaESS record from the
existing ems-history.sqlite, uses the collector's maximum 300-second validity,
and returns explicit STALE/PARTIAL/UNAVAILABLE with null measurements otherwise.
The private Live page adds a separate SOC / observed AC power / battery counter
panel. No P1/PV/house figures or planner inputs are modified. Charging AC sign,
usable AC capacity and net-grid energy attribution remain unverified.

Installation is separate from battery-history collection and requires deliberately
updating the existing read-only Web Data API and Live assets. The narrow installer
`deploy/install/install_alphaess_live_v0_3.sh` runs in preflight-only mode by
default; an operator must separately pass --apply after verifying deployed files
match the prior Git source. It refuses divergent deployed files rather than
overwriting them with a general rsync; it backs up touched files and restarts
ONLY the read-only Web Data API, not Homey, Caddy or the AlphaESS timer.
The 14 November 2026 Pi install was validated by HTTP 200 /web/state/current
and FRESH /web/live/battery (10.8% SOC). An immediate post-restart curl
previously returned connection refused while systemd already showed ACTIVE.
The guarded installer now waits up to 20 bounded checks for HTTP readiness
on both routes and validates the battery schema/status before reporting PASS.
A missing HTTP listener or invalid API response triggers the existing targeted
rollback, followed by verification that the restored core API is HTTP-responsive.
It does not require battery status FRESH: stale/offline raw evidence is allowed
to be honestly reported as a 200 with null measurements.
Verify /web/live/battery returns status FRESH or an honest non-fresh status
and that the existing /web/state/current and P1/EV controls are unaffected.

## Controlled future commissioning

1. Review this PR as one atomic change on main, run targeted tests, repository gate and architecture gate. No failed CI gate may be bypassed.
2. Confirm source ↔ deployed Pi branch, uncommitted changes and drift before *any* deployment.
3. After approval, add an explicit source-to-runtime mapping, safe backup, drift check and optional disabled-by-default systemd timer/service in a **separate** controlled release. A GitHub merge does not deploy to the Pi.
4. Run sustained read-only tests for reconnect contention, charging-direction sign, AC energy integration, counter monotonicity and fault/temperature evidence. Missing data remains UNKNOWN and does not enter the planner.
5. Evaluate separately whether read-only evidence may enter household-energy accounting. The existing import + PV - export derivation is not sufficient to distinguish battery charging and discharging from genuine end-use consumption.
6. Any future strategic dispatch is a **different**, explicitly approved boundary with a sole owner, write gate, bounded priorities, safe SoC reserve, watchdog and autonomous fallback. This V0.1 contains **no writes**.

## Related governance

- docs/architecture/CURRENT-EMS-STATE.md — current battery boundary.
- docs/architecture/repository-structure.md — touch-it/place-it.
- docs/architecture/diagnostic-source-of-truth.md — diagnostic authority.
- CONTRIBUTING.md — atomic release + risk-driven regression.

## V0.2 cell temperature history extension (16 November 2026; proposed)

The existing 37-register FC03 battery block already includes 0x010D (minimum cell temperature) and 0x0110 (maximum cell temperature), both signed 16-bit, 0.1 °C per unit. Add `cellTempMinC` and `cellTempMaxC` to the existing read-only decode and archive them as `battery_cell_temp_min_c` and `battery_cell_temp_max_c` in the same `ems-history.sqlite` / `battery_alphaess` source. No new Modbus request, timer, service, connection, control path or additional database. Implausible or inverted temperatures fail closed; no backfill. Tests cover decoding, bounds and idempotent archiving.

The user's 2026-11-16 read-only manual reading returned 16.0 °C min, 20.0 °C max at 10.8% SOC. These readings do not retrospectively establish cell temperature during prior charge pulses. Minimum-SOC reserve recharge is a hypothesis supported by an external owner report, not a confirmed diagnosis for this unit; the monitored temperature series allows future analysis. Keep AlphaESS sole battery-control authority.


## V0.3 read-only BMS diagnostics (9 December 2026; source candidate)

The existing collector reads 0x0100–0x012D (46 registers) and the unchanged AC pair at 0x040C on one connection: two FC03 requests at the existing five-minute cadence. A one-shot FC03 observation on the installed two-module unit returned plausible diagnostics. Cross-reference: [external VitaPower Modbus map](https://github.com/onsmam/HA-Alphaess-vitapower/blob/main/docs/VITAPOWER_MODBUS.md). The existing additive snapshot contract and ten base archive metrics are preserved. Twelve optional source-reported diagnostic metrics are added:

| Metric | Decode |
| --- | --- |
| `battery_reported_voltage_v` | `gauge(0x0100, 10, minimum=1)` |
| `battery_cell_voltage_min_v` | `min_mv / 1000 if valid_voltages else None` |
| `battery_cell_voltage_max_v` | `max_mv / 1000 if valid_voltages else None` |
| `battery_cell_temp_min_module_id` | `module_id(0x010B)` |
| `battery_cell_temp_max_module_id` | `module_id(0x010E)` |
| `battery_bms_max_charge_current_a` | `gauge(0x0111, 10)` |
| `battery_bms_max_discharge_current_a` | `gauge(0x0112, 10)` |
| `battery_bms_version_raw` | `gauge(0x0115, minimum=1)` |
| `battery_bms_warning_mask` | `unsigned32(reg(0x011C), reg(0x011D))` |
| `battery_bms_fault_mask` | `unsigned32(reg(0x011E), reg(0x011F))` |
| `battery_bms_max_charge_power_w` | `gauge(0x012C)` |
| `battery_bms_max_discharge_power_w` | `gauge(0x012D)` |

Invalid optional gauges/cell extrema or out-of-range module IDs are omitted rather than zero-filled; a genuine zero limit is retained. Raw warning/fault masks are not interpreted. Temperature module IDs identify system-wide extrema, not separate module temperatures. Reported aggregate voltage is not topology proof; BMS DC power limits are not AC headroom. The one-shot observation does not establish a temperature curve or explain historical export. No backfill. The uncertain 0x0124 counter stays unarchived. No new client, service, timer, control path, API field, planner input or household-balance input. Existing Live API ignores additional archive fields. AlphaESS retains sole autonomous control. Existing targeted installer and deploy/drift paths remain valid. Source candidate only, not deployed; require green CI and clean synced Pi main, targeted backup, existing timer lifecycle and actual archive verification before promotion.

### Planner reference — minimum cell temperature and charging limits (24–25 December 2026)

For the two-module 8 kWh VitaPower 3600 AC, use the coldest cell
(`battery_cell_temp_min_c`, 0x010D) to interpret the observed BMS charge
limit (`battery_bms_max_charge_power_w`, 0x012C) in shadow analysis.

| Minimum cell temperature | Observed BMS charge limit (DC) | Expected maximum AC input |
| --- | ---: | ---: |
| 13–14 °C | ~1,600 W | About 1,600 W |
| 15 °C | ~4,000 W | Up to 3,680 W (inverter ceiling) |

During the 50 W charging trial at low SOC, the reported limit rose as the
minimum cell temperature went from 14 to 15 °C and fell again at 14 °C.
The trial measured the BMS limit. Maximum AC input remains unverified under
load. Do not extrapolate to other temperatures or SOC ranges.

Prefer a fresh, valid BMS reading, including zero. If it is unavailable,
keep the limit unknown. The table provides no AC headroom guarantee and
does not authorize dispatch or change AlphaESS control.
