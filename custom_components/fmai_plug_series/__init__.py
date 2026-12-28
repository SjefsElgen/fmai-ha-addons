"""Ordered multi-reading delivery to the existing MQTT sensors only."""
import hashlib
import re
import logging
import time
from homeassistant.components import mqtt, sensor
from homeassistant.components.mqtt.models import ReceiveMessage
from homeassistant.components.mqtt.sensor import MqttSensor
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.core import callback
from homeassistant.const import __version__ as CORE_VERSION
from homeassistant.helpers import entity_registry as er
from .decoder import Decoder, BASIC, ENERGY, TOPIC, canonical

_LOGGER = logging.getLogger(__name__)
PROBE = "zigbee2mqtt/fmai/plug-probe"
READY = "zigbee2mqtt/fmai/plug-ready"
SHARED = "zigbee2mqtt/fmai/plug-readings"


class Receiver:
    def __init__(self, hass, registration, pins, clock=time.time):
        self.hass, self.clock = hass, clock
        self.decoder = Decoder(registration, pins)
        self.scope = hashlib.sha256(canonical([*self.decoder.stream, registration["public_key"]["x"], pins])).hexdigest()
        self.active = False
        self.cursor = self.accepted = self.rejected = 0

    def resolve(self, name, key):
        uid = "0x"+self.decoder.pins[name]+"_"+key+"_zigbee2mqtt"
        entity_id = er.async_get(self.hass).async_get_entity_id("sensor", "mqtt", uid)
        entity = self.hass.data[sensor.DATA_COMPONENT].get_entity(entity_id)
        topic = SHARED if key in BASIC and name != "SP04" else "zigbee2mqtt/"+name
        if (not isinstance(entity, MqttSensor) or entity.unique_id != uid or
            entity._config.get("state_topic") != topic or entity._config.get("expire_after")):
            raise ValueError("MQTT sensor contract mismatch")
        return entity, topic

    def verify_entities(self):
        # An incompatible Core must not enable series mode on the sender.
        if CORE_VERSION != "2026.11.0":
            raise ValueError("untested Core")
        for name in self.decoder.pins:
            for key in BASIC + (("energy",) if name == "SP04" else ENERGY):
                entity, _ = self.resolve(name,key)
                if not callable(getattr(entity,"_state_message_received",None)):
                    raise ValueError("MQTT receiver unavailable")

    async def probe(self, msg):
        if msg.retain or not re.fullmatch("[0-9a-f-]{36}",msg.payload):
            return
        try:
            self.verify_entities()
        except (ValueError, KeyError, AttributeError):
            self.active = False
            return
        self.not_before = self.clock()
        await mqtt.async_publish(self.hass,READY,msg.payload+":"+self.scope)
        self.active = True

    @callback
    def receive(self, msg):
        try:
            if not self.active:
                return
            if msg.retain or msg.topic != TOPIC:
                raise ValueError("unexpected delivery")
            records = self.decoder.unpack(msg.payload)
            now = self.clock()
            if records[-1][0] <= self.cursor:
                return
            if records[0][0] <= self.cursor:
                raise ValueError("overlap")
            work = []
            for seq, name, at, body in records:
                if at < self.not_before or not -2 <= now-at <= 30:
                    raise ValueError("stale live delivery")
                routed = {}
                fields = BASIC + (("energy",) if name == "SP04" else ENERGY)
                for k in fields:
                    if k not in body:
                        continue
                    entity, topic = self.resolve(name, k)
                    if topic not in routed:
                        payload = canonical({name:body} if topic==SHARED else body).decode()
                        routed[topic] = ReceiveMessage(topic,payload,0,False,topic,at)
                    work.append((seq, entity, routed[topic]))
            # Resolve and authenticate every row before touching any live sensor.
            for seq, entity, packet in work:
                previous = entity.native_value
                entity._state_message_received(packet)
                if entity.native_value != previous or entity.force_update:
                    entity.async_write_ha_state()
            self.cursor = records[-1][0]
            self.accepted += len(records)
        except Exception as exc:
            self.rejected += 1
            if self.active:
                self.active = False
                self.hass.async_create_task(mqtt.async_publish(self.hass, READY, "offline"))
            _LOGGER.error("FMAI plug series rejected (%s)",type(exc).__name__)

    async def start(self):
        return await mqtt.async_subscribe(self.hass, TOPIC, self.receive)


async def async_setup_entry(hass, entry):
    if not mqtt.is_connected(hass):
        raise ConfigEntryNotReady("Waiting for MQTT")
    receiver = Receiver(hass,entry.data["registration"],entry.data["pins"])
    entry.runtime_data = receiver
    entry.async_on_unload(await receiver.start())
    entry.async_on_unload(await mqtt.async_subscribe(hass, PROBE, receiver.probe))
    return True

async def async_unload_entry(hass, entry):
    if mqtt.is_connected(hass):
        await mqtt.async_publish(hass, READY, "offline")
    return True
