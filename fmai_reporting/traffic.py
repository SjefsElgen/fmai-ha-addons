"""Passive counts at the broker boundary, independent of commands and receipts."""
import hashlib
import json
import re
import base64
import zlib

PLUG = re.compile(r"SP(?:0[1-9]|10)")
HOUR = 3600000
SKIP = {"__fmai_zcl", "__fmai_journal", "last_seen", "linkquality"}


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
    def __init__(self, saved, log, *, shared_meter_id=None):
        self.data, self.log = saved, log
        # Passive decoder opt-in only. Never infer scope from a friendly name.
        # The coordinator must verify this hardware registration before use.
        self.shared_meter_id = shared_meter_id
        self.topics, self.previous, self.previous_fields = {}, {}, {}
        self.connected = None

    def connect(self, now):
        self.topics.clear()
        self.previous.clear()
        self.previous_fields.clear()
        self.short = {}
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
        wire = window.get("wire", {})
        plug_device_mqtt = sum(v for k,v in wire.items() if PLUG.fullmatch(k))
        return dict(start=window["start"], complete=window.get("complete", False),
                    wire=wire, devices=len(rows), mqtt=wire.get("control", 0)+window.get("unregistered", 0)+sum(r["mqtt"] for r in rows)+window.get("shared", 0),
                    shared=window.get("shared", 0), invalid_series=window.get("invalid_series", 0),
                    plug_device_mqtt=plug_device_mqtt, plug_mqtt=plug_device_mqtt+wire.get("control", 0)+window.get("shared", 0),
                    invalid_device=window.get("invalid_device", 0),
                    fresh=sum(r["fresh"] for r in rows), logging=window["logging"], echoes=window["echoes"],
                    top=[[r["label"], r["model"], r["fresh"], r["same"]] for r in top])

    def packet(self, name, now, retain, dup):
        # One existing QoS 0 subscription. Count before decoding or discovery.
        self.rotate(now)
        start = now//300000*300000
        if self.short.get("start") != start:
            if self.short:
                self.short["complete"] = (self.connected <= self.short["start"]
                                          and self.short["start"]+300000 == start)
                self.log("plugs", self.short)
            self.short = dict(start=start)
        for w in (self.short, self.data["hour"], self.data["day"]):
            p = w.setdefault("wire", {})
            p[name] = p.get(name, 0)+1
            for key, flag in (("retained", retain), ("dup", dup), ("live", not retain)):
                p[key] = p.get(key, 0)+int(flag)

    def attribution(self, names, kind):
        for w in (self.short, self.data["hour"], self.data["day"]):
            p = w["wire"]
            p[kind] = p.get(kind, 0)+1
            for name in names:
                # Overlapping participation and exact equal shares by group size.
                groups = p.setdefault("groups", {}).setdefault(name, {})
                size = str(len(names))
                groups[size] = groups.get(size, 0)+1

    def control(self, now, retain, dup):
        # Count request and readiness messages even though neither is a sample.
        self.packet("control", now, retain, dup)

    def shared(self, body, now, retain, dup, base, *, combined=False):
        # Physical count includes immediate HA projections, even without a series.
        self.packet("shared", now, retain, dup)
        if combined:
            self.attribution([], "combined")
        windows = self.data["hour"], self.data["day"]
        for window in windows:
            window["shared"] = window.get("shared", 0) + 1
        if retain:
            return
        try:
            # Count the broker delivery even when JSON/series parsing fails.
            # Runtime passes raw MQTT bytes; test callers may pass dictionaries.
            if isinstance(body, (bytes, bytearray)):
                if len(body) > 100000:
                    raise ValueError("shared packet size")
                body = json.loads(body)
            if not isinstance(body, dict):
                raise ValueError("shared packet type")
            names = {k for k in body if PLUG.fullmatch(k)}
            if combined and (self.shared_meter_id is None or set(body) != {"__fmai_series"}):
                raise ValueError("combined opt-in required")
            rows = unpack_series(body, self.topics, base, shared_meter_id=self.shared_meter_id, combined=combined)
            names.update(t[len(base):] for t, _ in rows)
            if not names:
                raise ValueError("unattributed")
            self.attribution(names, "series" if rows else "mirror")
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, zlib.error, RecursionError):
            self.attribution([], "unknown")
            for window in windows:
                window["invalid_series"] = window.get("invalid_series", 0) + 1
            return
        if dup:
            return
        for topic, original in rows:
            # Delayed observations never wake the radio control path.
            self.observe(topic, original, now, False, False, base, nested=True)

    def observe(self, topic, body, now, retain, dup, base, nested=False):
        self.rotate(now)
        windows = self.data["hour"], self.data["day"]
        self.preview(now)
        if topic == base+"bridge/logging":
            for w in windows:
                w["logging"] += 1
                w["echoes"] += int("MQTT publish:" in str(body.get("message", "")))
            return
        if not nested and PLUG.fullmatch(topic[len(base):]):
            self.packet(topic[len(base):], now, retain, dup)
            if topic not in self.topics:
                self.attribution([], "unregistered")
                for w in windows:
                    w["unregistered"] = w.get("unregistered", 0)+1
                return
        addr, model, name = self.topics[topic]
        # The denominator is a broker delivery count, not a JSON/identity
        # success count. Count each device-topic packet once, even if malformed
        # or rejected by the controller. Nested originals are not MQTT sends.
        rows = []
        for w in windows:
            if addr not in w["devices"]:
                label = name if re.fullmatch("[A-Z]{1,6}[0-9]{2,3}", name) else "other"
                w["devices"][addr] = dict(label=label, model=model, mqtt=0, marked=0, fresh=0, same=0,
                                          repeated_id=0, retained=0, dup=0, fields={})
            r = w["devices"][addr]
            rows.append(r)
            r["mqtt"] += int(not nested)
            r["retained"] += int(retain)
            r["dup"] += int(dup)
        if not nested and isinstance(body, dict) and "__fmai_series" in body:
            # .17 SP04 uses its unchanged native HA device topic, not the
            # common S60 topic. The outer delivery was counted above; its
            # last-value envelope is not an additional original.
            if retain or dup:
                return
            try:
                originals = unpack_series(body, self.topics, base, direct_topic=topic)
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError, zlib.error, RecursionError):
                for w in windows:
                    w["invalid_device"] = w.get("invalid_device", 0) + 1
                return
            self.attribution([], "meter_series")
            for source_topic, original in originals:
                self.observe(source_topic, original, now, False, False, base, nested=True)
            return
        try:
            if not isinstance(body, dict):
                raise ValueError("device payload")
            marker = body.get("__fmai_journal", {})
            meta = marker.get("meta", {})
            source = meta.get("source", {})
            if not isinstance(source, dict):
                raise ValueError("device source")
            belongs = (meta.get("topic") == topic and source.get("kind") == "device"
                       and source.get("id") == addr and meta.get("epoch")
                       and str(meta.get("sequence", "")).isdecimal())
            key = (meta.get("producer"), meta["epoch"], str(meta["sequence"])) if belongs else None
            last, previous = self.previous.get(addr, (None, None))
            fresh = bool(key and key != last and not retain and not dup and meta.get("basis") == "publication")
            if fresh:
                current = {k:digest(v) for k,v in body.items() if k not in SKIP}
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            if not nested:
                for w in windows:
                    w["invalid_device"] = w.get("invalid_device", 0) + 1
            return
        if fresh:
            self.previous[addr] = (key, current)
            # A sparse publication can omit a channel; it is not a value change.
            # Keep only the fixed channel allowlist in memory, not arbitrary payload keys.
            last_fields = self.previous_fields.setdefault(addr, {})
        for r in rows:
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


def unpack_series(body, topics, base, direct_topic=None, *, shared_meter_id=None, combined=False):
    """Passive counters only. Signature verification belongs to the journal."""
    if "__fmai_series" not in body:
        return []
    encoded = body["__fmai_series"]
    if not isinstance(encoded, str) or len(encoded) > 90000:
        raise ValueError("series size")
    decoder = zlib.decompressobj(-15)
    decoded = decoder.decompress(base64.b64decode(encoded, validate=True), 65537)
    if (not decoder.eof or decoder.unused_data or len(decoded) > 65536
            or decoded.count(b"\n") >= (48 if combined else 16)):
        raise ValueError("series boundary")
    result = []
    last = 0
    identity = None
    for line in decoded.split(b"\n"):
        original = json.loads(line)
        meta = original["__fmai_journal"]["meta"]
        topic = meta["topic"]
        addr, model, name = topics[topic]
        seq = int(meta["sequence"])
        stream = meta["producer"], meta["epoch"]
        meter_scope = (topic == base+"SP04" and name == "SP04" and model == "4512789"
                       and meta["retain"] is False
                       and isinstance(meta["producer"], str) and bool(meta["producer"])
                       and isinstance(meta["epoch"], str) and bool(meta["epoch"])
                       and str(meta["sequence"]).isdecimal())
        if direct_topic is None:
            scope = ((re.fullmatch("SP(01|02|05|06|07|08|09|10)", name)
                      and model == "S60ZBTPF") or
                     (meter_scope and shared_meter_id is not None and addr == shared_meter_id))
        else:
            scope = meter_scope and topic == direct_topic
        if (topic != base+name or not scope or "__fmai_series" in original
                or meta["basis"] != "publication"
                or meta["source"] != {"kind":"device", "id":addr} or meta["retain"]
                or seq <= last or (identity and stream != identity)):
            raise ValueError("series identity")
        if shared_meter_id is not None and direct_topic is None and (
                meta["retain"] is not False or not isinstance(meta["producer"], str) or not meta["producer"]
                or not isinstance(meta["epoch"], str) or not meta["epoch"]
                or not str(meta["sequence"]).isdecimal()):
            raise ValueError("mixed series identity")
        if direct_topic is not None or shared_meter_id is not None:
            # Reject non-finite/malformed data for the entire packet before
            # applying any nested observations. No signature claim here.
            for k, v in original.items():
                if k not in SKIP:
                    digest(v)
        last, identity = seq, stream
        result.append((topic, original))
    return result
