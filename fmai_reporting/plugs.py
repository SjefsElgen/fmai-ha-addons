"""Local socket evidence. No broker subscription, cloud journal or extra timer."""
from collections import Counter
import math
import re
import uuid

CLUSTER = "haElectricalMeasurement"
CHANNELS = {"power": ("activePower", 1291, 0x29, 5),
            "current": ("rmsCurrent", 1288, 0x21, 10)}
SIX_HOURS = 21600000
DAY = 4*SIX_HOURS
# Only the confirmed Sonoff interval targets. SP08 is observe-only after
# conflicting field cadence. Never infer a scale from Z2M display rounding.
REFERENCE = {"SP05", "SP08", "SP09"}
REPAIRABLE = {"SP05", "SP09"}
# Populate from verified model documentation and physical scaling reads only.
# Key: vendor, model, firmware, channel. Empty during observation pilot.
VERIFIED_SCALES = {}


def integer(x):
    return type(x) is int and 0 <= x <= 65535


def discover(state, devices, now):
    previous = state.get("plugs", {})
    out = {}
    names = Counter(d.get("friendly_name") for d in devices)
    ids = Counter(d.get("ieee_address") for d in devices)
    for d in devices:
        name, address = d.get("friendly_name"), d.get("ieee_address")
        if (not re.fullmatch(r"SP0[12456789]|SP10", name or "") or names[name] != 1
                or not re.fullmatch("0x[0-9a-f]{16}", address or "") or ids[address] != 1):
            continue
        ep = (d.get("endpoints") or {}).get("1") or {}
        definition = d.get("definition") or {}
        identity = dict(ieee=address[2:], name=name, model=definition.get("model"),
                        firmware=d.get("software_build_id"), vendor=definition.get("vendor"),
                        endpoint=1)
        row = previous.get(name, {})
        if any(row.get(k) != v for k, v in identity.items()):
            row = dict(**identity, channels={}, since=now)
        row["ready"] = bool(not d.get("disabled") and d.get("supported") is True
                            and d.get("interview_completed") is True and d.get("type") == "Router"
                            and CLUSTER in (ep.get("clusters") or {}).get("input", []))
        for metric, (attr, number, _, raw) in CHANNELS.items():
            ch = row["channels"].setdefault(metric, {"due": now + SIX_HOURS})
            ch["desired"] = [60, 120, raw] if name in REFERENCE and row["firmware"] == "2.0.2" and str(row["vendor"]).upper() == "SONOFF" else None
            configs = [c for c in ep.get("configured_reportings", [])
                       if c.get("cluster") == CLUSTER and c.get("attribute") in (attr, number)]
            cache = [configs[0].get(k) for k in ("minimum_report_interval", "maximum_report_interval", "reportable_change")] if len(configs) == 1 else None
            if cache != ch.get("cache") or not row["ready"]:
                ch.pop("confirm", None)
                ch["cache"] = cache
        out[name] = row
    state["plugs"] = out
    return out


def observe(row, body, meta, now):
    # Sequence identity is independent of last_seen and display precision.
    seq = int(meta["sequence"])
    if row.get("epoch") == meta["epoch"] and seq <= row.get("sequence", -1):
        return False
    row.update(epoch=meta["epoch"], sequence=seq, last_publication=now,
               publications=row.get("publications", 0)+1)
    fields = ("power", "current", "voltage", "energy", "state")
    if not all(type(body.get(k)) in (float, int) and math.isfinite(body[k]) for k in fields[:-1]) or body.get("state") not in ("ON", "OFF"):
        row["incomplete"] = row.get("incomplete", 0)+1
        return False
    vector = [body[k] for k in fields]
    if row.get("vector") == vector:
        row["same_vector"] = row.get("same_vector", 0)+1
    row["vector"] = vector
    for metric, ch in row["channels"].items():
        if ch.get("value") == body[metric]:
            continue
        if "changed" in ch:
            gap = now-ch["changed"]
            ch["changes"] = ch.get("changes", 0)+1
            ch["last_gap_ms"] = gap
            ch["rapid"] = ch.get("rapid", 0)+1 if 0 < gap < 55000 else 0
            if ch["rapid"] >= 4:
                ch["fast_changes_at"] = now
        ch.update(value=body[metric], changed=now)
    return True


def pinned(row, pin):
    return bool(row["ready"] and row["firmware"] and row["model"] and pin
                and all(row[k] == pin.get(k) for k in ("name", "model", "firmware", "ieee", "vendor"))
                and pin.get("endpoint") == row["endpoint"] == 1)


def request(row, metric, pin, now):
    """Caller supplies private installation pins. No pin means no radio."""
    if not pinned(row, pin):
        return None
    ch = row["channels"][metric]
    if now < ch["due"] or ch.get("unsupported"):
        return None
    attr, _, _, raw = CHANNELS[metric]
    cmd = dict(id="0x"+row["ieee"], endpoint=1, cluster=CLUSTER, transaction=uuid.uuid4().hex)
    # A profile requires independent multiplier/divisor evidence. The raw
    # threshold must already match. Never repair cadence or a cache value.
    confirm = ch.pop("confirm", None)
    scale = pin.get(metric+"_scale")
    if (confirm and 0 <= now-confirm <= 60000 and ch.get("verified_at") == confirm
            and row["name"] in REPAIRABLE and ch["desired"] == [60,120,raw]
            and ch.get("actual") == [1,1800,raw] and pin.get("repair") is True
            and scale == VERIFIED_SCALES.get((row["vendor"], row["model"], row["firmware"], metric))
            and type(scale) is str and re.fullmatch(r"[1-9][0-9]{0,4}/[1-9][0-9]{0,4}", scale)
            and now-ch.get("last_write", 0) >= DAY and not ch.get("blocked")
            and now-ch.get("fast_changes_at", 0) >= SIX_HOURS):
        ch.update(last_write=now, blocked=True, due=now+30000)
        cmd.update(attribute=attr, minimum_report_interval=60,
                   maximum_report_interval=120, reportable_change=raw)
        return "configure", cmd
    cmd["configs"] = [dict(attribute=attr)]
    ch["due"] = now+SIX_HOURS
    return "read", cmd


def response(row, metric, op, body, now):
    """Called only after matching the live transaction and deadline."""
    ch = row["channels"][metric]
    ch.pop("confirm", None)
    ch["due"] = now+60000 if op == "configure" else now+SIX_HOURS
    ch["error"] = "unconfirmed"
    data = body.get("data")
    if (body.get("status") != "ok" or not isinstance(data, dict)
            or data.get("id") != "0x"+row["ieee"] or type(data.get("endpoint")) is not int
            or data["endpoint"] != 1 or data.get("cluster") != CLUSTER):
        return
    attr, number, dtype, raw = CHANNELS[metric]
    if op == "configure":
        # Even a successful response is not a readback.
        if data.get("attribute") == attr:
            ch["due"] = now
        return
    configs = data.get("configs")
    if not isinstance(configs, list) or len(configs) != 1 or not isinstance(configs[0], dict):
        return
    c = configs[0]
    if c.get("direction") != 0 or c.get("attrId") != number:
        return
    if c.get("status") in (0x86, 0x8c, 0x81):
        ch["unsupported"] = True
        return
    actual = [c.get(k) for k in ("minRepIntval", "maxRepIntval", "repChange")]
    if (type(c.get("status")) is not int or c["status"] != 0
            or c.get("dataType") != dtype or not all(map(integer, actual))):
        return
    ch.update(actual=actual, verified_at=now, error=None)
    if not ch["desired"]:
        return
    if actual == ch["desired"]:
        if ch.pop("detected_at", None) is not None:
            ch["matched_at"] = now
        if ch.pop("blocked", False):
            ch["healed_at"] = now
    else:
        ch.setdefault("detected_at", now)
        if (actual == [1,1800,raw] and not ch.get("blocked") and row["name"] in REPAIRABLE
                and (row["vendor"], row["model"], row["firmware"], metric) in VERIFIED_SCALES):
            ch.update(confirm=now, due=now)
