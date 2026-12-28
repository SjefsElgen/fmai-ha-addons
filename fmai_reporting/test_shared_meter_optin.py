import unittest
from test_series import series, row, BASE, ADDR
from traffic import Traffic

METER = '2'*16

def meter(n, **fields):
    r = row(n)
    r['__fmai_journal']['meta'].update(topic=BASE+'SP04', source={'kind':'device','id':METER})
    r.update(current=1.9, power=450, voltage=238, energy=1061.01, state='ON')
    r.update(fields)
    return r

def rig(opt=None, model='4512789', addr=METER):
    t = Traffic({}, lambda *a: None, shared_meter_id=opt)
    t.connect(0)
    t.discover([dict(ieee_address=ADDR,friendly_name='SP05',definition={'model':'S60ZBTPF'}),
                dict(ieee_address=addr,friendly_name='SP04',definition={'model':model})], BASE)
    return t

def send(t, *rows, retain=False, dup=False):
    t.shared(series(*rows), 1000, retain, dup, BASE)
    return t.summary(t.data['hour'])

class SharedMeterOptIn(unittest.TestCase):
    def test_default_and_wrong_registration_reject_whole_mixed_series(self):
        for opt, model, addr in [(None,'4512789',METER), (ADDR,'4512789',METER),
                                  (METER,'S60ZBTPF',METER),(METER,'4512789','3'*16)]:
            t=rig(opt, model, addr)
            s=send(t,row(1),meter(2))
            self.assertEqual((s['plug_mqtt'],s['fresh'],s['invalid_series']),(1,0,1))

    def test_mixed_exact_scope_one_delivery_and_all_originals(self):
        t=rig(METER)
        s=send(t,row(1),meter(2),meter(3),meter(4,current=1.901),row(5),meter(6,energy=1061.02))
        self.assertEqual((s['plug_device_mqtt'],s['plug_mqtt'],s['fresh'],s['invalid_series']),(0,1,6,0))
        self.assertEqual(s['wire']['groups'],{'SP04':{'2':1},'SP05':{'2':1}})
        stats=t.data['hour']['devices'][METER]
        self.assertEqual(stats['fields']['current'],[4,2])
        self.assertEqual(stats['fields']['energy'],[4,1])
        self.assertEqual(stats['same'],1)

    def test_bad_tail_has_no_partial_effect(self):
        bad_s60=row(3); bad_s60['current']=float('nan')
        for bad in [meter(1), meter(3,current=float('nan')), meter(3,__fmai_series='x'), bad_s60]:
            t=rig(METER)
            s=send(t,row(1),meter(2),bad)
            self.assertEqual((s['plug_mqtt'],s['fresh'],s['invalid_series']),(1,0,1))

    def test_mixed_epochs_wrong_source_or_retained_original_rejected(self):
        for prop,val in [('epoch','other'),('source',{'kind':'device','id':ADDR}),('retain',True),('producer','other')]:
            t=rig(METER); r=meter(2); r['__fmai_journal']['meta'][prop]=val
            s=send(t,row(1),r)
            self.assertEqual((s['plug_mqtt'],s['fresh'],s['invalid_series']),(1,0,1))

    def test_dup_and_retained_are_physical_not_originals(self):
        t=rig(METER)
        send(t,row(1),meter(2),retain=True)
        s=send(t,row(1),meter(2),dup=True)
        self.assertEqual((s['plug_mqtt'],s['fresh'],s['wire']['dup'],s['wire']['retained']),(2,0,1,1))

    def test_direct_meter_remains_supported_with_opt_in(self):
        t=rig(METER)
        t.observe(BASE+'SP04',series(meter(1),meter(2)),1000,False,False,BASE)
        s=send(t,row(3),meter(4,current=1.905))
        self.assertEqual((s['plug_device_mqtt'],s['plug_mqtt'],s['fresh'],s['invalid_series']),(1,2,4,0))

class Combined(unittest.TestCase):
    def test_series_and_lifecycle(self):
        t=rig(METER)
        t.control(100,False,False)
        t.control(101,False,False)
        for n in (48,49):
            t.shared(series(*(meter(i+1) for i in range(n))),200+n,False,False,BASE,combined=True)
        s=t.summary(t.data['hour'])
        self.assertEqual((s['plug_mqtt'],s['fresh'],s['invalid_series']),(4,48,1))
        self.assertEqual((s['wire']['combined'],s['wire']['control'],s['wire']['live']),(2,2,4))
