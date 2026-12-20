#!/usr/bin/env python3
"""Exercise the actual deployment guards against the host-state deletion incident."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = (ROOT / "scripts/deploy_ems_pi.sh").read_text()
DRIFT = (ROOT / "scripts/ems_pi_drift_check.sh").read_text()


def section(text, start, end):
    return text.split(start, 1)[1].split(end, 1)[0]


def run(code, **env):
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", code],
        env={**os.environ, **env}, text=True, capture_output=True,
    )


# Every guard must reject a diff addition, but not the diff header or removals.
# Exercise the source's actual shell expressions (five were mis-escaped).
guards = re.findall(r'^if echo "\$([A-Z_]*UNMANAGED)" \| .*; then$', DEPLOY, re.M)
lines = re.findall(r'^if echo "\$[A-Z_]*UNMANAGED" \| .*; then$', DEPLOY, re.M)
assert len(guards) == len(lines) == 9
for name, line in zip(guards, lines):
    code = line + "\n exit 1\nfi\nexit 0"
    assert run(code, **{name: "+++ header\n+unexpected.py\n"}).returncode == 1, name
    assert run(code, **{name: "+++ header\n-removed.py\n"}).returncode == 0, name

inventory = section(
    DEPLOY, 'echo "=== CHECK RUNTIME FOR UNMANAGED FILES ==="',
    'mkdir -p "$TARGET_HISTORY_RUNTIME"',
)
mirror = "rsync -a --delete " + section(
    DEPLOY, "rsync -a --delete ", 'mkdir -p "$TARGET_WW_RUNTIME"'
)
label = 'echo "=== OPTIONAL INTEGRATION STATE DIRECTORY ==="'
deploy_preflight = section(DEPLOY, label, 'echo\nBACKUP=')
drift_preflight = section(DRIFT, label, 'echo "=== SOURCE FILES ==="')

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    source, runtime, units = (root / key for key in ("source", "runtime", "units"))
    for directory in (source, runtime, units):
        directory.mkdir()
    env = {"SOURCE": str(source), "RUNTIME": str(runtime), "INSTALLED_SYSTEMD": str(units)}
    (source / "managed.py").write_text("new\n")
    state = runtime / "state"
    state.mkdir()
    observation = state / "oven-state.json"
    observation.write_text('{"fixture":true}\n')

    # Source inventory ignores host-owned state even when populated; real
    # unmanaged code outside it must still abort the deployment.
    assert run(inventory, **env).returncode == 0
    stray = runtime / "unexpected.py"
    stray.touch()
    assert run(inventory, **env).returncode == 1
    stray.unlink()

    # Always inspect the exact rsync arguments. Execute the real mirror when
    # rsync is present (e.g. the Pi), in disposable directories only.
    argv = run('rsync() { printf "%s\\n" "$@"; }\n' + mirror, **env)
    assert argv.returncode == 0, argv.stderr
    assert "--delete" in argv.stdout.splitlines()
    assert "--exclude=/state/" in argv.stdout.splitlines()
    if shutil.which("rsync"):
        result = run(mirror, **env)
        assert result.returncode == 0, result.stderr
        assert (runtime / "managed.py").read_text() == "new\n"
        assert observation.read_text() == '{"fixture":true}\n'
    else:
        print("NOTE: rsync not installed; exact source-mirror arguments validated")

    # Optional integrations absent: no requirement. With either installed,
    # missing state must fail the deploy preflight and the drift check.
    observation.unlink()
    state.rmdir()
    drift_code = "FAIL=0\n" + drift_preflight + '\nexit "$FAIL"'
    assert run(deploy_preflight, **env).returncode == 0
    assert run(drift_code, **env).returncode == 0
    for unit in ("ems-connectlife-oven.service", "ems-pv-cloud-shadow.service"):
        installed = units / unit
        installed.touch()
        assert run(deploy_preflight, **env).returncode == 1, unit
        assert run(drift_code, **env).returncode == 1, unit
        state.mkdir()
        assert run(deploy_preflight, **env).returncode == 0, unit
        assert run(drift_code, **env).returncode == 0, unit
        state.rmdir()
        installed.unlink()

print("PASS: unmanaged-file guard, host-owned state preservation, optional-unit preflight/drift contract")
