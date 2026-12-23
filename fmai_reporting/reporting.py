"""State owned by the MQTT loop. No I/O except command dispatch on wake."""
import re
import plugs
import time
import uuid
from datetime import datetime

# Discover capability, not model. These are distinct ZCL measurement channels,
# not permission to change unrelated actuators or safety/energy sensors.
EXCLUDED_PROPERTIES = {"presence", "occupancy", "power", "energy", "contact", "motion",
                       "smoke", "carbon_monoxide", "gas", "water_leak", "alarm"}
EXCLUDED_TYPES = {"switch", "light", "climate", "cover", "lock", "fan", "siren"}
ATTR = {"temperature": ("msTemperatureMeasurement", 0x29, 10),
        "humidity": ("msRelativeHumidity", 0x21, 100)}
BASE = "zigbee2mqtt/"
REQUEST = BASE + "bridge/request/device/reporting/"
RESPONSE = BASE + "bridge/response/device/reporting/"


def values(low, high, change):
    return dict(min_seconds=low, max_seconds=high, change_threshold=change)


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if not dt.tzinfo:
        raise ValueError("Timezone required")
    return int(dt.timestamp()*1000)


def exposed_features(items):
    for item in items:
        if isinstance(item, dict):
            yield item
            yield from exposed_features(item.get("features") or [])


def channels(devices):
    for d in devices:
        definition = d.get("definition") or {}
        model = definition.get("model")
        ieee = d.get("ieee_address", "").lower().removeprefix("0x")
        if (d.get("disabled") or not re.fullmatch("[0-9a-f]{16}", ieee)
                or not isinstance(model, str) or not model or d.get("type") == "Coordinator"):
            continue
        features = list(exposed_features(definition.get("exposes") or []))
        if any(f.get("type") in EXCLUDED_TYPES or f.get("name") in EXCLUDED_PROPERTIES
               or f.get("property") in EXCLUDED_PROPERTIES for f in features):
            continue
        endpoints = d.get("endpoints") or {}
        for metric, (cluster, _, delta) in ATTR.items():
            # wake() consumes the unsuffixed published property. If a device
            # exposes multiple or endpoint-specific measurements we cannot
            # establish that identity and must not configure either channel.
            matches = [f for f in features if f.get("type") == "numeric"
                       and f.get("property") == metric
                       and not f.get("endpoint")
                       and type(f.get("access")) is int and f["access"] & 1]
            if len(matches) != 1:
                continue
            candidates = [(ep, data) for ep, data in endpoints.items()
                          if ep.isdecimal() and 1 <= int(ep) <= 240
                          and cluster in (data.get("clusters") or {}).get("input", [])]
            if len(candidates) != 1:
                continue
            ep, data = candidates[0]
            configs = [c for c in data.get("configured_reportings", [])
                       if c.get("cluster") == cluster and c.get("attribute") in ("measuredValue", 0)]
            c = configs[0] if len(configs) == 1 else {}
            yield dict(ieee=ieee, endpoint=int(ep), metric=metric, model=model,
                       name=d["friendly_name"], cluster=cluster,
                       firmware=d.get("software_build_id") or d.get("date_code"),
                       ready=bool(d.get("supported") and d.get("interview_completed")
                                  and not d.get("interviewing")),
                       desired=values(30, 300, delta),
                       cache=values(c.get("minimum_report_interval"), c.get("maximum_report_interval"),
                                    c.get("reportable_change")))


class Controller:
    def __init__(self, state, scope, send, event):
        self.state, self.scope, self.send, self.event = state, scope, send, event
        self.rows = state.setdefault("rows", {})
        self.topics, self.pending = {}, {}
        self.plug_topics, self.pins = {}, {}
        self.commit_plug_attempt = None
        self.plug_pending = None
        for row in state.get("plugs", {}).values():
            for ch in row["channels"].values():
                ch.pop("confirm", None)
        self.online = self.version = False
        self.next_send = 0
        self.started = int(time.time()*1000)
        for r in self.rows.values():
            if r.pop("sending", None):
                r.update(action="read", error="Omstart under kommando")

    def incident(self, r, kind, now, close=False):
        active = r.setdefault("active", {})
        if close and kind not in active:
            return
        if kind not in active:
            active[kind] = dict(id=uuid.uuid4().hex, kind=kind, detected_at=now,
                                before=r.get("actual"), attempts=0, error=r.get("error"),
                                **{k:r[k] for k in ("ieee","name","model","firmware","endpoint","metric","desired")})
        e = active[kind]
        if close:
            e.update(healed_at=now, duration_ms=now-e["detected_at"], after=r.get("actual"))
            r["last"] = active.pop(kind)
        self.event(dict(e, observed_at=now, revision=uuid.uuid4().hex))

    def invalidate(self, r):
        self.pending.pop(r.pop("sending", None), None)
        r.update(action="read", due=0, verified_at=None, actual=None, failures=0, unsupported=False)

    def discover(self, devices, now, retained=False):
        current, topics = {}, {}
        self.plug_pending = None
        self.plug_topics = {BASE+n:r for n,r in plugs.discover(self.state, devices, now).items()}
        for p in channels(devices):
            key = f"{p['ieee']}:{p['endpoint']}:{p['metric']}"
            r = self.rows.get(key, {})
            if any(r.get(k) != p[k] for k in ("model","firmware","ready","desired")):
                self.invalidate(r)
            if r.get("cache") != p["cache"]:
                self.event(dict(p, kind="cached_configuration", observed_at=now,
                                revision=uuid.uuid4().hex, values=p["cache"]))
                if r.get("actual") and not r.get("sending") and not r.get("unsupported"):
                    r.update(action="read", due=0)
            r.update(p)
            current[key] = r
            topics.setdefault(BASE+r["name"], []).append(r)
        for key in self.rows.keys()-current.keys():
            old = self.rows[key]
            self.invalidate(old)
            for e in old.get("active",{}).values():
                self.event(dict(e, retired_at=now, observed_at=now, revision=uuid.uuid4().hex))
        self.rows = self.state["rows"] = current
        self.topics = topics
        self.state["cached_at"] = now
        self.state["cache_retained"] = retained
        pilots = self.state.setdefault("pilots", {})
        # Pilot mode remains one live candidate per model; full mode does
        # not consult a list. Retire stale pilot selections on discovery.
        by_model = {}
        for r in current.values():
            if r["ready"]:
                by_model.setdefault(r["model"], []).append(r)
        for model in pilots.keys()-by_model.keys():
            del pilots[model]
        for model, candidates in by_model.items():
            if pilots.get(model) not in {r["ieee"] for r in candidates}:
                pilots[model] = min(candidates, key=lambda r:r["cache"] == r["desired"])["ieee"]

    def fail(self, r, now, error, unsupported=False):
        count = r["failures"] + 1
        # A lost configure response might hide a successful write. Read first.
        r.update(action="read", error=error, failures=count, unsupported=unsupported,
                 due=now+min(21600000, 30000*2**min(10,count-1)))
        if "drift" in r.get("active", {}):
            r["active"]["drift"]["error"] = error
        self.incident(r, "unsupported" if unsupported else "communication", now)
        r["active"]["unsupported" if unsupported else "communication"]["error"] = error

    def eligible(self, row, now):
        if not row["ready"] or row["unsupported"] or row["due"] > now:
            return False
        if row["action"] == "read":
            return True
        # Only a recent read on this physical channel authorizes a change.
        if not row.get("verified_at") or now-row["verified_at"] > 21600000:
            row["action"] = "read"
            return True
        # One outstanding repair per model/firmware/attribute until readback.
        for peer in self.rows.values():
            if peer is row or any(peer[k]!=row[k] for k in ("model","firmware","metric")):
                continue
            if peer.get("unsupported"):
                continue
            event = peer.get("active",{}).get("drift",{})
            if event.get("attempts") and now-event["last_attempt_at"] < 21600000:
                return False
        return True

    def plug_wake(self, topic, body, now):
        row = self.plug_topics[topic]
        meta = body.get("__fmai_journal", {}).get("meta", {})
        if (not self.online or meta.get("topic") != topic or meta.get("basis") != "publication"
                or meta.get("retain") or meta.get("source", {}).get("kind") != "device"
                or meta["source"].get("id") != row["ieee"] or not body.get("last_seen")):
            return False
        published = timestamp(meta["at"])
        if not (self.started <= published <= now+500 and now-published <= 3000):
            return False
        if not plugs.observe(row,body,meta,now):
            return False
        if (not self.version or self.scope != "all" or self.pending or self.plug_pending
                or now < self.next_send or not -500 <= now-timestamp(body["last_seen"]) <= 4000):
            return False
        pin = self.pins.get(row["name"])
        for metric in sorted(row["channels"],key=lambda m:row["channels"][m]["due"]):
            command = plugs.request(row,metric,pin,now)
            if not command:
                continue
            op, cmd = command
            self.next_send = now+1500
            # request() already blocked this channel. Never put a configure on
            # MQTT until the same FIFO writer has committed the attempt.
            if op == "configure" and (not self.commit_plug_attempt or not self.commit_plug_attempt()):
                ch = row["channels"][metric]
                ch["error"] = "attempt_not_confirmed"
                return True
            self.plug_pending = (cmd["transaction"],row,metric,op,now)
            if not self.send(REQUEST+op,cmd):
                self.plug_pending = None
                plugs.response(row,metric,op,{},now)
            return True
        return False

    def wake(self, topic, body, now, start, retained=False, duplicate=False):
        rows = self.topics.get(topic)
        if not rows or retained or duplicate or not self.online:
            return
        meta = body.get("__fmai_journal", {}).get("meta", {})
        if (meta.get("topic") != topic or meta.get("basis") != "publication" or meta.get("retain")
                or meta.get("source", {}).get("kind") != "device" or not body.get("last_seen")):
            return
        seen = timestamp(body["last_seen"])
        published = timestamp(meta["at"])
        if not (self.started <= published <= now+500 and -500 <= now-seen <= 4000
                and -500 <= now-published <= 3000):
            return
        rows = [r for r in rows if r["ieee"] == meta["source"]["id"]]
        if not rows or seen <= rows[0].get("seen", 0):
            return
        if meta["epoch"] == rows[0].get("epoch") and int(meta["sequence"]) <= rows[0]["sequence"]:
            return
        for r in rows:
            if r.get("seen",0) >= self.started:
                r["contact_gap_ms"] = seen-r["seen"]
            r.update(seen=seen, epoch=meta["epoch"], sequence=int(meta["sequence"]))
        # Prefer a live drift candidate over an untried, silent pilot.
        model = rows[0]["model"]
        if (self.scope == "pilot" and rows[0]["ready"]
                and self.state["pilots"].get(model) != rows[0]["ieee"]
                and any(r["cache"] != r["desired"] for r in rows)):
            chosen = self.state["pilots"].get(model)
            if not any(r["ieee"] == chosen and r.get("attempt_at") for r in self.rows.values()):
                self.state["pilots"][model] = rows[0]["ieee"]
        if (self.version and self.scope != "observe" and now >= self.next_send and len(self.pending)+int(bool(self.plug_pending))<2
                and not any(r.get("sending") for r in rows)
                and (self.scope == "all" or rows[0]["ieee"] in self.state["pilots"].values())):
            due = [r for r in rows if self.eligible(r, now)]
            if due:
                r = min(due, key=lambda x:("drift" not in x.get("active",{}), x.get("attempt_at",0)))
                self.dispatch(r, now, start)
        for r in rows:
            if r["ready"]:
                self.pattern(r, body.get(r["metric"]), now)

    def dispatch(self, r, now, start):
        tx = uuid.uuid4().hex
        op = r["action"]
        cmd = dict(id="0x"+r["ieee"], endpoint=r["endpoint"], cluster=r["cluster"], transaction=tx)
        if op == "read":
            cmd["configs"] = [dict(attribute="measuredValue")]
        else:
            cmd.update(attribute="measuredValue", minimum_report_interval=30,
                       maximum_report_interval=300, reportable_change=r["desired"]["change_threshold"])
        self.next_send = now+1500
        r.update(attempt_at=now, command=op)
        if not self.send(REQUEST+op, cmd):
            self.fail(r, now, "MQTT frakoblet")
            return
        r.update(sending=tx, latency_ms=round((time.perf_counter_ns()-start)/1e6, 3))
        self.pending[tx] = r
        if op == "configure":
            e = r["active"]["drift"]
            e.update(attempts=e["attempts"]+1, last_attempt_at=now)
            self.incident(r, "drift", now)

    def response(self, topic, b, now):
        tx = b.get("transaction")
        if self.plug_pending and self.plug_pending[0] == tx:
            _, row, metric, op, at = self.plug_pending
            if topic == RESPONSE+op:
                self.plug_pending = None
                plugs.response(row,metric,op,b if 0 <= now-at < 20000 else {},now)
            return
        r = self.pending.get(tx)
        if not r or topic != RESPONSE+r["command"]:
            return
        self.pending.pop(tx)
        r.pop("sending")
        d = b.get("data") or {}
        if now-r["attempt_at"] > 20000 or b.get("status") != "ok":
            return self.fail(r, now, str(b.get("error") or "Utløpt svar").split(" failed (")[-1][-160:])
        if (not isinstance(d,dict) or d.get("id") != "0x"+r["ieee"] or d.get("endpoint") != r["endpoint"]
                or d.get("cluster") != r["cluster"]):
            return self.fail(r, now, "Feil svaradresse")
        if r["command"] == "configure":
            if (d.get("attribute") != "measuredValue" or
                values(d.get("minimum_report_interval"),d.get("maximum_report_interval"),
                       d.get("reportable_change")) != r["desired"]):
                return self.fail(r, now, "Ugyldig konfigureringssvar")
            r.update(accepted_at=now, action="read", due=now)
            return
        cs = d.get("configs")
        c = cs[0] if isinstance(cs,list) and len(cs)==1 and isinstance(cs[0],dict) else {}
        if c.get("direction") != 0 or c.get("attrId") != 0:
            return self.fail(r, now, "Feil ZCL-attributt")
        if c.get("status") != 0:
            return self.fail(r, now, "ZCL "+str(c.get("status")), c.get("status") in (0x86,0x8c,0x81))
        actual = values(c.get("minRepIntval"), c.get("maxRepIntval"), c.get("repChange"))
        if c.get("dataType") != ATTR[r["metric"]][1] or not all(type(v) is int and 0<=v<=65535 for v in actual.values()):
            return self.fail(r, now, "Ugyldig ZCL-datatype eller verdi")
        r.update(verified_at=now, actual=actual, error=None, failures=0)
        for kind in ("communication","unsupported"):
            self.incident(r, kind, now, True)
        if actual != r["desired"]:
            self.incident(r, "drift", now)
            attempts = r["active"]["drift"]["attempts"]
            r.update(action="configure", due=now+(min(21600000,60000*2**min(attempts,9)) if attempts else 0))
        else:
            if "drift" in r.get("active",{}):
                r["normalized_at"] = None
                r["normal_gaps"] = 0
            self.incident(r, "drift", now, True)
            r.update(action="read", due=now+21600000)

    def pattern(self, r, value, now):
        # A repeated attribute in a composite payload might be cache.
        if type(value) not in (int,float) or value == r.get("value"):
            return
        prev = r.get("changed")
        r.update(value=value, changed=now)
        gap = now-prev if prev else None
        r["rapid"] = r.get("rapid",0)+1 if gap and 0 < gap < 24000 else 0
        if (r.get("actual")==r["desired"] and prev and prev>=self.started
                and prev>=r["verified_at"] and not r.get("normalized_at")):
            r["normal_gaps"] = r.get("normal_gaps",0)+1 if 24000<=gap<=375000 else 0
            if r["normal_gaps"] >= 2:
                r["normalized_at"] = now
        if r["rapid"] == 4:
            r.update(normalized_at=None,normal_gaps=0)
            self.incident(r,"rapid",now)
        elif gap and 24000 <= gap <= 375000:
            self.incident(r,"rapid",now,True)

    def tick(self, now):
        if self.plug_pending and now-self.plug_pending[-1] >= 20000:
            _, row, metric, op, _ = self.plug_pending
            self.plug_pending = None
            plugs.response(row,metric,op,{},now)
        for tx,r in list(self.pending.items()):
            if now-r["attempt_at"] >= 20000:
                self.pending.pop(tx)
                r.pop("sending")
                self.fail(r, now, "Intet svar innen 20 s")
        if self.online and self.version:
            for r in self.rows.values():
                if not r["ready"]:
                    continue
                if now-max(self.started,r.get("seen",0)) > 375000:
                    if "silent" not in r.get("active",{}):
                        r.update(normalized_at=None,normal_gaps=0)
                        self.incident(r,"silent",now)
                elif r.get("seen",0) >= self.started:
                    self.incident(r,"silent",now,True)

