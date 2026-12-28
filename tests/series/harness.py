import sys,json,asyncio,time,base64,zlib,os
from pathlib import Path
from collections import defaultdict
from homeassistant.components import mqtt
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.const import EVENT_STATE_CHANGED
import paho.mqtt.client as paho
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from custom_components.fmai_plug_series import Receiver
from custom_components.fmai_plug_series.decoder import BASIC,ENERGY,TOPIC
root=Path(os.environ['FMAI_REPLAY_DIR'])
def get(f):return json.loads((root/f).read_text())
def add(m,k,v):
 if not m[k] or m[k][-1]!=v:m[k].append(v)
async def exercise(hass):
 source=get('hour.json')
 pins=source['pins']
 packets=get('replay19.json')
 now=[0]
 rx=Receiver(hass,source['id'],pins,lambda:now[0])
 stop=lambda:None
 sent=[]
 c=paho.Client(paho.CallbackAPIVersion.VERSION2)
 c.connect('127.0.0.1',29863)
 c.loop_start()
 def pub(topic,w,retain=False):return c.publish(topic,w,qos=1,retain=retain)
 async def sync():
  event=asyncio.Event()
  @callback
  def barrier(msg):event.set()
  off=await mqtt.async_subscribe(hass,'lab/barrier',barrier)
  await asyncio.sleep(.9)
  pub('lab/barrier','ok')
  await asyncio.wait_for(event.wait(),5)
  off()
  await hass.async_block_till_done()
 try:
  await asyncio.sleep(1.1)
  configs=[row for f in root.glob('discovery*.json') for row in get(f.name)]
  for row in configs:pub(row['topic'],json.dumps(row['payload']),True)
  pub('zigbee2mqtt/bridge/state','{"state":"online"}',True)
  await asyncio.sleep(1)
  await sync()
  registry=er.async_get(hass)
  ids={}
  for name in pins:
   for k in BASIC+(('energy',) if name=='SP04' else ENERGY):
    entity,topic=rx.resolve(name,k)
    ids[name,k]=entity.entity_id
  print('resolved',len(ids))
  scope=json.dumps({'registration':source['id'],'pins':pins})
  flow=await hass.config_entries.flow.async_init('fmai_plug_series',context={'source':'user'},data={'scope':scope})
  assert flow['type']=='create_entry',flow.get('errors')
  entry=flow['result']
  await hass.async_block_till_done()
  rx=entry.runtime_data
  rx.clock=lambda:now[0]
  await sync()
  pub('zigbee2mqtt/fmai/plug-probe','f5f42db3-036a-48fe-a75c-86f7ec054322')
  await sync()
  assert rx.active
  print('checks: config entry and readiness verified')
  expected=defaultdict(list);actual=defaultdict(list)
  for line in source['rows']:
   d=json.loads(line);name=d['__fmai_journal']['meta']['topic'][-4:]
   for k in BASIC+ENERGY:
    if k in d and (name,k) in ids:add(expected,ids[name,k],float(d[k]))
  @callback
  def state(evt):
   d=evt.data;s=d['new_state']
   if s and d['entity_id'] in expected and s.state not in ('unavailable','unknown'):
    add(actual,d['entity_id'],float(s.state))
  unlisten=hass.bus.async_listen(EVENT_STATE_CHANGED,state)
  barrier=asyncio.Event()
  @callback
  def monitor(msg):
   sent.append(msg.topic)
   if len(sent)==len(packets):barrier.set()
  monitor_off=await mqtt.async_subscribe(hass,'zigbee2mqtt/#',monitor)
  await asyncio.sleep(.9)
  sent.clear()
  # Step virtual wall time only for replay expiry. MQTT and HA are real.
  started=time.monotonic()
  for j,p in enumerate(packets):
   now[0]=p['at']/1000
   pub(p['topic'],p['w'])
   async with asyncio.timeout(4):
    while len(sent)<=j:await asyncio.sleep(.002)
  await sync()
  print('physical',len(sent),'accepted',rx.accepted,'rejected',rx.rejected,'elapsed',time.monotonic()-started)
  print('ordered values',sum(map(len,actual.values())),sum(map(len,expected.values())))
  print('mismatches',[(k,len(expected[k]),len(actual[k])) for k in expected if expected[k]!=actual[k]][:12])
  assert not rx.rejected and all(expected[k]==actual[k] for k in expected)
  assert len(sent)==len(packets)
  monitor_off();unlisten()
  bundle=next(p for p in reversed(packets) if p['topic']==TOPIC)
  count=rx.accepted
  pub(TOPIC,bundle['w'])
  await sync()
  assert rx.accepted==count and rx.rejected==0
  b=json.loads(bundle['w'])
  raw=zlib.decompress(base64.b64decode(b['__fmai_series']),-15)
  wires=raw.split(b'\n')
  edited=json.loads(wires[-1])
  sig=edited['__fmai_journal']['signature']
  wires[-1]=wires[-1].replace(sig.encode(),(('a' if sig[0]!='a' else 'b')+sig[1:]).encode())
  bad={'__fmai_series':base64.b64encode(zlib.compress(b'\n'.join(wires),wbits=-15)).decode()}
  pub(TOPIC,json.dumps(bad))
  await sync()
  assert rx.rejected==1 and rx.accepted==count and not rx.active
  assert await hass.config_entries.async_reload(entry.entry_id)
  await sync()
  rx=entry.runtime_data
  pub('zigbee2mqtt/fmai/plug-probe','f5f42db3-036a-48fe-a75c-86f7ec054322')
  await sync()
  assert rx.active
  print('checks: duplicate, invalid signature, fail closed and reload')
  for name in ('SP02','SP07','SP04'):
   for on in (False, True):
    pub('zigbee2mqtt/'+name,json.dumps({'state':'ON' if on else 'OFF'}))
    await asyncio.sleep(.08)
    uid='0x'+pins[name]+'_switch_zigbee2mqtt'
    es=[x['entity_id'] for x in configs if x['entity_id'].startswith('switch.'+name.lower()) and x['payload'].get('value_template','').find('"state"')>=0]
    assert len(es)==1
    ent=next(x for x in configs if x['entity_id']==es[0])
    eid=registry.async_get_entity_id('switch','mqtt',ent['payload']['unique_id'])
    assert hass.states.get(eid).state==('on' if on else 'off')
  print('checks: real relay Discovery OFF/ON for SP02 SP07 SP04')
 finally:
  stop();c.disconnect();c.loop_stop()
