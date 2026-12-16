import time
import unittest
from datetime import datetime, timezone
from reporting import Controller, BASE, RESPONSE

def device(model="WSDCGQ12LM"):
    return dict(ieee_address="0x"+"1"*16, friendly_name="test", software_build_id="1",
                definition=dict(model=model), supported=True, interview_completed=True,
                endpoints={"1":dict(clusters=dict(input=["msTemperatureMeasurement","msRelativeHumidity"]))})


class Local(unittest.TestCase):
    def setUp(self):
        self.log, self.cmd = [], []
        self.now = int(time.time()*1000)+1000
        self.start({})

    def start(self,state):
        self.c = Controller(state,"pilot",lambda t,d:self.cmd.append((t,d)) or True,self.log.append)
        self.c.discover([device()],self.now)
        self.c.online=self.c.version=True
        self.r = next(iter(self.c.rows.values()))

    def wake(self,delta=30000,**kw):
        self.now += delta
        at = datetime.fromtimestamp(self.now/1000,timezone.utc).isoformat()
        meta = dict(epoch="x",sequence=self.now,topic=BASE+"test",at=at,basis="publication",
                    source=dict(kind="device",id="1"*16))
        self.c.wake(meta["topic"],dict(last_seen=at,__fmai_journal=dict(meta=meta)),
                    self.now,time.perf_counter_ns(),**kw)

    def reply(self,high=300,**override):
        t,d = self.cmd[-1]
        cfg = dict(status=0,direction=0,attrId=0,dataType=41 if "Temperature" in d["cluster"] else 33,
                   minRepIntval=30,maxRepIntval=high,repChange=10 if "Temperature" in d["cluster"] else 100)
        cfg.update(override)
        self.c.response(RESPONSE+t.split("/")[-1],dict(transaction=d["transaction"],status="ok",
                        data=dict(d,configs=[cfg])),self.now+100)

    def test_repair(self):
        self.wake(retained=True)
        self.wake(duplicate=True)
        self.assertFalse(self.cmd)
        self.wake()
        self.reply(3600)
        e = self.r["active"]["drift"].copy()
        self.start(self.c.state)
        self.wake()
        self.assertEqual(self.cmd[-1][1]["reportable_change"],10)
        self.reply()
        self.assertIn("drift",self.r["active"])
        self.wake(0)
        self.assertEqual(len(self.cmd),2)
        self.wake()
        self.reply()
        self.wake()
        self.reply()
        self.assertEqual(self.r["last"]["id"],e["id"])
        self.assertEqual(self.r["last"]["duration_ms"],60000)
        self.assertEqual(self.r["last"]["attempts"],1)
        self.wake()
        self.assertEqual(len(self.cmd),4)

    def test_timeout_and_identity(self):
        self.wake()
        self.c.response(RESPONSE+"read",dict(transaction="wrong"),self.now)
        self.c.tick(self.now+21000)
        self.assertEqual(self.r["failures"],1)
        self.wake()
        self.reply()
        self.wake()
        self.reply(dataType=33)
        self.assertIsNone(self.r["actual"])
        self.wake(120000)
        self.reply(status=134)
        self.assertTrue(self.r["unsupported"])
        self.c.discover([dict(device(),software_build_id="2")],self.now)
        self.assertFalse(self.r["unsupported"])
        self.c.discover([device("PS-S04D")],self.now)
        self.assertFalse(self.c.rows)

    def test_healthy(self):
        self.c.discover([device("SNZB-02P")],self.now)
        self.wake()
        self.reply()
        verified = self.r["verified_at"]
        self.c.discover([device("SNZB-02P")],self.now+1000)
        self.assertEqual(self.r["verified_at"],verified)
        self.wake()
        self.reply()
        self.wake()
        self.assertEqual(len(self.cmd),2)
        self.c.tick(self.now+400000)
        self.assertIn("silent",self.r["active"])
        self.wake(401000)
        self.c.tick(self.now)
        self.assertFalse(self.r["active"])


    def test_screen_and_verification_priority(self):
        self.c.scope = 'all'
        self.c.discover([device("SNZB-02D")],self.now)
        self.assertEqual(len(self.c.rows),2)
        self.wake()
        self.reply(3600)
        self.wake()
        self.reply()
        self.wake()
        self.assertEqual(self.cmd[-1][1]["cluster"],"msTemperatureMeasurement")
        self.reply()
        self.assertIsNone(self.r.get("normalized_at"))
        for i in range(3):
            self.c.pattern(self.r,10+i,self.now+1000+i*30000)
        self.assertIsNotNone(self.r["normalized_at"])

    def test_pilot_follows_first_live_candidate_until_attempt(self):
        other = dict(device(),ieee_address="0x"+"2"*16,friendly_name="sleeping")
        self.c.state["pilots"] = {}
        self.c.discover([other,device()],self.now)
        self.assertEqual(self.c.state["pilots"]["WSDCGQ12LM"],"2"*16)
        self.wake(retained=True)
        self.assertFalse(self.cmd)
        self.wake()
        self.assertEqual(self.c.state["pilots"]["WSDCGQ12LM"],"1"*16)
        self.assertEqual(self.cmd[-1][1]["id"],"0x"+"1"*16)
        self.c.discover([other,device()],self.now)
        self.assertEqual(self.c.state["pilots"]["WSDCGQ12LM"],"1"*16)

    def test_model_gate_never_prevents_read_and_requires_fresh_evidence(self):
        other = dict(device(),ieee_address="0x"+"2"*16,friendly_name="other")
        self.c.discover([device(),other],self.now)
        peer = list(self.c.rows.values())[2]
        self.wake()
        self.reply(3600)
        self.wake()
        self.assertTrue(self.c.eligible(peer,self.now))
        peer.update(action="configure",verified_at=self.now)
        self.assertFalse(self.c.eligible(peer,self.now))
        self.reply()
        self.assertFalse(self.c.eligible(peer,self.now))
        self.wake()
        self.reply()
        self.assertTrue(self.c.eligible(peer,self.now))
        self.assertTrue(self.c.eligible(peer,self.now+21600001))
        self.assertEqual(peer["action"],"read")
