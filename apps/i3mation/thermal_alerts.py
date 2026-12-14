"""Notify-only temperature monitor with independent state per allowlisted sensor."""
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import tempfile

from checks import thermal_sample


@dataclass(frozen=True)
class Rule:
    device: str
    sensor: str
    label: str
    hot: float = 85
    cool: float = 80

    @property
    def key(self):
        return self.device + "|" + self.sensor


RULES = (
    Rule("proxmox", "hwmon/coretemp/@@sensor.cpu@@/temp1", "Proxmox CPU package"),
    Rule("linux", "hwmon/coretemp/@@sensor.cpu@@/temp1", "Linux CPU package"),
    Rule("workstation", "hwmon/coretemp/@@sensor.cpu@@/temp1", "Workstation CPU package"),
    Rule("pi", "thermal/cpu-thermal", "Pi CPU", 80, 75),
    Rule("proxmox", "hwmon/nvme/@@sensor.host_nvme@@/temp1", "Proxmox NVMe", 70, 65),
    Rule("linux", "hwmon/nvme/@@sensor.linux_nvme@@/temp1", "Linux NVMe", 70, 65),
    Rule("workstation", "hwmon/nvme/@@sensor.workstation_nvme@@/temp1", "Workstation NVMe", 70, 65),
)
MAX_AGE = 95
MAX_GAP = 270
HOT_DWELL = 180
COOL_DWELL = 180
SAME_SAMPLE_TOLERANCE = 2  # LAPI supplies integer age, not an exact sample timestamp.


def sample(data, rule, now):
    host = data.get(rule.device) if isinstance(data, dict) else None
    if not isinstance(host, dict):
        return None, None
    age = host.get("age_s")
    if host.get("state") != "online" or type(age) is not int or not 0 <= age <= MAX_AGE:
        return None, None
    _, value = thermal_sample(host, rule.sensor)
    return value, now - age


def step(rule, record, value, observed, now):
    """Advance one sensor; return a prospective transition until delivery succeeds."""
    if value is None:
        record.update(pending=None, since=None)
        return None

    active = record.get("active", False)
    desired = "cool" if active and value <= rule.cool else "hot" if not active and value >= rule.hot else None
    if desired is None:
        record.update(pending=None, since=None)
        return None

    last = record.get("sample")
    last_run = record.get("run")
    if last is None or last_run is None or not 0 <= now-last_run <= MAX_GAP or observed-last > MAX_GAP or observed < last-SAME_SAMPLE_TOLERANCE:
        record.update(sample=observed, run=now, pending=desired, since=observed)
        return None
    if observed <= last+SAME_SAMPLE_TOLERANCE:
        # Re-reading the same telemetry doesn't establish either dwell or recovery.
        return None
    since = record["since"] if record.get("pending") == desired else observed
    record.update(sample=observed, run=now, pending=desired, since=since)
    dwell = COOL_DWELL if desired == "cool" else HOT_DWELL
    if observed-since >= dwell:
        return desired
    return None


def _save(path, records):
    fd, tmp = tempfile.mkstemp(prefix=path.name+".", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(records, out, separators=(",", ":"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def run(preview, call, now, notify, *, state_dir, rules=None):
    selected = RULES if rules is None else rules
    stamp = now.timestamp()
    try:
        data = call("lab", "metrics")
    except Exception:
        data = None
    readings = [(rule, *sample(data, rule, stamp)) for rule in selected]
    unknown = sum(value is None for _, value, _ in readings)
    high = sum(value is not None and value >= rule.hot for rule, value, _ in readings)
    status = f"Thermal monitor: {len(readings)-unknown}/{len(readings)} fresh; {high} high; {unknown} unavailable"
    if preview:
        return status + "; no notification sent"
    state_dir = Path(state_dir)
    path = state_dir / "monitor-thermal.json"
    with (state_dir / "monitor-thermal.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            records = json.loads(path.read_text())
        except FileNotFoundError:
            records = {}
        changes = []
        for rule, value, observed in readings:
            record = records.setdefault(rule.key, {})
            event = step(rule, record, value, observed, stamp)
            if event:
                changes.append((rule, value, event))
        if changes:
            lines = []
            for rule, value, event in changes:
                clause = f"stayed at or above {rule.hot:g}°C" if event == "hot" else f"cooled to {rule.cool:g}°C or below"
                lines.append(f"{'⚠️' if event == 'hot' else '✅'} {rule.label}: {value:g}°C ({clause})")
            has_hot = any(event == "hot" for _, _, event in changes)
            try:
                notify("\n".join(lines), "alert" if has_hot else "recovery", heading="🌡️ Lab temperatures")
            except Exception:
                _save(path, records)
                raise
            for rule, _, event in changes:
                records[rule.key].update(active=event=="hot", pending=None, since=None)
        _save(path, records)
    return status
