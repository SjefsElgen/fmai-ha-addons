"""Local setup, bound to an already enrolled public key and exact hardware."""
import json
import voluptuous as vol
from homeassistant.config_entries import ConfigFlow
from . import Receiver

class Flow(ConfigFlow, domain="fmai_plug_series"):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input:
            try:
                scope = json.loads(user_input["scope"])
                receiver = Receiver(self.hass, scope["registration"], scope["pins"])
                receiver.verify_entities()
            except (ValueError, TypeError, KeyError, AttributeError):
                errors["base"] = "invalid_scope"
            else:
                await self.async_set_unique_id("fmai_plug_series")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title="FMAI plug series", data=scope)
        return self.async_show_form(step_id="user", data_schema=vol.Schema({vol.Required("scope"):str}), errors=errors)
