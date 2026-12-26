import copy
import json
import unittest
from traffic import Traffic, HOUR
from reporting import BASE

DEVICE = {"ieee_address":"0x"+"1"*16, "friendly_name":"SUN01", "definition":{"model":"synthetic"}}
TOPIC = BASE+"SUN01"


class Counts(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.stats = Traffic({}, lambda k,v: self.log.append(k))
        self.stats.connect(0)
        self.stats.discover([DEVICE], BASE)

    def send(self, i, now=1, retain=False, dup=False, **payload):
        meta = dict(topic=TOPIC, basis="publication", source=dict(kind="device", id="1"*16), epoch="one", sequence=i)
        body = dict(payload, last_seen=i, linkquality=i, __fmai_journal=dict(meta=meta))
        old = copy.deepcopy(body)
        self.stats.observe(TOPIC, body, now, retain, dup, BASE)
        self.assertEqual(old,body)

    def row(self, period="hour"):
        return self.stats.data[period]["devices"]["1"*16]

    def test_original_identity_and_metadata_are_independent(self):
        self.send(1, temperature=8)
        self.send(1, dup=True, temperature=8)
        self.send(2, temperature=8)
        self.send(3, retain=True, temperature=9)
        self.send(4, temperature=9)
        self.stats.observe(TOPIC,{"temperature":10},1,False,False,BASE)
        r=self.row()
        self.assertEqual([r[k] for k in ("mqtt","marked","fresh","same","repeated_id","retained","dup")],[6,5,3,1,1,1,1])
        self.assertEqual(r["fields"],{"temperature":[3,1]})
        self.assertNotIn("last_seen",json.dumps(self.stats.data))

    def test_sparse_climate_fields_compare_last_observed_channel(self):
        self.send(1, temperature=20.21, humidity=41.02)
        self.send(2, battery=90)
        self.send(3, now=HOUR, temperature=20.22)
        self.send(4, now=HOUR+1, battery=90)
        self.send(5, now=HOUR+2, humidity=41.02)
        self.send(6, now=HOUR+3, temperature=99, retain=True)
        self.send(7, now=HOUR+4, temperature=20.22)
        self.send(7, now=HOUR+5, temperature=20.22, dup=True)
        self.send(8, now=HOUR+6, temperature=20.22)
        self.assertEqual(self.row("day")["fields"]["temperature"], [4,1])
        self.assertEqual(self.row("hour")["fields"]["temperature"], [3,1])
        self.assertEqual(self.row("day")["fields"]["humidity"], [2,0])
        self.assertEqual(self.row("day")["fields"]["battery"], [2,0])
        self.assertEqual(self.row("day")["fresh"], 7)
        self.assertEqual(self.row("day")["same"], 1)

    def test_sparse_fields_do_not_compare_across_reconnect_or_removed_device(self):
        self.send(1, temperature=10)
        self.stats.discover([], BASE)
        self.stats.discover([DEVICE], BASE)
        self.send(2, temperature=11)
        self.stats.connect(2)
        self.stats.discover([DEVICE], BASE)
        self.send(3, battery=90)
        self.send(4, temperature=12)
        self.assertEqual(self.row()["fields"]["temperature"], [3,0])

    def test_clocks_restart_and_silence(self):
        self.send(1, energy=100.01)
        self.send(2, now=HOUR, energy=100.02)
        self.assertEqual(self.row("last_hour")["fresh"],1)
        self.assertEqual(self.row("day")["fields"]["energy"],[2,1])
        self.stats=Traffic(json.loads(json.dumps(self.stats.data)),lambda k,v:self.log.append(k))
        self.stats.connect(HOUR+1)
        self.stats.discover([DEVICE], BASE)
        self.send(3, now=HOUR+2, energy=100.02)
        self.send(4, now=2*HOUR)
        self.assertFalse(self.stats.data["last_hour"]["complete"])
        self.send(5, now=24*HOUR)
        self.assertEqual(self.row("last_day")["fresh"],4)
        self.assertFalse(self.stats.data["last_day"]["complete"])

    def test_warning_and_recovery_each_once(self):
        for hour in range(6):
            for i in range(130):
                self.send(hour*130+i, now=hour*HOUR+i, presence=False, illuminance_raw=0 if hour<3 else i)
        self.stats.rotate(6*HOUR)
        self.assertEqual(self.log.count("high"),1)
        self.assertEqual(self.log.count("recovered"),1)
        self.assertEqual(self.log.count("partial"),1)

    def test_bridge_payload_never_stored(self):
        for text in ("MQTT publish: secret", "other"):
            self.stats.observe(BASE+"bridge/logging", {"message":text},1,False,False,BASE)
        self.assertEqual(self.stats.data["hour"]["logging"],2)
        self.assertEqual(self.stats.data["day"]["echoes"],1)
        self.assertNotIn("secret",json.dumps(self.stats.data))

    def test_daily_channels_include_devices_outside_top_without_payloads(self):
        output = []
        self.stats.log = lambda k,v: output.append(v) if k == "channels" else None
        self.send(1, temperature=12, secret_field="private")
        devices = [dict(DEVICE, ieee_address=f"{i:016x}", friendly_name=f"T{i:02d}") for i in range(14)]
        self.stats.discover([DEVICE]+devices, BASE)
        for d in devices:
            topic = BASE+d["friendly_name"]
            for seq in range(3):
                meta = dict(topic=topic, basis="publication", source=dict(kind="device", id=d["ieee_address"]),
                            epoch="one", sequence=seq)
                self.stats.observe(topic, {"__fmai_journal":meta,"battery":83}, 2+seq, False, False, BASE)
        self.send(2, now=23*HOUR, temperature=13, secret_field="private")
        self.send(2, now=23*HOUR+1, dup=True, temperature=13)
        self.stats.rotate(24*HOUR)
        self.stats.rotate(24*HOUR+1)
        self.assertEqual(len(output),15)
        first = next(v for v in output if v["label"] == "SUN01")
        self.assertTrue(first["complete"] and first["hour_complete"])
        self.assertEqual(first["day"],[3,3,2,0,1,0,1,{"temperature":[2,1]}])
        self.assertEqual(first["last_hour"],[2,2,1,0,1,0,1,{"temperature":[1,1]}])
        self.assertIsNone(output[-1]["last_hour"])
        for private in ("secret_field","private","1"*16,"__fmai_journal","last_seen"):
            self.assertNotIn(private,json.dumps(output))

    def test_daily_channels_never_pair_stale_hour_after_gap(self):
        self.send(1, energy=0.123)
        output = []
        self.stats.log = lambda k,v: output.append(v) if k == "channels" else None
        self.stats.connect(26*HOUR)
        self.stats.rotate(26*HOUR)
        self.assertFalse(output[0]["complete"])
        self.assertFalse(output[0]["hour_complete"])
        self.assertIsNone(output[0]["last_hour"])
