"""Passive counts at the broker boundary, independent of commands and receipts."""
import hashlib
import json
import re

HOUR = 3600000
SKIP = {"__fmai_journal", "last_seen", "linkquality"}


# Report only physical channels, never arbitrary MQTT keys, values or addresses.
CHANNELS = frozenset("""
temperature humidity pressure battery power current voltage energy power_factor
illuminance illuminance_raw illuminance_lux occupancy presence motion contact
water_leak rain rainfall rain_intensity soil_moisture co2 pm25 smoke alarm
""".split())


def channel_counts(row):
    if row is None:
        return None
    counts = [row[k] for k in ("mqtt", "marked", "fresh", "same", "repeated_id", "retained", "dup")]
    return counts + [{k:v for k,v in row["fields"].items() if k in CHANNELS}]


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).digest()


class Traffic:
    def __init__(self, saved, log):
        self.data, self.log = saved, log
        self.topics, self.previous, self.previous_fields = {}, {}, {}
        self.connected = None

    def connect(self, now):
        self.topics.clear()
        self.previous.clear()
        self.previous_fields.clear()
        self.connected = now
        self.previewed = False

    def discover(self, devices, base):
        topics = {}
        for d in devices:
            addr = str(d.get("ieee_address", "")).lower().removeprefix("0x")
            name = d.get("friendly_name")
            if (d.get("type") == "Coordinator" or d.get("disabled") or not name
                    or not re.fullmatch("[0-9a-f]{16}", addr)):
                continue
            model = (d.get("definition") or {}).get("model")
            topics[base+name] = (addr, model, name)
        self.topics = topics
        addresses = {x[0] for x in topics.values()}
        self.previous = {k:v for k,v in self.previous.items() if k in addresses}
        self.previous_fields = {k:v for k,v in self.previous_fields.items() if k in addresses}

    def preview(self, now):
        if self.connected is not None and not self.previewed and now-self.connected >= 120000 and "hour" in self.data:
            self.log("partial", self.summary(self.data["hour"]))
            self.previewed = True

    def rotate(self, now):
        for window, width in (("hour", HOUR), ("day", 24*HOUR)):
            start = now//width*width
            old = self.data.get(window)
            if old and old["start"] >= start:
                continue
            if old:
                old["complete"] = (self.connected is not None and self.connected <= old["start"]
                                   and old["start"] + width == start)
                self.data["last_"+window] = old
                self.log(window, self.summary(old))
                if window == "hour":
                    self.evaluate(old)
                else:
                    # Hour rotates first. Never pair an earlier hour after a gap.
                    hour = self.data.get("last_hour")
                    matched = hour and hour["start"] == start-HOUR and old["start"] == start-width
                    for addr, row in old["devices"].items():
                        end = hour["devices"].get(addr) if matched else None
                        self.log("channels", dict(start=old["start"], complete=old["complete"],
                                                  label=row["label"], model=row["model"],
                                                  day=channel_counts(row), last_hour=channel_counts(end),
                                                  hour_complete=bool(matched and hour["complete"])))
            self.data[window] = dict(start=start, devices={}, logging=0, echoes=0)

    def evaluate(self, hour):
        # A high repeat share is evidence for review, never a configuration target.
        alarms = self.data.setdefault("warnings", {})
        for addr, row in hour["devices"].items():
            if not hour["complete"] or row["fresh"] < 30:
                continue
            high = row["fresh"] >= 120 and row["same"]*10 >= row["fresh"]*6
            low = row["fresh"] < 90 or row["same"]*10 < row["fresh"]*4
            a = alarms.setdefault(addr, {})
            direction = 1 if high else -1 if low else 0
            consecutive = a.get("at") == hour["start"]-HOUR and direction == a.get("direction")
            a.update(at=hour["start"], direction=direction)
            if consecutive and direction and bool(a.get("active")) != high:
                a["active"] = high
                self.log("high" if high else "recovered", [row["label"], row["model"], row["fresh"], row["same"]])

    @staticmethod
    def summary(window):
        rows = list(window["devices"].values())
        top = sorted(rows, key=lambda r:r["fresh"], reverse=True)[:12]
        return dict(start=window["start"], complete=window.get("complete", False),
                    devices=len(rows), mqtt=sum(r["mqtt"] for r in rows),
                    fresh=sum(r["fresh"] for r in rows), logging=window["logging"], echoes=window["echoes"],
                    top=[[r["label"], r["model"], r["fresh"], r["same"]] for r in top])

    def observe(self, topic, body, now, retain, dup, base):
        self.rotate(now)
        windows = self.data["hour"], self.data["day"]
        self.preview(now)
        if topic == base+"bridge/logging":
            for w in windows:
                w["logging"] += 1
                w["echoes"] += int("MQTT publish:" in str(body.get("message", "")))
            return
        addr, model, name = self.topics[topic]
        meta = body.get("__fmai_journal", {}).get("meta", {})
        belongs = (meta.get("topic") == topic and meta.get("source", {}).get("kind") == "device"
                   and meta["source"].get("id") == addr and meta.get("epoch")
                   and str(meta.get("sequence", "")).isdecimal())
        key = (meta.get("producer"), meta["epoch"], str(meta["sequence"])) if belongs else None
        last, previous = self.previous.get(addr, (None, None))
        fresh = bool(key and key != last and not retain and meta.get("basis") == "publication")
        if fresh:
            current = {k:digest(v) for k,v in body.items() if k not in SKIP}
            self.previous[addr] = (key, current)
            # A sparse publication can omit a channel; it is not a value change.
            # Keep only the fixed channel allowlist in memory, not arbitrary payload keys.
            last_fields = self.previous_fields.setdefault(addr, {})
        for w in windows:
            if addr not in w["devices"]:
                label = name if re.fullmatch("[A-Z]{1,6}[0-9]{2,3}", name) else "other"
                w["devices"][addr] = dict(label=label, model=model, mqtt=0, marked=0, fresh=0, same=0,
                                          repeated_id=0, retained=0, dup=0, fields={})
            r = w["devices"][addr]
            r["mqtt"] += 1
            r["retained"] += int(retain)
            r["dup"] += int(dup)
            r["marked"] += int(bool(key))
            r["repeated_id"] += int(bool(key and last == key))
            if fresh:
                r["fresh"] += 1
                r["same"] += int(previous == current)
                for k, value in current.items():
                    if not re.fullmatch("[a-zA-Z0-9_]{1,48}", k) or (len(r["fields"]) >= 32 and k not in r["fields"]):
                        continue
                    counts = r["fields"].setdefault(k, [0, 0])
                    counts[0] += 1
                    compare = last_fields if k in CHANNELS else previous
                    counts[1] += int(compare is not None and k in compare and compare[k] != value)
        if fresh:
            last_fields.update((k, v) for k, v in current.items() if k in CHANNELS)
