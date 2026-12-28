import asyncio,tempfile,logging,os,sys
logging.basicConfig(level=logging.WARNING)
from types import MappingProxyType
from homeassistant import bootstrap,loader
from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntry
async def main(root):
 open(os.path.join(root,"configuration.yaml"),"w").write("{}\n")
 os.symlink(os.path.abspath("../../custom_components"),root+"/custom_components")
 hass=HomeAssistant(root)
 hass.config.skip_pip=True
 loader.async_setup(hass)
 cfg={'homeassistant':{'name':'FMAI lab','latitude':60.0,'longitude':10.0,'elevation':0,'time_zone':'UTC','unit_system':'metric','country':'NO'},'http':{'server_host':['127.0.0.1'],'server_port':28123},'sensor':{},'switch':{},'automation':[]}
 try:
  assert await bootstrap.async_from_config_dict(cfg,hass)
  entry=ConfigEntry(domain='mqtt',title='Local Mosquitto',version=2,minor_version=1,source='user',unique_id=None,data={'broker':'127.0.0.1','port':29863,'protocol':'5'},options={},subentries_data=[],discovery_keys=MappingProxyType({}))
  await hass.config_entries.async_add(entry)
  await hass.async_start()
  await hass.async_block_till_done()
  print('HA MQTT',entry.state,entry.reason,entry.error_reason_translation_key)
  assert entry.state.value=='loaded'
  from harness import exercise
  await exercise(hass)
 finally:
  await hass.async_stop(force=True)
with tempfile.TemporaryDirectory() as root:asyncio.run(main(root))
