import copy
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

import plugs
from reporting import Controller, BASE, RESPONSE, REQUEST


class PlugEvidence(unittest.TestCase):
    def setUp(self):
        self.now = 1800000000000
        self.sent = []
        self.ieee = "a"*16
        self.d = dict(friendly_name="SP05", ieee_address="0x"+self.ieee, type="Router",
                      supported=True, interview_completed=True, software_build_id="2.0.2",
                      definition=dict(model="synthetic",vendor="SONOFF"),
                      endpoints={"1":{"clusters":{"input":[plugs.CLUSTER]}}})
        self.pin = dict(name="SP05", ieee=self.ieee, endpoint=1, vendor="SONOFF",
                        firmware="2.0.2", model="synthetic", power_scale="1/10", repair=True)
        self.start({})

    def start(self, state):
        self.c = Controller(state, "all", lambda t,v:self.sent.append((t,v)) or True,
                            lambda e:self.fail("unexpected temperature incident"))
        self.c.online = self.c.version = True
        self.c.started = self.now
        self.c.discover([self.d],self.now)
        self.r = self.c.plug_topics[BASE+"SP05"]
        self.ch = self.r["channels"]["power"]

    def contact(self, step=2000, seq=None):
        self.now += step
        stamp = datetime.fromtimestamp(self.now/1000,timezone.utc).isoformat()
        meta = dict(epoch="e",sequence=self.now if seq is None else seq,topic=BASE+"SP05",
                    basis="publication",at=stamp,source=dict(kind="device",id=self.ieee))
        body = dict(power=42,current=0.2,energy=123.4,voltage=232,state="ON",last_seen=stamp)
        body["__fmai_journal"] = dict(meta=meta)
        before = copy.deepcopy(body)
        self.c.plug_wake(meta["topic"],body,self.now)
        self.assertEqual(before,body)

    def read(self, **overrides):
        topic, data = self.sent[-1]
        self.assertEqual(topic, REQUEST+"read")
        cfg = dict(direction=0,status=0,attrId=1291,dataType=0x29,minRepIntval=1,
                   maxRepIntval=1800,repChange=5)
        cfg.update(overrides)
        self.c.response(RESPONSE+"read",dict(status="ok",transaction=data["transaction"],
                        data=dict(data,configs=[cfg])),self.now)

    def test_unpinned_observes_without_writing_or_dropping_reports(self):
        self.contact(plugs.DAY)
        for i in range(200):
            self.contact(100)
        self.contact(seq=self.now)
        self.assertEqual(self.r["publications"],201)
        self.assertEqual(self.r["same_vector"],200)
        self.assertFalse(self.sent)
        self.assertFalse(self.c.rows)

    def test_strict_identity_scale_and_datatype(self):
        self.c.pins["SP05"] = dict(self.pin,firmware="other")
        self.contact(plugs.DAY)
        self.assertFalse(self.sent)
        self.c.pins["SP05"] = self.pin
        self.contact()
        self.read(dataType=0x21)
        self.assertNotIn("verified_at",self.ch)
        self.assertFalse(plugs.VERIFIED_SCALES)
        self.r["channels"]["current"]["due"] = self.now+2*plugs.DAY
        self.contact(plugs.DAY)
        self.read()
        self.contact()
        self.assertEqual([t for t,d in self.sent],[REQUEST+"read"]*2)
        self.d["software_build_id"] = "2.0.6"
        self.c.discover([self.d],self.now)
        self.contact(plugs.DAY)
        self.assertEqual(len(self.sent),2)

    @patch.dict(plugs.VERIFIED_SCALES,{("SONOFF","synthetic","2.0.2","power"):"1/10"})
    def test_lost_configure_restart_requires_physical_read(self):
        self.c.pins["SP05"] = self.pin
        self.r["channels"]["current"]["due"] += 4*plugs.DAY
        self.contact(plugs.DAY)
        self.read()
        snapshots = []
        def commit():
            self.assertEqual(len(self.sent), 1)
            snapshots.append(copy.deepcopy(self.c.state))
            return True
        self.c.commit_plug_attempt = commit
        self.contact()
        self.assertEqual(self.sent[-1][0],REQUEST+"configure")
        cmd = self.sent[-1][1]
        self.assertEqual((cmd["attribute"],cmd["minimum_report_interval"],
                          cmd["maximum_report_interval"],cmd["reportable_change"]),
                         ("activePower",60,120,5))
        self.c.tick(self.now+20001)
        self.start(snapshots[0])
        self.c.pins["SP05"] = self.pin
        self.contact(90000)
        self.read(minRepIntval=60,maxRepIntval=120)
        self.assertEqual(self.ch["healed_at"],self.now)
        self.assertEqual(len(self.sent),3)

    def test_unsupported_stops_and_unknown_names_are_ignored(self):
        self.c.pins["SP05"] = self.pin
        self.contact(plugs.DAY)
        self.read(status=0x86)
        self.assertTrue(self.ch["unsupported"])
        self.assertIsNone(plugs.request(self.r,"power",self.pin,self.now+plugs.DAY))
        self.c.discover([dict(self.d,friendly_name="SP03")],self.now)
        self.assertFalse(self.c.plug_topics)

    @patch.dict(plugs.VERIFIED_SCALES,{("SONOFF","synthetic","2.0.2","power"):"1/10"})
    def test_storage_timeout_prevents_configure(self):
        self.c.pins["SP05"] = self.pin
        self.r["channels"]["current"]["due"] += 4*plugs.DAY
        self.contact(plugs.DAY)
        self.read()
        self.c.commit_plug_attempt = lambda: False
        self.contact()
        self.assertTrue(self.ch["blocked"])
        self.assertEqual(self.ch["error"], "attempt_not_confirmed")
        self.assertEqual(len(self.sent), 1)
        self.contact(90000)
        self.read()
        self.contact()
        self.assertEqual([t for t,d in self.sent], [REQUEST+"read"]*2)
