#!/usr/bin/env bash
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="/home/jeroen/ems/runtime"
SOURCE="$REPO/src/pi/ems-runtime"
TARGET_HISTORY_SOURCE="$REPO/services/pi/history"
TARGET_HISTORY_RUNTIME="$RUNTIME/history"
TARGET_FORECAST_SOURCE="$REPO/services/pi/forecast"
TARGET_FORECAST_RUNTIME="$RUNTIME/forecast"

TARGET_WW_SOURCE="$REPO/services/pi/planner/warm-water"
TARGET_WW_RUNTIME="$RUNTIME/planner/warm-water"
TARGET_HONEYWELL_SOURCE="$REPO/services/pi/integrations/honeywell"
TARGET_HONEYWELL_RUNTIME="$RUNTIME/tools/honeywell"
TARGET_HOMEY_INGRESS_SOURCE="$REPO/services/pi/integrations/homey/ingress"
TARGET_HOMEY_EGRESS_SOURCE="$REPO/services/pi/integrations/homey/egress"
TARGET_HOMEY_EGRESS_RUNTIME="$RUNTIME/homey-deploy"
TARGET_STATUS_SOURCE="$REPO/services/pi/api/status"
TARGET_STATUS_RUNTIME="$RUNTIME/status-api"
TARGET_WEB_DATA_SOURCE="$REPO/services/pi/api/web-data"
TARGET_WEB_DATA_RUNTIME="$RUNTIME/web-data-api"
TARGET_ANALYSIS_SOURCE="$REPO/services/pi/api/analysis"
TARGET_ANALYSIS_RUNTIME="$RUNTIME/analysis-api"
TARGET_HEALTH_SOURCE="$REPO/services/pi/health"
TARGET_HEALTH_RUNTIME="$RUNTIME/health"
TARGET_ALPHAESS_SOURCE="$REPO/services/pi/integrations/alphaess"
TARGET_ALPHAESS_RUNTIME="$RUNTIME/integrations/alphaess"
PERFORMANCE_COMMAND="/usr/local/bin/ems-performance"
HEALTH_COMMAND="/usr/local/bin/ems-health"
SYSTEMD="$REPO/deploy/systemd"
INSTALLED_SYSTEMD="/etc/systemd/system"
CADDY_DROPIN_SOURCE="$REPO/deploy/systemd-dropins/caddy.service.d/10-tailscale-retry.conf"
CADDY_DROPIN_TARGET="/etc/systemd/system/caddy.service.d/10-tailscale-retry.conf"
RETIRED_FORECAST_UNITS=(
    "ems-weather-forecast.timer"
    "ems-weather-forecast.service"
    "ems-pv-forecast.timer"
    "ems-pv-forecast.service"
)

# Local command.path is intentionally retained; only network fetch units are retired.
RETIRED_EV_DEADLINE_FETCH_UNITS=(
    "ems-ev-deadline-command.timer"
    "ems-ev-deadline-command.service"
)

echo "=== EMS PI DRIFT CHECK ==="
echo "Repo:      $REPO"
echo "Source:    $SOURCE"
echo "History:   $TARGET_HISTORY_SOURCE"
echo "Forecast:  $TARGET_FORECAST_SOURCE"
echo "WW planner:$TARGET_WW_SOURCE"
echo "Honeywell: $TARGET_HONEYWELL_SOURCE"
echo "Homey in:  $TARGET_HOMEY_INGRESS_SOURCE"
echo "Homey out: $TARGET_HOMEY_EGRESS_SOURCE"
echo "Status API:$TARGET_STATUS_SOURCE"
echo "Web API:   $TARGET_WEB_DATA_SOURCE"
echo "AI API:    $TARGET_ANALYSIS_SOURCE"
echo "Health:    $TARGET_HEALTH_SOURCE"
echo "AlphaESS:  $TARGET_ALPHAESS_SOURCE"
echo "Runtime:   $RUNTIME"
echo

FAIL=0

echo "=== OPTIONAL INTEGRATION STATE DIRECTORY ==="
for unit in ems-connectlife-oven.service ems-pv-cloud-shadow.service; do
    if [[ -f "$INSTALLED_SYSTEMD/$unit" && ! -d "$RUNTIME/state" ]]; then
        echo "MISSING: $RUNTIME/state required by $unit"
        FAIL=1
    fi
done

echo "=== SOURCE FILES ==="
while IFS= read -r rel; do
    src="$SOURCE/$rel"
    dst="$RUNTIME/$rel"

    if [[ ! -f "$dst" ]]; then
        echo "MISSING: $rel"
        FAIL=1
        continue
    fi

    if ! cmp -s "$src" "$dst"; then
        echo "DRIFT:   $rel"
        FAIL=1
    fi
done < <(
    cd "$SOURCE" && find . -type f \
        -not -path '*/__pycache__/*' \
        -not -name '*.pyc' \
        -printf '%P\n' | sort
)

echo
echo "=== TARGET-STRUCTURE WW PLANNER FILES ==="

if [[ ! -d "$TARGET_WW_RUNTIME" ]]; then
    echo "MISSING: $TARGET_WW_RUNTIME"
    FAIL=1
else
    while IFS= read -r rel; do
        src="$TARGET_WW_SOURCE/$rel"
        dst="$TARGET_WW_RUNTIME/$rel"

        if [[ ! -f "$dst" ]]; then
            echo "MISSING: planner/warm-water/$rel"
            FAIL=1
            continue
        fi

        if ! cmp -s "$src" "$dst"; then
            echo "DRIFT:   planner/warm-water/$rel"
            FAIL=1
        fi
    done < <(
        cd "$TARGET_WW_SOURCE" && find . -type f \
            -not -path '*/__pycache__/*' \
            -not -name '*.pyc' \
            -printf '%P\n' | sort
    )
fi

echo

echo "=== TARGET-STRUCTURE HISTORY FILES ==="
while IFS= read -r rel; do
    src="$TARGET_HISTORY_SOURCE/$rel"
    dst="$TARGET_HISTORY_RUNTIME/$rel"

    if [[ ! -f "$dst" ]]; then
        echo "MISSING: history/$rel"
        FAIL=1
        continue
    fi

    if ! cmp -s "$src" "$dst"; then
        echo "DRIFT:   history/$rel"
        FAIL=1
    fi
done < <(
    cd "$TARGET_HISTORY_SOURCE" && find . -type f \
        -not -path '*/__pycache__/*' \
        -not -name '*.pyc' \
        -printf '%P\n' | sort
)

echo
echo "=== TARGET-STRUCTURE FORECAST FILES ==="
if [[ ! -d "$TARGET_FORECAST_RUNTIME" ]]; then
    echo "MISSING: $TARGET_FORECAST_RUNTIME"
    FAIL=1
else
    while IFS= read -r rel; do
        src="$TARGET_FORECAST_SOURCE/$rel"
        dst="$TARGET_FORECAST_RUNTIME/$rel"

        if [[ ! -f "$dst" ]]; then
            echo "MISSING: forecast/$rel"
            FAIL=1
            continue
        fi

        if ! cmp -s "$src" "$dst"; then
            echo "DRIFT:   forecast/$rel"
            FAIL=1
        fi
    done < <(
        cd "$TARGET_FORECAST_SOURCE" && find . -type f \
            -not -path '*/__pycache__/*' \
            -not -name '*.pyc' \
            -printf '%P\n' | sort
    )
fi

echo
echo "=== TARGET-STRUCTURE HONEYWELL FILES ==="
if [[ ! -d "$TARGET_HONEYWELL_RUNTIME" ]]; then
    echo "MISSING: $TARGET_HONEYWELL_RUNTIME"
    FAIL=1
else
    while IFS= read -r rel; do
        src="$TARGET_HONEYWELL_SOURCE/$rel"
        dst="$TARGET_HONEYWELL_RUNTIME/$rel"

        if [[ ! -f "$dst" ]]; then
            echo "MISSING: tools/honeywell/$rel"
            FAIL=1
            continue
        fi

        if ! cmp -s "$src" "$dst"; then
            echo "DRIFT:   tools/honeywell/$rel"
            FAIL=1
        fi
    done < <(
        cd "$TARGET_HONEYWELL_SOURCE" && find . -type f \
            -not -path './.venv/*' \
            -not -path './cache/*' \
            -not -path './output/*' \
            -not -path './config/account.env' \
            -not -path '*/__pycache__/*' \
            -not -name '*.pyc' \
            -printf '%P\n' | sort
    )
fi

echo
echo "=== TARGET-STRUCTURE HOMEY INGRESS FILES ==="
for rel in state_ingest.py ev_control_ingest.py quooker_evidence_ingest.py; do
    src="$TARGET_HOMEY_INGRESS_SOURCE/$rel"
    dst="$TARGET_STATUS_RUNTIME/$rel"
    if [[ ! -f "$src" ]]; then
        echo "MISSING: Homey ingress source $src"
        FAIL=1
        continue
    fi
    if [[ ! -f "$dst" ]]; then
        echo "MISSING: status-api/$rel"
        FAIL=1
        continue
    fi
    if ! cmp -s "$src" "$dst"; then
        echo "DRIFT:   status-api/$rel"
        FAIL=1
    fi
done

echo
echo "=== TARGET-STRUCTURE HOMEY EGRESS FILES ==="
if [[ ! -d "$TARGET_HOMEY_EGRESS_RUNTIME" ]]; then
    echo "MISSING: $TARGET_HOMEY_EGRESS_RUNTIME"
    FAIL=1
else
    while IFS= read -r rel; do
        src="$TARGET_HOMEY_EGRESS_SOURCE/$rel"
        dst="$TARGET_HOMEY_EGRESS_RUNTIME/$rel"

        if [[ ! -f "$dst" ]]; then
            echo "MISSING: homey-deploy/$rel"
            FAIL=1
            continue
        fi

        if ! cmp -s "$src" "$dst"; then
            echo "DRIFT:   homey-deploy/$rel"
            FAIL=1
        fi
    done < <(
        cd "$TARGET_HOMEY_EGRESS_SOURCE" && find . -type f \
            -not -path '*/__pycache__/*' \
            -not -name '*.pyc' \
            -printf '%P\n' | sort
    )
fi

echo
echo "=== TARGET-STRUCTURE STATUS API FILES ==="
if [[ ! -d "$TARGET_STATUS_RUNTIME" ]]; then
    echo "MISSING: $TARGET_STATUS_RUNTIME"
    FAIL=1
else
    while IFS= read -r rel; do
        src="$TARGET_STATUS_SOURCE/$rel"
        dst="$TARGET_STATUS_RUNTIME/$rel"

        if [[ ! -f "$dst" ]]; then
            echo "MISSING: status-api/$rel"
            FAIL=1
            continue
        fi

        if ! cmp -s "$src" "$dst"; then
            echo "DRIFT:   status-api/$rel"
            FAIL=1
        fi
    done < <(
        cd "$TARGET_STATUS_SOURCE" && find . -type f \
            -not -path '*/__pycache__/*' \
            -not -name '*.pyc' \
            -printf '%P\n' | sort
    )
fi

echo
echo
echo "=== TARGET-STRUCTURE WEB DATA API FILES ==="
if [[ ! -d "$TARGET_WEB_DATA_RUNTIME" ]]; then
    echo "MISSING: $TARGET_WEB_DATA_RUNTIME"
    FAIL=1
else
    while IFS= read -r rel; do
        src="$TARGET_WEB_DATA_SOURCE/$rel"
        dst="$TARGET_WEB_DATA_RUNTIME/$rel"
        if [[ ! -f "$dst" ]]; then
            echo "MISSING: web-data-api/$rel"
            FAIL=1
            continue
        fi
        if ! cmp -s "$src" "$dst"; then
            echo "DRIFT:   web-data-api/$rel"
            FAIL=1
        fi
    done < <(
        cd "$TARGET_WEB_DATA_SOURCE" && find . -type f \
            -not -path '*/__pycache__/*' \
            -not -name '*.pyc' \
            -printf '%P\n' | sort
    )
fi

echo
echo "=== TARGET-STRUCTURE AI ANALYSIS API FILES ==="
if [[ ! -d "$TARGET_ANALYSIS_RUNTIME" ]]; then
    echo "MISSING: $TARGET_ANALYSIS_RUNTIME"
    FAIL=1
else
    while IFS= read -r rel; do
        src="$TARGET_ANALYSIS_SOURCE/$rel"
        dst="$TARGET_ANALYSIS_RUNTIME/$rel"
        if [[ ! -f "$dst" ]]; then
            echo "MISSING: analysis-api/$rel"
            FAIL=1
            continue
        fi
        if ! cmp -s "$src" "$dst"; then
            echo "DRIFT:   analysis-api/$rel"
            FAIL=1
        fi
    done < <(
        cd "$TARGET_ANALYSIS_SOURCE" && find . -type f \
            -not -path '*/__pycache__/*' \
            -not -name '*.pyc' \
            -printf '%P\n' | sort
    )
fi

echo
echo "=== TARGET-STRUCTURE HEALTH FILES ==="
if [[ ! -d "$TARGET_HEALTH_RUNTIME" ]]; then
    echo "MISSING: $TARGET_HEALTH_RUNTIME"
    FAIL=1
else
    while IFS= read -r rel; do
        src="$TARGET_HEALTH_SOURCE/$rel"
        dst="$TARGET_HEALTH_RUNTIME/$rel"
        if [[ ! -f "$dst" ]]; then
            echo "MISSING: health/$rel"
            FAIL=1
            continue
        fi
        if ! cmp -s "$src" "$dst"; then
            echo "DRIFT:   health/$rel"
            FAIL=1
        fi
    done < <(
        cd "$TARGET_HEALTH_SOURCE" && find . -type f \
            -not -path '*/__pycache__/*' \
            -not -name '*.pyc' \
            -printf '%P\n' | sort
    )
fi

echo "=== TARGET-STRUCTURE ALPHAESS FILES ==="
if [[ ! -d "$TARGET_ALPHAESS_RUNTIME" ]]; then
    echo "MISSING: $TARGET_ALPHAESS_RUNTIME"
    FAIL=1
else
    while IFS= read -r rel; do
        src="$TARGET_ALPHAESS_SOURCE/$rel"
        dst="$TARGET_ALPHAESS_RUNTIME/$rel"
        if [[ ! -f "$dst" ]]; then
            echo "MISSING: alphaess/$rel"
            FAIL=1
        elif ! cmp -s "$src" "$dst"; then
            echo "DRIFT: alphaess/$rel"
            FAIL=1
        fi
    done < <(cd "$TARGET_ALPHAESS_SOURCE" && find . -type f \
        -not -path '*/__pycache__/*' -not -name '*.pyc' -printf '%P\n' | sort)
fi
echo "=== EMS PERFORMANCE COMMAND ==="
if [[ ! -L "$PERFORMANCE_COMMAND" ]]; then
    echo "MISSING: $PERFORMANCE_COMMAND symlink"
    FAIL=1
elif [[ "$(readlink -f "$PERFORMANCE_COMMAND")" != "$TARGET_HISTORY_RUNTIME/ems_performance.py" ]]; then
    echo "DRIFT:   $PERFORMANCE_COMMAND -> $(readlink -f "$PERFORMANCE_COMMAND")"
    FAIL=1
elif [[ ! -x "$TARGET_HISTORY_RUNTIME/ems_performance.py" ]]; then
    echo "NOT EXECUTABLE: $TARGET_HISTORY_RUNTIME/ems_performance.py"
    FAIL=1
else
    echo "PASS: ems-performance command installed"
fi

echo
echo "=== EMS HEALTH COMMAND ==="
if [[ ! -L "$HEALTH_COMMAND" ]]; then
    echo "MISSING: $HEALTH_COMMAND symlink"
    FAIL=1
elif [[ "$(readlink -f "$HEALTH_COMMAND")" != "$TARGET_HEALTH_RUNTIME/ems_health.py" ]]; then
    echo "DRIFT:   $HEALTH_COMMAND -> $(readlink -f "$HEALTH_COMMAND")"
    FAIL=1
elif [[ ! -x "$TARGET_HEALTH_RUNTIME/ems_health.py" ]]; then
    echo "NOT EXECUTABLE: $TARGET_HEALTH_RUNTIME/ems_health.py"
    FAIL=1
else
    echo "PASS: ems-health command installed"
fi

echo
echo "=== SYSTEMD FILES ==="
for src in "$SYSTEMD"/*; do
    name="$(basename "$src")"
    dst="/etc/systemd/system/$name"

    if [[ ! -f "$dst" ]]; then
        echo "MISSING: $name"
        FAIL=1
        continue
    fi

    if ! cmp -s "$src" "$dst"; then
        echo "DRIFT:   $name"
        FAIL=1
    fi
done

echo
echo "=== CADDY TAILSCALE RETRY DROP-IN ==="
if [[ ! -f "$CADDY_DROPIN_TARGET" ]]; then
    echo "MISSING: $CADDY_DROPIN_TARGET"
    FAIL=1
elif ! cmp -s "$CADDY_DROPIN_SOURCE" "$CADDY_DROPIN_TARGET"; then
    echo "DRIFT:   $CADDY_DROPIN_TARGET"
    FAIL=1
else
    echo "PASS: Caddy Tailscale retry drop-in matches Git source"
fi

echo
echo "=== RETIRED FORECAST SYSTEMD UNITS ==="
for unit in "${RETIRED_FORECAST_UNITS[@]}"; do
    if [[ -e "/etc/systemd/system/$unit" ]]; then
        echo "STALE RETIRED UNIT: $unit"
        FAIL=1
    else
        echo "PASS: retired unit absent: $unit"
    fi
done

echo "=== RETIRED GITHUB EV FETCH UNITS ==="
for unit in "${RETIRED_EV_DEADLINE_FETCH_UNITS[@]}"; do
    if [[ -e "/etc/systemd/system/$unit" ]]; then
        echo "STALE RETIRED UNIT: $unit"
        FAIL=1
    else
        echo "PASS: retired unit absent: $unit"
    fi
done

echo
if [[ "$FAIL" -eq 0 ]]; then
    echo "PASS: EMS Pi runtime matches Git source"
    exit 0
else
    echo "FAIL: EMS Pi runtime drift detected"
    exit 1
fi
