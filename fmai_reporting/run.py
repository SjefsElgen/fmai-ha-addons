import json
import os
import queue
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path
import paho.mqtt.client as mqtt
from traffic import Traffic, PLUG
from reporting import Controller, BASE, RESPONSE

STATUS = "fmai/reporting/v1/status"
ACK = "fmai/reporting/v1/ack"
jobs = queue.SimpleQueue()
events = []
clock = lambda: time.time_ns()//1000000
encode = lambda data: json.dumps(data,separators=(",",":"),allow_nan=False)


def store(db, client):
    previous = {}
    while True:
        state, batch, ack, summary, committed, counts = jobs.get()
        with db:
            if ack:
                db.executemany("UPDATE history SET sent=1 WHERE revision=?", [(a,) for a in ack])
            db.executemany("INSERT OR IGNORE INTO history VALUES(?,?,0)", [(e["revision"],encode(e)) for e in batch])
            db.execute("INSERT OR REPLACE INTO current VALUES(1,?)",(state,))
            if counts is not None:
                db.execute("INSERT OR REPLACE INTO current VALUES(2,?)",(counts,))
        if committed is not None:
            committed.set()
        if summary:
            data = json.loads(state)
            data["events"] = [json.loads(e) for e, in db.execute("SELECT payload FROM history WHERE sent=0 ORDER BY json_extract(payload,'$.kind')='cached_configuration',rowid LIMIT 20")]
            data["disk_bytes"] = Path("/data/status.db").stat().st_size
            rows = list(data.pop("rows").values())
            data["rows"] = rows
            data.update(summary)
            client.publish(STATUS, encode(data), qos=1, retain=True)
            print("status", summary, len(rows), "channels", data["disk_bytes"], "bytes",
                  "OK",sum(r["desired"]==r.get("actual") and summary["at"]-r["verified_at"]<43200000 for r in rows),
                  "drift",sum("drift" in r.get("active",{}) for r in rows),
                  "unsupported",sum(bool(r.get("unsupported")) for r in rows),
                  "silent",len({r["ieee"] for r in rows if "silent" in r.get("active",{})}),
                  "normalized",sum(bool(r.get("normalized_at")) for r in rows),
                  "awaiting ACK",db.execute("SELECT count(*) FROM history WHERE sent=0").fetchone()[0],
                  "pilots",sorted({r["name"] for r in rows if r["ieee"] in data["pilots"].values()}))
            for r in rows:
                key = (r["ieee"],r["endpoint"],r["metric"])
                change = (r.get("attempt_at"),r.get("verified_at"),r.get("error"),r.get("normalized_at"),
                          r.get("accepted_at"),list(r.get("active",{})))
                if previous.get(key)!=change and (r.get("attempt_at") or r.get("active")):
                    last = r.get("last",{})
                    print(r["name"],r["model"],repr(r["firmware"]),r["metric"],r.get("command"),
                          r.get("wire_ms"),"ms",r.get("actual"),r.get("error"),list(r.get("active",{})),
                          last.get("detected_at"),last.get("healed_at"),last.get("duration_ms"),
                          "normalized",r.get("normalized_at"))
                previous[key] = change


def main():
    db = sqlite3.connect("/data/status.db",check_same_thread=False)
    db.executescript("""CREATE TABLE IF NOT EXISTS current(id INTEGER PRIMARY KEY,state TEXT);
    CREATE TABLE IF NOT EXISTS history(revision TEXT PRIMARY KEY,payload TEXT,sent INTEGER);
    CREATE INDEX IF NOT EXISTS unsent ON history(sent) WHERE sent=0;""")
    state = json.loads((db.execute("SELECT state FROM current WHERE id=1").fetchone() or ["{}"])[0])
    options = json.loads(Path("/data/options.json").read_text())
    scope = options["scope"]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, clean_session=True)
    client.max_queued_messages_set(4)
    outgoing = {}
    def publish(topic, data):
        info = client.publish(topic,encode(data),retain=False,qos=0)
        if info.rc == 0:
            outgoing[info.mid] = (data["transaction"], received)
            return True
        return False

    def sent(client, userdata, mid, reason_code, properties):
        if mid in outgoing:
            tx, start = outgoing.pop(mid)
            if tx in app.pending:
                app.pending[tx]["wire_ms"] = round((time.perf_counter_ns()-start)/1e6,3)

    received = 0
    client.on_publish = sent
    app = Controller(state,scope,publish,events.append)
    counts = json.loads((db.execute("SELECT state FROM current WHERE id=2").fetchone() or ["{}"])[0])
    traffic = Traffic(counts, lambda k,v: print("FMAI_TRAFFIC", k, encode(v)), shared_meter_id=options.get("shared_meter_id") or None)
    pins = options.get("plug_pins", [])
    if len({p["name"] for p in pins}) == len({p["ieee"] for p in pins}) == len(pins):
        app.pins = {p["name"]:p for p in pins}
    worker = threading.Thread(target=store,args=(db,client),daemon=True)
    worker.start()
    next_status = 0
    saved_hour = None

    def save(ack=None, report=False, committed=None):
        nonlocal next_status, saved_hour
        now = clock()
        summary = None
        if report and app.topics:
            summary = dict(at=now, online=bool(app.online), compatible=bool(app.version), scope=scope)
            next_status = now+120000
        hour = counts.get("hour", {}).get("start")
        snapshot = None
        if summary and hour is not None and hour != saved_hour:
            snapshot, saved_hour = encode(counts), hour
        jobs.put((encode(state),list(events),ack,summary,committed,snapshot))
        events.clear()

    def commit_plug_attempt():
        committed = threading.Event()
        save(committed=committed)
        return committed.wait(timeout=1)

    app.commit_plug_attempt = commit_plug_attempt

    def connect(client, userdata, flags, reason, properties):
        if reason == 0:
            outgoing.clear()
            traffic.connect(clock())
            app.started = clock()
            app.plug_pending = None
            app.plug_topics.clear()
            for plug in state.get("plugs", {}).values():
                for ch in plug["channels"].values():
                    ch.pop("confirm", None)
            app.online = app.version = False
            client.subscribe([(BASE+"#",0),(ACK,1)])
            print("Connected",scope)

    def message(client, userdata, msg):
        nonlocal received
        received = start = time.perf_counter_ns()
        topic, now = msg.topic, clock()
        known_device = (topic != BASE+"fmai/plug-readings" and (topic in traffic.topics
                        or (topic.startswith(BASE) and PLUG.fullmatch(topic[len(BASE):]))))
        body = None
        try:
            if topic in (BASE+"fmai/plug-probe", BASE+"fmai/plug-ready"):
                traffic.control(now, msg.retain, msg.dup)
                return
            if topic == BASE+"fmai/plug-series":
                traffic.shared(msg.payload, now, msg.retain, msg.dup, BASE, combined=True)
                return
            if topic == BASE+"fmai/plug-readings":
                traffic.shared(msg.payload, now, msg.retain, msg.dup, BASE)
                return
            if topic not in traffic.topics and topic not in app.topics and topic not in app.plug_topics and not topic.startswith((BASE+"bridge/",ACK)):
                return
            body = json.loads(msg.payload)
            if topic == BASE+"bridge/devices" and isinstance(body,list):
                app.discover(body,now,msg.retain)
                save(report=True)
                traffic.discover(body, BASE)
            elif topic == BASE+"bridge/state":
                app.online = body.get("state")=="online"
                app.started = now
            elif topic == BASE+"bridge/info":
                app.version = body.get("version") == "2.14.3"
            elif not msg.retain and not msg.dup:
                if topic == ACK and isinstance(body,list) and all(isinstance(a,str) for a in body):
                    save(body[:20])
                elif topic.startswith(RESPONSE):
                    app.response(topic,body,now)
                    save(report=True)
                elif topic == BASE+"bridge/event" and body.get("type") in ("device_joined","device_interview","device_leave"):
                    for plug in app.plug_topics.values():
                        if body["data"]["ieee_address"]=="0x"+plug["ieee"]:
                            plug["ready"] = False
                            if app.plug_pending and app.plug_pending[1] is plug:
                                app.plug_pending = None
                            for ch in plug["channels"].values():
                                ch.pop("confirm",None)
                                ch["due"] = max(now+60000, ch.get("verified_at",0)+3600000)
                    for r in app.rows.values():
                        if body["data"]["ieee_address"]=="0x"+r["ieee"]:
                            app.invalidate(r)
                            r["ready"] = False
                    save()
                elif topic in app.plug_topics:
                    if app.plug_wake(topic,body,now):
                        save()
                elif topic in app.topics:
                    before = app.next_send
                    app.wake(topic,body,now,start)
                    if before != app.next_send or events:
                        save()
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError) as e:
            print("Invalid MQTT payload",type(e).__name__)
        finally:
            # Keep the existing controller order and count device packets even
            # when JSON decoding or controller processing failed.
            if known_device or (topic == BASE+"bridge/logging" and isinstance(body, dict)):
                traffic.observe(topic,body,now,msg.retain,msg.dup,BASE)

    client.on_connect, client.on_message = connect, message
    req = urllib.request.Request("http://supervisor/services/mqtt",
                                 headers={"Authorization":"Bearer "+os.environ["SUPERVISOR_TOKEN"]})
    while worker.is_alive():
        try:
            with urllib.request.urlopen(req,timeout=10) as response:
                broker = json.load(response)["data"]
            client.username_pw_set(broker["username"],broker["password"])
            if broker.get("ssl"):
                client.tls_set()
            client.connect(broker["host"],int(broker["port"]),keepalive=30)
            last = 0
            while worker.is_alive() and client.loop(timeout=0.25)==mqtt.MQTT_ERR_SUCCESS:
                now = clock()
                if now-last>=1000:
                    last = now
                    app.tick(now)
                    if events or now>=next_status and app.topics:
                        save(report=True)
        except (OSError,ValueError,KeyError) as e:
            print("MQTT unavailable",type(e).__name__)
        app.online = False
        time.sleep(5)
    raise RuntimeError("Storage unavailable")


if __name__ == "__main__":
    main()
