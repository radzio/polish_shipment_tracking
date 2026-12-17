import aiohttp
import voluptuous as vol
import uuid
import json
import logging
from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession

from .const import (
    DOMAIN,
    CONF_COURIER,
    CONF_PHONE,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_TOKEN_EXPIRES_AT,
    CONF_REFRESH_EXPIRES_AT,
    CONF_DEVICE_UID,
    CONF_ID_TOKEN,
    CONF_SESSION_ID,
    CONF_SESSION_REGISTERED,
    CONF_COOKIE,
    CONF_ALLEGRO_HOST,
    CONF_ALLEGRO_CONTEXT,
    CONF_ADDRESS_TOKEN,
    CONF_UPS_LOCALE,
    CONF_CALLBACK_URL,
)
from .api_helpers import normalize_phone

_LOGGER = logging.getLogger(__name__)

COURIERS = ["inpost", "dpd", "dhl", "pocztex", "gls", "allegro", "ups", "orlen"]

class ShipmentTrackingConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):

    VERSION = 1

    def __init__(self):
        self.courier = None
        self.phone = None
        self.email = None
        self.allegro_context = None
        self.allegro_host = None
        self.api_instance = None
        self.temp_data = {}
        self.device_uid = uuid.uuid4().hex
        self.inpost_login = None

    def _dhl_session(self) -> aiohttp.ClientSession:
        """A cookieless session for one DHL login (stirante f15576a).

        DhlApi carries its own cookies. HA's shared session has a cookie jar
        that may hold another DHL account's access-token, which would then
        log this account in as that one.
        """
        return async_create_clientsession(self.hass, cookie_jar=aiohttp.DummyCookieJar())

    async def async_step_user(self, user_input=None):
        errors = {}
        
        if user_input is not None:
            self.courier = user_input[CONF_COURIER]
            if self.courier == "pocztex":
                return await self.async_step_pocztex_credentials()
            if self.courier == "gls":
                return await self.async_step_gls_credentials()
            if self.courier == "allegro":
                return await self.async_step_allegro_credentials()
            if self.courier == "ups":
                return await self.async_step_ups_credentials()
            if self.courier == "inpost":
                return await self.async_step_inpost_login()
            return await self.async_step_phone()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_COURIER, default="inpost"): vol.In(COURIERS),
            }),
            errors=errors,
        )

    async def async_step_phone(self, user_input=None):
        errors = {}

        if user_input is not None:
            raw_phone = str(user_input[CONF_PHONE])
            self.phone = normalize_phone(raw_phone)

            session = async_get_clientsession(self.hass)

            try:
                if self.courier == "dpd":
                    from .api_dpd import DpdApi
                    self.api_instance = DpdApi(session)
                    await self.api_instance.send_sms_code(self.phone)

                elif self.courier == "orlen":
                    from .api_orlen import OrlenApi
                    self.api_instance = OrlenApi(session)
                    await self.api_instance.send_code(self.phone, self.device_uid)

                elif self.courier == "dhl":
                    from .api_dhl import DhlApi
                    self.api_instance = DhlApi(self._dhl_session())
                    await self.api_instance.generate_code(self.phone)

                return await self.async_step_sms()

            except Exception as e:
                _LOGGER.exception("Login failed for %s: %s", self.courier, e)
                errors["base"] = "auth_error"

        return self.async_show_form(
            step_id="phone",
            data_schema=vol.Schema({
                vol.Required(CONF_PHONE): str,
            }),
            errors=errors,
            description_placeholders={"courier": self.courier.upper() if self.courier else ""},
        )

    async def async_step_pocztex_credentials(self, user_input=None):
        errors = {}

        if user_input is not None:
            email = str(user_input[CONF_EMAIL]).strip()
            password = str(user_input[CONF_PASSWORD])

            if (
                self.source == config_entries.SOURCE_REAUTH
                and self.email
                and email.lower() != str(self.email).lower()
            ):
                errors["base"] = "reauth_wrong_account"
            else:
                session = async_get_clientsession(self.hass)
                from .api_pocztex import PocztexApi, PocztexAuthError
                try:
                    api = PocztexApi(session)
                    data = await api.login(email, password)

                    entry_tokens = {
                        CONF_TOKEN: data.get("access_token"),
                        CONF_REFRESH_TOKEN: data.get("refresh_token"),
                        CONF_TOKEN_EXPIRES_AT: api._expires_at,
                        CONF_REFRESH_EXPIRES_AT: api._refresh_expires_at,
                    }
                    if self.source == config_entries.SOURCE_REAUTH:
                        return self._async_finish_reauth(entry_tokens)
                    return self.async_create_entry(
                        title=f"{self.courier.upper()} ({email})",
                        data={
                            CONF_COURIER: self.courier,
                            CONF_EMAIL: email,
                            **entry_tokens,
                        }
                    )
                except PocztexAuthError as e:
                    _LOGGER.warning("Pocztex rejected the login: %s", e)
                    errors["base"] = "pocztex_invalid_credentials"
                except Exception as e:
                    _LOGGER.exception("Pocztex login failed: %s", e)
                    errors["base"] = "auth_error"

        return self.async_show_form(
            step_id="pocztex_credentials",
            data_schema=vol.Schema({
                vol.Required(CONF_EMAIL): str,
                vol.Required(CONF_PASSWORD): str,
            }),
            errors=errors,
        )

    async def async_step_gls_credentials(self, user_input=None):
        errors = {}

        if user_input is not None:
            raw_phone = str(user_input[CONF_PHONE])
            phone = normalize_phone(raw_phone)
            password = str(user_input[CONF_PASSWORD])

            if (
                self.source == config_entries.SOURCE_REAUTH
                and self.phone
                and normalize_phone(self.phone) != phone
            ):
                errors["base"] = "reauth_wrong_account"
            else:
                try:
                    from .api_gls import GlsApi
                    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as gls_session:
                        api = GlsApi(gls_session, session_id=str(uuid.uuid4()))
                        data = await api.login(phone, password)

                    entry_tokens = {
                        CONF_TOKEN: data.get("access_token"),
                        CONF_REFRESH_TOKEN: data.get("refresh_token"),
                        CONF_ID_TOKEN: data.get("id_token"),
                        CONF_TOKEN_EXPIRES_AT: data.get("token_expires_at"),
                        CONF_SESSION_ID: data.get("session_id"),
                        CONF_SESSION_REGISTERED: data.get("session_registered"),
                    }
                    if self.source == config_entries.SOURCE_REAUTH:
                        return self._async_finish_reauth(entry_tokens)
                    return self.async_create_entry(
                        title=f"{self.courier.upper()} ({phone})",
                        data={
                            CONF_COURIER: self.courier,
                            CONF_PHONE: phone,
                            **entry_tokens,
                        }
                    )
                except Exception as e:
                    _LOGGER.exception("GLS login failed: %s", e)
                    errors["base"] = "auth_error"

        return self.async_show_form(
            step_id="gls_credentials",
            data_schema=vol.Schema({
                vol.Required(CONF_PHONE): str,
                vol.Required(CONF_PASSWORD): str,
            }),
            errors=errors,
        )

    async def async_step_allegro_credentials(self, user_input=None):
        errors = {}

        if user_input is not None:
            cookie = str(user_input[CONF_COOKIE]).strip()
            context = user_input[CONF_ALLEGRO_CONTEXT]
            label = str(user_input.get("name") or "").strip()

            try:
                from .api_allegro import AllegroApi, ALLEGRO_HOSTS
                if self.source == config_entries.SOURCE_REAUTH:
                    # Keep the account's own context/host; only the cookie is renewed.
                    context = self.allegro_context or context
                    host = self.allegro_host or ALLEGRO_HOSTS.get(context, "allegro.pl")
                else:
                    host = ALLEGRO_HOSTS.get(context, "allegro.pl")
                # Validate the cookie on an isolated session so the check never
                # touches HA's shared cookie jar.
                async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as allegro_session:
                    api = AllegroApi(allegro_session, cookie=cookie, host=host)
                    await api.validate()

                if self.source == config_entries.SOURCE_REAUTH:
                    return self._async_finish_reauth({
                        CONF_COOKIE: cookie,
                        CONF_ALLEGRO_HOST: host,
                        CONF_ALLEGRO_CONTEXT: context,
                    })

                title_suffix = label or context.capitalize()
                return self.async_create_entry(
                    title=f"Allegro ({title_suffix})",
                    data={
                        CONF_COURIER: self.courier,
                        CONF_COOKIE: cookie,
                        CONF_ALLEGRO_HOST: host,
                        CONF_ALLEGRO_CONTEXT: context,
                    },
                )
            except Exception as e:
                _LOGGER.exception("Allegro validation failed: %s", e)
                errors["base"] = "auth_error"

        return self.async_show_form(
            step_id="allegro_credentials",
            data_schema=vol.Schema({
                vol.Required(CONF_COOKIE): str,
                vol.Required(CONF_ALLEGRO_CONTEXT, default="private"): vol.In(["private", "business"]),
                vol.Optional("name"): str,
            }),
            errors=errors,
        )

    async def async_step_ups_credentials(self, user_input=None):
        errors = {}
        from homeassistant.helpers import selector

        if user_input is not None:
            curl_text = str(user_input.get("curl") or "")
            try:
                from .api_ups import UpsApi, parse_curl
                parsed = parse_curl(curl_text)
                cookies = parsed["cookies"]
                address_token = parsed["address_token"]
                locale = parsed["locale"] or "en_US"
                if not cookies or not address_token:
                    raise ValueError("cookies/addressToken not found in the pasted cURL")

                # Validate on an isolated session (keeps rotated cookies).
                async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as ups_session:
                    api = UpsApi(ups_session, cookies=cookies, address_token=address_token, locale=locale)
                    await api.validate()
                    cookies = api._cookies

                if self.source == config_entries.SOURCE_REAUTH:
                    return self._async_finish_reauth({
                        "cookies": json.dumps(cookies),
                        CONF_ADDRESS_TOKEN: address_token,
                        CONF_UPS_LOCALE: locale,
                    })

                return self.async_create_entry(
                    title=f"UPS ({address_token[:8]}…)",
                    data={
                        CONF_COURIER: self.courier,
                        "cookies": json.dumps(cookies),
                        CONF_ADDRESS_TOKEN: address_token,
                        CONF_UPS_LOCALE: locale,
                    },
                )
            except Exception as e:
                _LOGGER.exception("UPS validation failed: %s", e)
                errors["base"] = "auth_error"

        return self.async_show_form(
            step_id="ups_credentials",
            data_schema=vol.Schema({
                vol.Required("curl"): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                ),
            }),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data):
        """Started by HA when a saved courier session stops working.

        Raised from the coordinator as ConfigEntryAuthFailed. We re-run the
        courier's own sign-in and update the EXISTING entry in place (keeping
        its entry_id, sensors and history) instead of making the user delete
        and re-add it.
        """
        self.courier = entry_data.get(CONF_COURIER)
        self.phone = entry_data.get(CONF_PHONE)
        self.email = entry_data.get(CONF_EMAIL)
        self.device_uid = entry_data.get(CONF_DEVICE_UID) or self.device_uid
        self.allegro_context = entry_data.get(CONF_ALLEGRO_CONTEXT)
        self.allegro_host = entry_data.get(CONF_ALLEGRO_HOST)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        """Confirm, then hand off to the courier's sign-in step.

        InPost has its own confirm screen (browser sign-in). Every other courier
        shows one short "your <COURIER> login expired — reconnect" screen so the
        user knows what is about to happen (an SMS, or a cookie paste) before it
        does.
        """
        if self.courier == "inpost":
            return await self.async_step_inpost_reauth(user_input)

        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                description_placeholders={
                    "courier": (self.courier or "").upper(),
                    "account": self.phone or self.email or "",
                },
            )

        if self.courier in ("dpd", "dhl", "orlen"):
            # Phone is known from the entry: resend the code and ask for it.
            return await self._async_reauth_send_sms()
        if self.courier == "pocztex":
            return await self.async_step_pocztex_credentials()
        if self.courier == "gls":
            return await self.async_step_gls_credentials()
        if self.courier == "allegro":
            return await self.async_step_allegro_credentials()
        if self.courier == "ups":
            return await self.async_step_ups_credentials()
        return self.async_abort(reason="reauth_not_supported")

    async def _async_reauth_send_sms(self):
        """Re-send the SMS code to the entry's known phone, then ask for it."""
        session = async_get_clientsession(self.hass)
        try:
            if self.courier == "dpd":
                from .api_dpd import DpdApi
                self.api_instance = DpdApi(session)
                await self.api_instance.send_sms_code(self.phone)
            elif self.courier == "orlen":
                from .api_orlen import OrlenApi
                self.api_instance = OrlenApi(session)
                await self.api_instance.send_code(self.phone, self.device_uid)
            elif self.courier == "dhl":
                from .api_dhl import DhlApi
                self.api_instance = DhlApi(self._dhl_session())
                await self.api_instance.generate_code(self.phone)
        except Exception as e:
            _LOGGER.exception("Reauth SMS send failed for %s: %s", self.courier, e)
            return self.async_show_form(
                step_id="reauth_confirm",
                errors={"base": "auth_error"},
                description_placeholders={
                    "courier": (self.courier or "").upper(),
                    "account": self.phone or "",
                },
            )
        return await self.async_step_sms()

    def _async_finish_reauth(self, data_updates):
        """Update the existing entry's credentials and reload it."""
        entry = self._get_reauth_entry()
        return self.async_update_reload_and_abort(entry, data_updates=data_updates)

    async def async_step_inpost_reauth(self, user_input=None):
        """Tell the user the InPost session expired, then show the sign-in step."""
        if user_input is not None:
            return await self.async_step_inpost_login()
        return self.async_show_form(
            step_id="inpost_reauth",
            description_placeholders={"phone": self.phone or ""},
        )

    async def async_step_inpost_login(self, user_input=None):
        """Sign in to InPost in the browser and paste the URL it ends on.

        InPost signs in with OAuth2 + PKCE on account.inpost-group.com. The page
        has a captcha and only accepts InPost's own redirect URI, so the user
        signs in in their browser and pastes the callback URL.
        """
        from .api_inpost import InPostApi, InPostAuthError, InPostLogin, token_phone

        errors = {}
        if self.inpost_login is None:
            self.inpost_login = InPostLogin()

        if user_input is not None:
            try:
                code = self.inpost_login.extract_code(user_input[CONF_CALLBACK_URL])
            except ValueError as err:
                errors["base"] = {
                    "sms": "inpost_sms_code",
                    "state": "inpost_wrong_attempt",
                }.get(str(err), "inpost_no_code")
            else:
                api = InPostApi(async_get_clientsession(self.hass), device_uid=self.device_uid)
                try:
                    await api.exchange_code(code, self.inpost_login.verifier)
                except InPostAuthError as err:
                    _LOGGER.warning("InPost rejected the authorization code: %s", err)
                    errors["base"] = "inpost_code_expired"
                except Exception as err:
                    _LOGGER.exception("InPost sign-in failed: %s", err)
                    errors["base"] = "auth_error"
                else:
                    phone = token_phone(api._token)
                    if (
                        self.source == config_entries.SOURCE_REAUTH
                        and phone
                        and self.phone
                        and normalize_phone(self.phone) != phone
                    ):
                        # Same guard as for DHL: never let one account's session
                        # replace another's.
                        errors["base"] = "inpost_wrong_account"
                    else:
                        return self._async_finish_inpost_login(api, phone)
            if errors.get("base") in ("inpost_code_expired", "inpost_wrong_account"):
                # The code was used up with this PKCE secret: start over.
                self.inpost_login = InPostLogin()

        return self.async_show_form(
            step_id="inpost_login",
            data_schema=vol.Schema({vol.Required(CONF_CALLBACK_URL): str}),
            errors=errors,
            description_placeholders={"login_url": self.inpost_login.url},
        )

    def _async_finish_inpost_login(self, api, phone):
        tokens = {
            CONF_TOKEN: api._token,
            CONF_REFRESH_TOKEN: api._refresh_token,
            CONF_TOKEN_EXPIRES_AT: api._expires_at,
            CONF_DEVICE_UID: self.device_uid,
        }
        if self.source == config_entries.SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if phone:
                tokens[CONF_PHONE] = phone
            return self.async_update_reload_and_abort(entry, data_updates=tokens)

        return self.async_create_entry(
            title=f"INPOST ({phone})" if phone else "INPOST",
            data={CONF_COURIER: self.courier, CONF_PHONE: phone, **tokens},
        )

    async def async_step_sms(self, user_input=None):
        errors = {}
        
        if user_input is not None:
            code = user_input["code"]
            session = async_get_clientsession(self.hass)
            
            try:
                tokens = {}
                
                if self.courier == "orlen":
                    from .api_orlen import OrlenApi
                    api = OrlenApi(session)
                    await api.confirm_code(self.phone, self.device_uid, code)
                    tokens = {}

                elif self.courier == "dpd":
                    from .api_dpd import DpdApi
                    api = DpdApi(session)
                    data = await api.register_with_code(self.phone, code)
                    tokens = {
                        CONF_TOKEN: data.get("access_token"),
                        CONF_REFRESH_TOKEN: data.get("refresh_token"),
                        CONF_TOKEN_EXPIRES_AT: api._expires_at,
                    }
                
                elif self.courier == "dhl":
                    # The same DhlApi (and cookieless session) that sent the
                    # code, so the login carries only this account's cookies.
                    api = self.api_instance
                    data = await api.validate_code(self.phone, code, self.device_uid)
                    token = data.get("accessToken") or data.get("data", {}).get("accessToken")
                    
                    # Persist cookies so they survive restarts.
                    cookies_json = json.dumps(api._cookies)
                    tokens = {
                        CONF_TOKEN: token,
                        "cookies": cookies_json
                    }

                if self.source == config_entries.SOURCE_REAUTH:
                    # Same account (phone is the entry's own), just refresh its
                    # credentials in place.
                    return self._async_finish_reauth({
                        CONF_DEVICE_UID: self.device_uid,
                        **tokens,
                    })

                return self.async_create_entry(
                    title=f"{self.courier.upper()} ({self.phone})",
                    data={
                        CONF_COURIER: self.courier,
                        CONF_PHONE: self.phone,
                        CONF_DEVICE_UID: self.device_uid,
                        **tokens
                    }
                )

            except Exception as e:
                _LOGGER.exception("SMS verification failed: %s", e)
                errors["base"] = "invalid_code"

        return self.async_show_form(
            step_id="sms",
            data_schema=vol.Schema({
                vol.Required("code"): str,
            }),
            errors=errors,
            description_placeholders={"phone": self.phone}
        )
