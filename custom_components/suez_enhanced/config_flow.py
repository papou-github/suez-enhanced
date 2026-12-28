"""UI setup for SUEZ Enhanced."""
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import selector
from homeassistant.const import CONF_USERNAME, CONF_PASSWORD
from pysuez.suez_client import SuezClient
from .const import DOMAIN, CONF_COUNTER_ID
from .api_client import async_close_client
from .tariffs import parse_tariffs
from .poll_schedule import DEFAULT_RESUME_TIME

class SuezEnhancedConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    @staticmethod
    def async_get_options_flow(config_entry):
        return SuezEnhancedOptionsFlow()

    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            client = SuezClient(user_input[CONF_USERNAME], user_input[CONF_PASSWORD], None)
            try:
                await client._connect()
                counter_id = await client.find_counter()
                if not counter_id:
                    errors["base"] = "cannot_connect"
                else:
                    await self.async_set_unique_id(str(counter_id))
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title=str(counter_id), data={**user_input, CONF_COUNTER_ID: str(counter_id)})
            except Exception:
                errors["base"] = "cannot_connect"
            finally:
                await async_close_client(client)
        schema = vol.Schema({vol.Required(CONF_USERNAME): str, vol.Required(CONF_PASSWORD): str})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)


class SuezEnhancedOptionsFlow(config_entries.OptionsFlow):
    """Allow users to disable automatic historical continuity."""

    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                parse_tariffs(user_input.get("tariff_history", ""))
            except ValueError:
                errors["tariff_history"] = "invalid_tariff_history"
            else:
                return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            errors=errors,
            data_schema=vol.Schema({
                vol.Required(
                    "history_sync_enabled",
                    default=self.config_entry.options.get("history_sync_enabled", True),
                ): bool,
                vol.Required("price_per_m3", default=self.config_entry.options.get("price_per_m3", 0.0)): vol.All(vol.Coerce(float), vol.Range(min=0, max=100)),
                vol.Optional("tariff_history", default=(user_input or self.config_entry.options).get("tariff_history", "")): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
                vol.Required("daily_resume_time", default=self.config_entry.options.get("daily_resume_time", DEFAULT_RESUME_TIME)): selector.TimeSelector(),
                vol.Required("older_history_import_enabled", default=self.config_entry.options.get("older_history_import_enabled", False)): bool,
            }),
        )
