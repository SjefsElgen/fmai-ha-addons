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
