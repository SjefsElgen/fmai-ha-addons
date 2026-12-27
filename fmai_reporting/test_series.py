import unittest
import base64
import zlib
import json
from traffic import Traffic

BASE = 'zigbee2mqtt/'
ADDR = '1'*16
NAME = 'SP05'
TOPIC = BASE+NAME


def series(*rows):
    encoded = '\n'.join(json.dumps(r) for r in rows).encode()
    return {'__fmai_series': base64.b64encode(zlib.compress(encoded, wbits=-15)).decode()}


def row(n):
    meta = dict(producer='p', epoch='e', topic=TOPIC, basis='publication', retain=False,
                source=dict(id=ADDR, kind='device'), sequence=str(n))
    return dict(__fmai_journal={'meta': meta}, current=0, power=0, energy=123.45)


class Series(unittest.TestCase):
    def setUp(self):
        self.stats = Traffic({}, lambda *args: None)
        self.stats.connect(0)
        self.stats.discover([dict(ieee_address=ADDR, friendly_name=NAME,
                                  definition={'model':'S60ZBTPF'})], BASE)

    def send(self, obj):
        self.stats.shared(obj, 1000, False, False, BASE)
        return self.stats.summary(self.stats.data['hour'])

    def test_physical_count_and_original_count(self):
        self.send({NAME: {'power': 0}})
        self.stats.observe(TOPIC, row(1), 1000, False, False, BASE)
        out = self.send(series(row(2), row(3), row(4)))
        self.assertEqual((out['mqtt'], out['shared'], out['fresh']), (3, 2, 4))

    def test_invalid_tail_rejects_whole_group(self):
        forged = row(2)
        forged['__fmai_journal']['meta']['source']['id'] = '2'*16
        for bad in [series(row(1), forged), series(row(2), row(1)), series(row(1), row(1)),
                    {'__fmai_series': '%%'}, series({'data':'a'*70000})]:
            out = self.send(bad)
            self.assertEqual(out['fresh'], 0)
        self.assertEqual(out['invalid_series'], 5)

    def test_all_eight_supported_and_old_pilot_excluded(self):
        accepted = ('SP01','SP02','SP05','SP06','SP07','SP08','SP09','SP10')
        excluded = ('SP03','SP04')
        addresses = {name: format(i+1, '016x') for i, name in enumerate(accepted+excluded)}
        self.stats.discover([dict(ieee_address=addresses[name], friendly_name=name,
                                  definition={'model':'S60ZBTPF'}) for name in addresses], BASE)
        for seq, name in enumerate(accepted+excluded, 1):
            original = row(seq)
            original['__fmai_journal']['meta'].update(
                topic=BASE+name, source=dict(id=addresses[name], kind='device'))
            out = self.send(json.dumps(series(original)).encode())
        self.assertEqual((out['mqtt'], out['shared'], out['fresh'], out['invalid_series']),
                         (10, 10, 8, 2))

    def test_every_physical_packet_even_invalid_json_or_retained(self):
        for packet in (b'{invalid', b'null', b'[]', b'x'*100001):
            out = self.send(packet)
        self.stats.shared(b'broken', 1000, True, False, BASE)
        self.stats.shared(b'broken', 1000, False, True, BASE)
        self.send(json.dumps({NAME:{'power':1}}).encode())
        out = self.stats.summary(self.stats.data['hour'])
        self.assertEqual((out['mqtt'], out['shared'], out['fresh'], out['invalid_series']),
                         (7, 7, 0, 5))

    def test_device_denominator_counts_unparseable_and_unmarked_packets(self):
        # The callback must call observe for every known native device topic,
        # even when the MQTT payload cannot be parsed or used by the controller.
        for body in (None, [], "bad", {"__fmai_journal": None},
                     {"__fmai_journal": {"meta": {"source": None}}}):
            self.stats.observe(TOPIC, body, 1000, False, False, BASE)
        self.stats.observe(TOPIC, row(1), 1000, False, False, BASE)
        self.stats.observe(TOPIC, row(1), 1000, False, True, BASE)
        self.stats.observe(TOPIC, row(2), 1000, True, False, BASE)
        self.send({NAME: {"power": 0}})
        out = self.send(series(row(3), row(4)))
        self.assertEqual((out["mqtt"], out["plug_device_mqtt"], out["plug_mqtt"],
                          out["shared"], out["invalid_device"], out["fresh"]),
                         (10, 8, 10, 2, 5, 3))

    def test_all_named_plugs_not_just_bundling_members_count(self):
        self.stats.discover([
            dict(ieee_address="1"*16, friendly_name="SP04", definition={"model":"other"}),
            dict(ieee_address="2"*16, friendly_name="T24", definition={"model":"SNZB"}),
        ], BASE)
        self.stats.observe(BASE+"SP04", {}, 1000, False, False, BASE)
        self.stats.observe(BASE+"T24", {}, 1000, False, False, BASE)
        out = self.send({})
        self.assertEqual((out["mqtt"], out["plug_device_mqtt"], out["plug_mqtt"]), (3, 1, 2))

    def test_recovery_republish_retained_and_roster_gap(self):
        self.stats.observe(BASE+"SP10", None, 1, False, False, BASE)
        self.stats.observe(TOPIC, row(1), 2, False, False, BASE)
        self.stats.observe(TOPIC, row(1), 3, False, False, BASE)
        self.stats.shared({"SP05":{}, "SP08":{}}, 4, False, False, BASE)
        self.stats.shared({"SP05":{}}, 5, True, False, BASE)
        out = self.stats.summary(self.stats.data["hour"])
        self.assertEqual((out["plug_mqtt"], out["wire"]["live"], out["fresh"]), (5,4,1))
        self.assertEqual(out["wire"]["groups"], {"SP05":{"2":1},"SP08":{"2":1}})
        log = []
        self.stats.log = lambda k,v: log.append((k,v))
        self.stats.observe(TOPIC, row(2), 300001, False, False, BASE)
        self.assertTrue(log[-1][1]["complete"])
        self.assertEqual(log[-1][1]["wire"], out["wire"] | {"SP05":2,"live":4})
