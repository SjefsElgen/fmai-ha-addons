import unittest
from test_series import series, row, BASE, ADDR
from traffic import Traffic

TOPIC = BASE + 'SP04'
def meter(n, **kwargs):
    r=row(n)
    r['__fmai_journal']['meta']['topic']=TOPIC
    r.update(kwargs)
    return r

class MeterSeries(unittest.TestCase):
    def setUp(self):
        self.stats=Traffic({},lambda *args:None)
        self.stats.connect(0)
        self.stats.discover([dict(ieee_address=ADDR,friendly_name='SP04',
                                  definition={'model':'4512789'}),
                             dict(ieee_address='2'*16,friendly_name='SP05',
                                  definition={'model':'S60ZBTPF'})],BASE)
    def observe(self, payload, retain=False, dup=False):
        self.stats.observe(TOPIC,payload,1000,retain,dup,BASE)
        return self.stats.summary(self.stats.data['hour'])
    def test_direct_series_one_delivery_many_originals(self):
        first=meter(1,current=1.9,energy=1054.02)
        out=self.observe(first)
        p=series(meter(2,current=1.9,energy=1054.02),
                 meter(3,current=1.904,energy=1054.02),
                 meter(4,current=1.904,energy=1054.03))
        p.update(current=1.904,energy=1054.03)
        out=self.observe(p)
        self.assertEqual((out['mqtt'],out['plug_device_mqtt'],out['plug_mqtt'],
                          out['shared'],out['fresh']), (2,2,2,0,4))
        self.assertEqual(out['wire'].get('meter_series'),1)
        r=self.stats.data['hour']['devices'][ADDR]
        self.assertEqual(r['fields']['current'],[4,1])
        self.assertEqual(r['fields']['energy'],[4,1])
        self.assertEqual(r['same'],1)
    def test_direct_series_wrong_hardware_is_atomic(self):
        forged=meter(2)
        forged['__fmai_journal']['meta']['source']['id']='2'*16
        out=self.observe(series(meter(1),forged))
        self.assertEqual((out['mqtt'],out['plug_mqtt'],out['fresh'],out['invalid_device']),(1,1,0,1))
    def test_direct_series_rejects_wrong_topic_mixed_and_bad_sequence(self):
        wrong=meter(2)
        wrong['__fmai_journal']['meta']['topic']=BASE+'SP05'
        wrong['__fmai_journal']['meta']['source']['id']='2'*16
        nested=meter(2, __fmai_series='invalid')
        for bad in (series(meter(1),wrong),series(meter(2),meter(1)),
                    series(meter(1),meter(1)),series(meter(1),nested),
                    series(meter(1),meter(2,current=float('nan'))),
                    {'__fmai_series':'%%'}):
            out=self.observe(bad)
        self.assertEqual((out['mqtt'],out['fresh'],out['invalid_device']),(6,0,6))
    def test_no_new_original_on_mqtt_dup_or_retained(self):
        p=series(meter(1),meter(2))
        self.observe(p,retain=True)
        out=self.observe(p,dup=True)
        self.assertEqual((out['plug_mqtt'],out['fresh'],out['wire']['retained'],out['wire']['dup']),(2,0,1,1))
    def test_single_expansion_and_window_denominator(self):
        out=self.observe(meter(1))
        self.observe(series(meter(2),meter(3)))
        self.stats.observe(TOPIC,meter(4),3600000,False,False,BASE)
        out=self.stats.summary(self.stats.data['last_hour'])
        self.assertEqual((out['mqtt'],out['plug_mqtt'],out['fresh'],out['wire']['meter_series']),
                         (2,2,3,1))
        self.assertTrue(out['complete'])
        now=self.stats.summary(self.stats.data['hour'])
        self.assertEqual((now['mqtt'],now['fresh']),(1,1))
    def test_meter_scope_stays_out_of_shared(self):
        self.stats.shared(series(meter(1)),1000,False,False,BASE)
        out=self.stats.summary(self.stats.data['hour'])
        self.assertEqual((out['mqtt'],out['fresh'],out['invalid_series']),(1,0,1))
    def test_model_scope_and_bounds(self):
        self.stats.discover([dict(ieee_address=ADDR,friendly_name='SP04',definition={'model':'other'})],BASE)
        out=self.observe(series(meter(1),meter(2)))
        self.assertEqual((out['mqtt'],out['fresh'],out['invalid_device']),(1,0,1))
        self.stats.discover([dict(ieee_address=ADDR,friendly_name='SP04',definition={'model':'4512789'})],BASE)
        out=self.observe(series(*[meter(n) for n in range(1,18)]))
        self.assertEqual((out['mqtt'],out['fresh'],out['invalid_device']),(2,0,2))
