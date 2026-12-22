import time
import unittest
from datetime import datetime, timezone
from reporting import Controller, BASE, RESPONSE, channels

def device(model="WSDCGQ12LM"):
    return dict(ieee_address="0x"+"1"*16, friendly_name="test", software_build_id="1",
                definition=dict(model=model, exposes=([
                    dict(type="numeric", name=metric, property=metric, access=1)
                    for metric in ("temperature", "humidity")
                ] if model != "PS-S04D" else [dict(type="numeric", property="power", access=1)])),
                supported=True, interview_completed=True,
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

    def test_new_temperature_probe_discovered_read_repair_and_verify(self):
        # Representative Z2M discovery for the SNZB-02LD probe, not an
        # assertion about the production device's physical configuration.
        probe = device("SNZB-02LD")
        probe["definition"]["exposes"] = [
            dict(type="numeric", name="temperature", property="temperature",
                 access=1, unit="°C"),
            dict(type="numeric", name="battery", property="battery", access=1)]
        probe["endpoints"]["1"]["clusters"]["input"] = ["msTemperatureMeasurement"]
        probe["endpoints"]["1"]["configured_reportings"] = [
            dict(cluster="msTemperatureMeasurement", attribute="measuredValue",
                 minimum_report_interval=10, maximum_report_interval=3600,
                 reportable_change=100)]
        self.c.scope = "all"
        self.c.discover([probe], self.now)
        self.assertEqual(len(self.c.rows), 1)
        self.r = next(iter(self.c.rows.values()))
        self.assertEqual(self.r["metric"], "temperature")
        self.assertIsNone(self.r["actual"])
        self.assertFalse(self.cmd)
        self.wake(retained=True)
        self.assertFalse(self.cmd)
        self.wake()
        self.assertTrue(self.cmd[-1][0].endswith("/read"))
        self.reply(high=3600, repChange=100, minRepIntval=10)
        self.wake()
        self.assertTrue(self.cmd[-1][0].endswith("/configure"))
        self.assertEqual(self.cmd[-1][1]["reportable_change"], 10)
        self.reply()
        self.assertIn("drift", self.r["active"])
        self.wake()
        self.assertTrue(self.cmd[-1][0].endswith("/read"))
        self.reply()
        self.assertEqual(self.r["actual"], self.r["desired"])
        self.assertIn("healed_at", self.r["last"])
        # Repeated inventory does not reset healthy verification.
        n = len(self.log)
        self.c.discover([probe], self.now)
        self.assertEqual(len(self.log), n)
        self.wake()
        self.assertEqual(len(self.cmd), 3)

    def test_future_models_and_existing_models_need_no_allowlist(self):
        for model in ("unknown-future-model-101", "WSDCGQ12LM", "SNZB-02P",
                      "SNZB-02D", "SNZB-02DR2", "SNZB-02UL", "SNZB-02WD",
                      "TH01", "TH09Z", "TS0201", "ZY-ZTH02"):
            with self.subTest(model=model):
                self.assertEqual({r["metric"] for r in channels([device(model)])},
                                 {"temperature","humidity"})
        humid = device("unknown-humidity-only")
        humid["definition"]["exposes"] = [
            dict(type="numeric", name="humidity", property="humidity", access=1)]
        self.assertEqual([r["metric"] for r in channels([humid])], ["humidity"])
        self.c.discover([device("unknown-future-model-101")], self.now)
        self.wake()
        self.assertTrue(self.cmd[-1][0].endswith("/read"))

    def test_missing_or_ambiguous_capability_is_not_managed(self):
        def check(d):
            self.assertEqual(list(channels([d])), [])
        for prop in ("power","energy","presence","occupancy","contact","motion",
                     "smoke","water_leak"):
            d = device("mixed")
            d["definition"]["exposes"].append(dict(type="binary", name=prop, property=prop))
            check(d)
        d = device("thermostat")
        d["definition"]["exposes"].append(dict(type="climate",features=[]))
        check(d)
        d = device("unknown-no-exposes")
        d["definition"].pop("exposes")
        check(d)
        d = device("bad-cluster")
        d["endpoints"]["1"]["clusters"]["input"] = []
        check(d)
        d = device("multi-endpoint")
        d["endpoints"]["2"] = d["endpoints"]["1"]
        check(d)
        d = device("endpoint-specific")
        for f in d["definition"]["exposes"]:
            f.update(endpoint="remote")
        check(d)
        d = device("read-only-no-state")
        for f in d["definition"]["exposes"]:
            f.update(access=4)
        check(d)
        check(dict(device(), disabled=True))
        check(dict(device(), type="Coordinator"))

    def test_unsupported_unready_and_capability_loss_never_write(self):
        d = device("future-model")
        self.c.scope = "all"
        for flags in (dict(supported=False), dict(interview_completed=False),
                      dict(interviewing=True)):
            self.c.discover([dict(d, **flags)], self.now)
            self.assertTrue(self.c.rows)
            self.wake()
            self.c.tick(self.now+400000)
            self.assertFalse(self.cmd)
            self.assertFalse(any("silent" in r.get("active",{}) for r in self.c.rows.values()))
        self.c.discover([d], self.now)
        self.wake()
        self.reply(dataType=33)
        self.assertIsNone(next(iter(self.c.rows.values()))["actual"])
        self.wake(120000)
        self.assertTrue(self.cmd[-1][0].endswith("/read"))
        # Remove the capability with an outstanding transaction. Ignore late
        # readback and never configure the removed channel.
        d["definition"]["exposes"] = []
        self.c.discover([d], self.now)
        self.reply(high=3600)
        n = len(self.cmd)
        self.wake()
        self.assertFalse(self.c.rows)
        self.assertFalse(self.c.pending)
        self.assertEqual(len(self.cmd), n)

    def test_observe_has_no_radio_commands_for_new_models(self):
        self.c.scope = "observe"
        self.c.discover([device("unknown-model")], self.now)
        self.wake()
        self.assertEqual(len(self.c.rows), 2)
        self.assertFalse(self.cmd)
