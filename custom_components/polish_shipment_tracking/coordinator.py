from datetime import timedelta
import asyncio
import logging
import json
import time

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DATA_FOLLOWED,
    DATA_IGNORED,
    DOMAIN,
    CONF_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_TOKEN_EXPIRES_AT,
    CONF_REFRESH_EXPIRES_AT,
    CONF_COURIER,
    CONF_DEVICE_UID,
    CONF_PHONE,
    CONF_ID_TOKEN,
    CONF_SESSION_ID,
    CONF_SESSION_REGISTERED,
    CONF_COOKIE,
    CONF_ALLEGRO_HOST,
    CONF_ADDRESS_TOKEN,
    CONF_UPS_LOCALE,
)
from .helpers import get_parcel_detail_id, get_parcel_id
from .helpers import is_archived, is_delivered, reconcile_departed_parcels
from .ignored import normalize_tracking_number
from .api_inpost import InPostAuthError
from .api_helpers import normalize_phone

_LOGGER = logging.getLogger(__name__)


# --- Auth-failure classification -------------------------------------------
# Home Assistant only shows the "Reauthenticate" notification + button when the
# coordinator raises ConfigEntryAuthFailed. Everything else is a quiet
# UpdateFailed. These two helpers decide, from the error raised while fetching,
# whether we are looking at a real auth failure (-> reauth) or something
# transient (-> refresh/retry, then UpdateFailed). Tune the marker lists to make
# reauth more or less eager: too eager nags on blips, too shy fails silently.

# Definitive: the auth server explicitly rejected the saved credentials/token.
# No point retrying — go straight to reauth.
_AUTH_REJECTION_MARKERS = (
    "invalid_grant",
    "invalid_token",
    "unauthorized_client",
    "invalid refresh token",
    "user disabled",
    "account disabled",
)

# Possibly recoverable by a token refresh: try the refresh+retry path first, and
# only escalate to reauth if the refresh itself is rejected or it still fails.
_UNAUTHORIZED_MARKERS = (
    "401",
    "403",
    "unauthorized",
    "forbidden",
)


def _is_auth_rejection(err) -> bool:
    """True when the error means the saved credentials are no longer valid."""
    text = str(err).lower()
    return any(marker in text for marker in _AUTH_REJECTION_MARKERS)


def _looks_unauthorized(err) -> bool:
    """True for a plain 401/403 that a token refresh might still fix."""
    text = str(err).lower()
    return any(marker in text for marker in _UNAUTHORIZED_MARKERS)


class ShipmentCoordinator(DataUpdateCoordinator):
    """Class to manage fetching shipment data."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        """Initialize the coordinator."""
        self.entry = entry
        self.courier = entry.data[CONF_COURIER]
        self.known_parcels = set()
        # Lifecycle events (stirante#13) for the sensor platform to fire, and
        # how many consecutive polls each vanished parcel has been missing.
        self.pending_lifecycle_events: list[tuple[str, dict]] = []
        self._missing_parcel_counts: dict[str, int] = {}
        # Parcel ids this poll's de-duplication hid because another account
        # shows them: they leave without a "removed" event.
        self._suppressed_ids: set[str] = set()
        self.add_entities_callback = None
        # Per-account session owned by this coordinator (DHL only). DHL auth is
        # cookie-based, so accounts must NOT share HA's global cookie jar or one
        # account's access-token cookie bleeds into the other's requests.
        self._owned_session: aiohttp.ClientSession | None = None
        # Allegro only: cache of the pre-dedup packages from the last fetch, so
        # we can re-run the cross-courier dedup reactively (no refetch) when
        # another courier's coordinator updates and now covers a shared parcel.
        self._allegro_raw_packages: list | None = None

        super().__init__(
            hass,
            _LOGGER,
            name=f"Shipment Tracking {self.courier}",
            update_interval=timedelta(minutes=15),
        )

        self.session = async_get_clientsession(hass)
        self.api = self._get_api_instance()

    def _get_api_instance(self):
        """Get API instance based on courier."""
        data = self.entry.data
        token = data.get(CONF_TOKEN)
        refresh_token = data.get(CONF_REFRESH_TOKEN)
        device_uid = data.get(CONF_DEVICE_UID)
        
        if self.courier == "inpost":
            from .api_inpost import InPostApi
            api = InPostApi(self.session, device_uid=device_uid)
            api._token = token
            api._refresh_token = refresh_token
            # Entries from the old SMS login have no expiry: the first request
            # refreshes, InPost rejects the old token and HA asks to sign in again.
            api._expires_at = data.get(CONF_TOKEN_EXPIRES_AT, 0) or 0
            return api
            
        elif self.courier == "dpd":
            from .api_dpd import DpdApi
            api = DpdApi(self.session)
            api._token = token
            api._refresh_token = refresh_token
            api._expires_at = data.get(CONF_TOKEN_EXPIRES_AT, 0) or 0
            return api
            
        elif self.courier == "dhl":
            from .api_dhl import DhlApi
            # Isolated session with a dummy cookie jar so this account's DHL
            # cookies never leak into (or get overwritten by) another account
            # sharing HA's global session. Cookies are carried explicitly by
            # DhlApi via the Cookie header / self._cookies instead.
            self._owned_session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
            api = DhlApi(self._owned_session, device_id=device_uid)
            api._token = token

            cookies_json = data.get("cookies")
            if cookies_json:
                try:
                    api._cookies = json.loads(cookies_json)
                except Exception as e:
                    _LOGGER.warning("Failed to restore DHL cookies: %s", e)
            
            return api

        elif self.courier == "pocztex":
            from .api_pocztex import PocztexApi
            api = PocztexApi(self.session)
            api._token = token
            api._refresh_token = refresh_token
            api._expires_at = data.get(CONF_TOKEN_EXPIRES_AT, 0) or 0
            api._refresh_expires_at = data.get(CONF_REFRESH_EXPIRES_AT, 0) or 0
            return api

        elif self.courier == "gls":
            from .api_gls import GlsApi
            # GLS is cookie-based too (manages self._cookies via the Cookie
            # header, like its DummyCookieJar login). Give each account its own
            # session so cookies don't bleed between GLS accounts on HA's shared
            # jar (same isolation as DHL).
            self._owned_session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
            api = GlsApi(self._owned_session, session_id=data.get(CONF_SESSION_ID))
            api._token = token
            api._refresh_token = refresh_token
            api._id_token = data.get(CONF_ID_TOKEN)
            api._expires_at = data.get(CONF_TOKEN_EXPIRES_AT, 0) or 0
            api._session_registered = data.get(CONF_SESSION_REGISTERED)
            return api

        elif self.courier == "allegro":
            from .api_allegro import AllegroApi
            # Cookie-based (QXLSESSID). Isolate the session so two Allegro
            # accounts (e.g. business + private) never share HA's global cookie
            # jar. Same rationale as DHL/GLS.
            self._owned_session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
            api = AllegroApi(
                self._owned_session,
                cookie=data.get(CONF_COOKIE),
                host=data.get(CONF_ALLEGRO_HOST, "allegro.pl"),
            )
            return api

        elif self.courier == "orlen":
            from .api_orlen import OrlenApi
            return OrlenApi(self.session, phone=data.get(CONF_PHONE), device_id=device_uid)

        elif self.courier == "ups":
            from .api_ups import UpsApi
            # Cookie/session based. Isolated session; cookies carried explicitly
            # via the Cookie header (and rotated CSRF captured from Set-Cookie).
            self._owned_session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
            cookies = {}
            cookies_json = data.get("cookies")
            if cookies_json:
                try:
                    cookies = json.loads(cookies_json)
                except Exception as e:
                    _LOGGER.warning("Failed to restore UPS cookies: %s", e)
            api = UpsApi(
                self._owned_session,
                cookies=cookies,
                address_token=data.get(CONF_ADDRESS_TOKEN),
                locale=data.get(CONF_UPS_LOCALE, "en_US"),
            )
            return api
        return None

    async def _async_update_data(self):
        """Fetch data from API."""
        try:
            self._suppressed_ids = set()
            parcels = await self._fetch_parcels_with_retry()
            self._persist_inpost_auth_if_changed()
            self._reconcile_ignore_list(parcels)
            events, retained, missing_counts = reconcile_departed_parcels(
                self.data, parcels, self.courier,
                self._missing_parcel_counts, self._suppressed_ids,
            )
            self.pending_lifecycle_events = events
            self._missing_parcel_counts = missing_counts
            return self._filter_active_parcels(parcels) + retained
        except ConfigEntryAuthFailed:
            # Already classified as an auth failure (e.g. by the retry helper):
            # let it through so HA opens the reauth flow.
            raise
        except InPostAuthError as err:
            # The refresh token was rejected: HA shows a notification and a
            # re-authentication flow with a new sign-in link.
            raise ConfigEntryAuthFailed("InPost session expired, sign in again") from err
        except Exception as err:
            if _is_auth_rejection(err):
                # Any courier: the saved login was rejected outright (expired or
                # revoked refresh token, disabled account, …). Surface HA's
                # reauth notification + button instead of failing silently.
                _LOGGER.warning(
                    "%s authentication failed, re-authentication required: %s",
                    self.courier, err,
                )
                raise ConfigEntryAuthFailed(
                    f"{self.courier.upper()} login no longer valid, sign in again"
                ) from err
            # Only transient errors reach here (auth rejections were re-raised
            # above). A token the API client rotated in-line just before this
            # failure must still be saved, or the next restart reads the stale
            # token and forces a needless re-authentication.
            self._persist_auth_if_changed()
            _LOGGER.error("Error fetching data for %s: %s", self.courier, err)
            raise UpdateFailed(f"Error communicating with API: {err}")

    async def _fetch_parcels_with_retry(self):
        """Fetch parcels and retry once if unauthorized."""
        try:
            return await self._fetch_parcels()
        except InPostAuthError:
            raise
        except Exception as e:
            if _is_auth_rejection(e):
                raise ConfigEntryAuthFailed(
                    f"{self.courier.upper()} login no longer valid, sign in again"
                ) from e
            if _looks_unauthorized(e):
                _LOGGER.info("%s token expired, refreshing...", self.courier)
                try:
                    await self._refresh_token()
                except Exception as refresh_err:
                    # The refresh was rejected (or impossible for a cookie-only
                    # courier): the saved login is dead -> reauth.
                    raise ConfigEntryAuthFailed(
                        f"{self.courier.upper()} login no longer valid, sign in again"
                    ) from refresh_err
                try:
                    return await self._fetch_parcels()
                except Exception as retry_err:
                    if _looks_unauthorized(retry_err) or _is_auth_rejection(retry_err):
                        raise ConfigEntryAuthFailed(
                            f"{self.courier.upper()} login no longer valid, sign in again"
                        ) from retry_err
                    raise
            raise e

    async def _fetch_single_parcel_with_retry(self, tracking_number: str):
        """Fetch one parcel and retry once if unauthorized."""
        try:
            return await self._fetch_single_parcel(tracking_number)
        except InPostAuthError:
            raise
        except Exception as e:
            if _is_auth_rejection(e):
                raise ConfigEntryAuthFailed(
                    f"{self.courier.upper()} login no longer valid, sign in again"
                ) from e
            if _looks_unauthorized(e):
                _LOGGER.info("%s token expired while fetching single parcel, refreshing...", self.courier)
                try:
                    await self._refresh_token()
                except Exception as refresh_err:
                    raise ConfigEntryAuthFailed(
                        f"{self.courier.upper()} login no longer valid, sign in again"
                    ) from refresh_err
                return await self._fetch_single_parcel(tracking_number)
            raise e

    async def _fetch_parcels(self):
        """Fetch parcels from API without retry logic."""
        if self.courier == "inpost":
            data = await self.api.get_parcels()
            parcels = data if isinstance(data, list) else data.get("parcels", [])
            # De-duplicate parcels shared between your OWN accounts. InPost returns a
            # shared parcel to every linked phone, tagged "OWN" for the owner and
            # "FRIEND" for the recipient. Hide the "FRIEND" copy ONLY when the owner
            # (parcel receiver phone) is another InPost account tracked in this HA,
            # so it shows once, on the owner. Parcels shared by an EXTERNAL person
            # (owner not tracked here) are kept, so you still see those.
            tracked_phones = {
                str(e.data.get("phone"))
                for e in self.hass.config_entries.async_entries(DOMAIN)
                if e.data.get("courier") == "inpost" and e.data.get("phone")
            }

            def _owner_tracked_here(p):
                recv = (p.get("receiver") or {}).get("phoneNumber") or {}
                return str(recv.get("value")) in tracked_phones

            kept = []
            for p in parcels:
                if (
                    isinstance(p, dict)
                    and p.get("ownershipStatus") == "FRIEND"
                    and _owner_tracked_here(p)
                ):
                    self._suppress(p)
                    continue
                kept.append(p)
            listed = {p.get("shipmentNumber") for p in parcels if isinstance(p, dict)}
            return kept + await self._fetch_followed_inpost_parcels(listed)
            
        elif self.courier == "dpd":
            data = await self.api.get_parcels()
            parcels = []
            if isinstance(data, list):
                parcels = data
            elif isinstance(data, dict):
                if "packages" in data:
                    parcels = data["packages"]
                elif "parcelList" in data:
                    parcels = data["parcelList"]
                elif "shipments" in data:
                    parcels = data["shipments"]
            if not parcels:
                return []
            return await self._enrich_dpd_parcels(parcels)
            
        elif self.courier == "dhl":
            data = await self.api.get_parcels()
            parcels = data.get("shipments", [])
            if not parcels:
                return []
            enriched = await self._enrich_dhl_parcels(parcels)
            return self._dedup_dhl_against_accounts(enriched)

        elif self.courier == "pocztex":
            data = await self.api.get_parcels()
            parcels = []
            if isinstance(data, list):
                parcels = data
            elif isinstance(data, dict):
                for key in ("packages", "items", "tracking", "data", "content"):
                    if key in data and isinstance(data[key], list):
                        parcels = data[key]
                        break
            if not parcels:
                return []

            # /tracking also returns parcels the user has already collected and the
            # app has archived. They carry no state/history: keep them in the
            # list (the lifecycle check reports them as archived, and they are
            # filtered out as finished) but spend no detail request on them.

            # Pocztex needs separate calls for details
            detail_tasks = []
            for parcel in parcels:
                detail_id = None
                if isinstance(parcel, dict) and not is_archived(parcel, self.courier):
                    detail_id = get_parcel_detail_id(parcel, self.courier)
                if detail_id is None:
                    detail_tasks.append(asyncio.sleep(0, result=None))
                else:
                    detail_tasks.append(self.api.get_parcel_details(detail_id))

            details_results = await asyncio.gather(*detail_tasks, return_exceptions=True)
            enriched = []
            for parcel, details in zip(parcels, details_results):
                if isinstance(details, Exception) or details is None:
                    enriched.append(parcel)
                    continue

                if isinstance(parcel, dict):
                    merged = dict(parcel)
                    if isinstance(details, dict):
                        merged.update(details)
                    merged["_raw_response"] = details
                    enriched.append(merged)
                else:
                    enriched.append(parcel)
            return enriched

        elif self.courier == "gls":
            data = await self.api.get_parcels()
            self._persist_gls_auth_if_changed()
            parcels = []
            if isinstance(data, list):
                parcels = data
            elif isinstance(data, dict):
                for key in ("items", "shipments", "data", "content", "packages", "parcels"):
                    if isinstance(data.get(key), list):
                        parcels = data[key]
                        break
            if not parcels:
                return []

            detail_tasks = []
            for parcel in parcels:
                tracking_uid = parcel.get("trackingUid") if isinstance(parcel, dict) else None
                if tracking_uid is None:
                    detail_tasks.append(asyncio.sleep(0, result=None))
                else:
                    detail_tasks.append(self.api.get_parcel(tracking_uid))

            details_results = await asyncio.gather(*detail_tasks, return_exceptions=True)
            self._persist_gls_auth_if_changed()
            enriched = []
            for parcel, details in zip(parcels, details_results):
                if isinstance(details, Exception):
                    uid = parcel.get("trackingUid") if isinstance(parcel, dict) else None
                    _LOGGER.debug("GLS detail fetch failed for %s: %s", uid, details)
                    enriched.append(parcel)
                    continue
                if details is None:
                    enriched.append(parcel)
                    continue
                if not isinstance(parcel, dict) or not isinstance(details, dict):
                    enriched.append(parcel)
                    continue
                merged = dict(parcel)
                tracking_shipment = details.get("trackingShipment")
                if isinstance(tracking_shipment, dict):
                    merged.update(tracking_shipment)
                merged.update(details)
                merged["_raw_response"] = details
                enriched.append(merged)
            return enriched

        elif self.courier == "allegro":
            data = await self.api.get_parcels()
            packages = data.get("packages", []) if isinstance(data, dict) else []
            if packages:
                # Attach seller (as sender) + pickup code/QR from the myorders
                # feed; the /packages feed carries neither.
                await self._enrich_allegro_order_meta(packages)
            # Cache pre-dedup packages for reactive re-dedup (see rededup_from_cache).
            self._allegro_raw_packages = list(packages)
            # An Allegro purchase is often shipped by a real carrier (InPost,
            # DHL, ...). If that same parcel is ALSO tracked directly via its
            # courier integration here, it would show twice. Prefer the real
            # courier: drop the Allegro copy whose waybill matches a parcel
            # already tracked by a non-Allegro coordinator in this HA.
            return self._dedup_allegro_against_couriers(packages)

        elif self.courier == "ups":
            data = await self.api.get_parcels()
            # Cookies rotate every call (CSRF) — persist so they survive restart.
            self._persist_ups_cookies_if_changed()
            return data.get("shipments", []) if isinstance(data, dict) else []

        elif self.courier == "orlen":
            # History costs one request per parcel: only for parcels shown.
            return await self.api.get_parcels(
                with_history=lambda parcel: not is_delivered(parcel, "orlen")
            )

        return []

    def _persist_ups_cookies_if_changed(self):
        """Persist UPS cookies (rotated CSRF etc.) back to the config entry."""
        if self.courier != "ups":
            return
        new_cookies = json.dumps(self.api._cookies)
        if new_cookies != self.entry.data.get("cookies"):
            new_data = {**self.entry.data, "cookies": new_cookies}
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)

    @callback
    def rededup_from_cache(self) -> None:
        """Re-run the Allegro cross-courier dedup on cached packages.

        Called when another courier's coordinator updates: a parcel Allegro is
        showing may now be covered by its real courier (which loaded/refreshed
        after Allegro's last fetch). Re-filters the cached pre-dedup packages
        against the other couriers' current data and pushes the result if it
        changed — no Allegro API refetch. Cheap and race-proof.
        """
        if self.courier != "allegro" or self._allegro_raw_packages is None:
            return
        filtered = self._filter_active_parcels(
            self._dedup_allegro_against_couriers(list(self._allegro_raw_packages))
        )
        # Keep parcels in their one-poll grace period (missing from the last
        # Allegro fetch): only the next Allegro poll may decide they are gone.
        shown = {str(get_parcel_id(p, self.courier)) for p in filtered if isinstance(p, dict)}
        for parcel in self.data or []:
            parcel_id = str(get_parcel_id(parcel, self.courier)) if isinstance(parcel, dict) else None
            if parcel_id in self._missing_parcel_counts and parcel_id not in shown:
                filtered.append(parcel)
        if filtered != (self.data or []):
            self.async_set_updated_data(filtered)

    async def _fetch_followed_inpost_parcels(self, listed: set) -> list:
        """Fetch InPost parcels that dropped out of the list before delivery.

        InPost removes a courier parcel from the tracked list once it is
        redirected to another address, yet it stays fetchable by number. Any
        active parcel that vanishes from the list is followed individually
        until it is delivered, shows up in the list again, or no longer exists.
        """
        followed = self.hass.data.get(DOMAIN, {}).get(DATA_FOLLOWED)
        if followed is None:
            return []
        entry_id = self.entry.entry_id
        previous = {
            get_parcel_id(parcel, self.courier): parcel
            for parcel in (self.data or [])
            if isinstance(parcel, dict)
        }
        for number in previous:
            if number and number not in listed and followed.follow(entry_id, number):
                _LOGGER.info("InPost: %s left the parcel list, following it by number", number)

        extra = []
        for number in followed.numbers(entry_id):
            if number in listed:
                followed.unfollow(entry_id, number)
                continue
            try:
                parcel = await self.api.get_parcel(number)
            except InPostAuthError:
                raise
            except Exception as err:
                if "401" in str(err) or "unauthorized" in str(err).lower():
                    raise  # let the caller refresh the token and retry
                if "404" in str(err):
                    followed.unfollow(entry_id, number)
                elif number in previous:
                    # Temporary failure: keep the last known state instead of
                    # dropping and re-creating the sensor.
                    extra.append(previous[number])
                continue
            if not isinstance(parcel, dict) or not parcel.get("shipmentNumber"):
                continue
            if is_delivered(parcel, self.courier):
                followed.unfollow(entry_id, number)
                # Still return it: the lifecycle check needs the final status
                # to report the delivery (it is filtered out of the sensors).
            extra.append(parcel)
        return extra

    async def async_track_shipment(self, tracking_number: str) -> bool:
        """Follow a shipment by number if this account can fetch it (InPost)."""
        if self.courier != "inpost":
            return False
        followed = self.hass.data.get(DOMAIN, {}).get(DATA_FOLLOWED)
        if followed is None:
            return False
        try:
            parcel = await self._fetch_single_parcel_with_retry(tracking_number)
        except Exception as err:
            _LOGGER.debug("InPost: cannot fetch %s on %s: %s", tracking_number, self.entry.title, err)
            return False
        if not isinstance(parcel, dict) or not parcel.get("shipmentNumber"):
            return False
        followed.follow(self.entry.entry_id, str(parcel["shipmentNumber"]))
        await self.async_request_refresh()
        return True

    async def _enrich_allegro_order_meta(self, packages):
        """Attach seller (as sender) + pickup code/phone/QR to Allegro packages."""
        try:
            meta = await self.api.get_order_meta()
        except Exception as err:
            _LOGGER.debug("Allegro order-meta enrichment failed: %s", err)
            meta = {}
        # The v2 packages feed has the pickup code for every account context;
        # myorders only covers private orders. Values from myorders win.
        try:
            pickup = await self.api.get_pickup_details()
        except Exception as err:
            _LOGGER.debug("Allegro pickup-details enrichment failed: %s", err)
            pickup = {}
        for package in packages:
            if not isinstance(package, dict):
                continue
            info = {
                **{k: v for k, v in (pickup.get(package.get("waybill")) or {}).items() if v},
                **{k: v for k, v in (meta.get(package.get("waybill")) or {}).items() if v},
            }
            if not info:
                continue
            # Seller is the "sender" of an Allegro purchase.
            if info.get("seller"):
                package["sender"] = info["seller"]
            # Delivery method ("Allegro Automat ORLEN Paczka") and pickup point
            # name: the only place Allegro says where the package is going.
            if info.get("delivery_name"):
                package["delivery_name"] = info["delivery_name"]
            if info.get("point_name"):
                package["pickup_point_name"] = info["point_name"]
            if info.get("code"):
                package["pickup_code"] = info["code"]
            if info.get("phone"):
                package["pickup_phone"] = info["phone"]
            if info.get("qr"):
                package["pickup_qr"] = info["qr"]

    def _dedup_dhl_against_accounts(self, parcels):
        """Drop a DHL parcel shown to more than one household DHL account.

        DHL surfaces the same shipment in several accounts' incoming lists (the
        list payload has no owner flag and receiver=None). The per-shipment
        detail carries ``relatedPhoneNumber`` = the true recipient. If that
        recipient is a DIFFERENT DHL account tracked in this HA AND that owner's
        coordinator currently lists the parcel too, hide it here so it shows once
        (on the owner). The "owner currently lists it" guard is essential: DHL's
        list is eventually-consistent, so dropping purely on relatedPhoneNumber
        would make the parcel vanish on any poll where the owner's list hasn't
        caught up. Parcels we own, or whose recipient isn't tracked here / is
        unknown, are always kept.
        """
        my_phone = normalize_phone(self.entry.data.get("phone") or "")

        # Map each tracked DHL account's phone -> its coordinator.
        dhl_coords = {}
        for coord in self.hass.data.get(DOMAIN, {}).values():
            if not isinstance(coord, ShipmentCoordinator) or coord.courier != "dhl":
                continue
            phone = normalize_phone(coord.entry.data.get("phone") or "")
            if phone:
                dhl_coords[phone] = coord

        def _owner_shows_it(parcel):
            if not isinstance(parcel, dict):
                return False
            owner = normalize_phone(parcel.get("relatedPhoneNumber") or "")
            if not owner or owner == my_phone or owner not in dhl_coords:
                return False
            number = str(get_parcel_id(parcel, "dhl") or "")
            if not number:
                return False
            for other in (dhl_coords[owner].data or []):
                if isinstance(other, dict) and str(get_parcel_id(other, "dhl") or "") == number:
                    return True
            return False

        kept = []
        for parcel in parcels:
            if _owner_shows_it(parcel):
                self._suppress(parcel)
                continue
            kept.append(parcel)
        return kept

    def _dedup_allegro_against_couriers(self, packages):
        """Hide Allegro packages already tracked under their real courier."""

        def _norm(value):
            return "".join(ch for ch in str(value or "") if ch.isalnum()).upper()

        # Remembered for the whole session, also after the carrier drops a
        # parcel: carriers report the pickup before Allegro does, and Allegro's
        # stale copy must not pop back up as a new shipment in between
        # (stirante 944bdc1 / #27).
        tracked_elsewhere = self.hass.data.setdefault(DOMAIN, {}).setdefault(
            "_carrier_tracking_numbers", set()
        )
        for coordinator in self.hass.data.get(DOMAIN, {}).values():
            if not isinstance(coordinator, ShipmentCoordinator):
                continue
            if coordinator is self or coordinator.courier == "allegro":
                continue
            for parcel in (coordinator.data or []):
                if not isinstance(parcel, dict):
                    continue
                normalized = _norm(get_parcel_id(parcel, coordinator.courier))
                if normalized:
                    tracked_elsewhere.add(normalized)

        if not tracked_elsewhere:
            return packages

        kept = []
        for package in packages:
            waybill = _norm(package.get("waybill"))
            if waybill and waybill in tracked_elsewhere:
                _LOGGER.debug(
                    "Allegro: hiding package %s, already tracked by its real courier",
                    package.get("waybill"),
                )
                self._suppress(package)
                continue
            kept.append(package)
        return kept

    async def _enrich_dpd_parcels(self, parcels):
        """Fetch DPD parcel details to expose fields missing from the list endpoint."""
        semaphore = asyncio.Semaphore(5)

        async def _fetch_details(parcel):
            if not isinstance(parcel, dict):
                return parcel

            tracking_number = get_parcel_id(parcel, self.courier)
            if not tracking_number:
                return parcel

            try:
                async with semaphore:
                    details = await self.api.get_parcel(tracking_number)
            except Exception as err:
                _LOGGER.debug(
                    "Failed to fetch DPD parcel details for %s, keeping list payload: %s",
                    tracking_number,
                    err,
                )
                return parcel

            detail_parcel = self._extract_single_parcel(details, tracking_number)
            if not isinstance(detail_parcel, dict):
                return parcel

            merged = dict(parcel)
            merged.update(detail_parcel)
            merged["_raw_response"] = detail_parcel
            return merged

        details_results = await asyncio.gather(
            *(_fetch_details(parcel) for parcel in parcels),
            return_exceptions=True,
        )

        enriched = []
        for parcel, result in zip(parcels, details_results):
            if isinstance(result, Exception):
                enriched.append(parcel)
            else:
                enriched.append(result)
        return enriched

    async def _enrich_dhl_parcels(self, parcels):
        """Fetch DHL parcel details to expose step/timeline/date fields.

        The list endpoint only returns a status summary; the per-shipment
        detail endpoint carries the step text, milestone labels and dates the
        card needs to render a timeline.
        """
        semaphore = asyncio.Semaphore(5)

        async def _fetch_details(parcel):
            if not isinstance(parcel, dict):
                return parcel

            tracking_number = get_parcel_id(parcel, self.courier)
            if not tracking_number:
                return parcel

            try:
                async with semaphore:
                    details = await self.api.get_parcel(tracking_number)
            except Exception as err:
                _LOGGER.debug(
                    "Failed to fetch DHL parcel details for %s, keeping list payload: %s",
                    tracking_number,
                    err,
                )
                return parcel

            detail_parcel = self._extract_single_parcel(details, tracking_number)
            if not isinstance(detail_parcel, dict):
                return parcel

            merged = dict(parcel)
            merged.update(detail_parcel)
            merged["_raw_response"] = detail_parcel
            return merged

        details_results = await asyncio.gather(
            *(_fetch_details(parcel) for parcel in parcels),
            return_exceptions=True,
        )

        enriched = []
        for parcel, result in zip(parcels, details_results):
            if isinstance(result, Exception):
                enriched.append(parcel)
            else:
                enriched.append(result)
        return enriched

    async def async_close(self) -> None:
        """Close any session owned by this coordinator (DHL isolated session)."""
        if self._owned_session is not None:
            await self._owned_session.close()
            self._owned_session = None

    def _get_gls_tracking_uid(self, shipment_no: str) -> str | None:
        """Return the trackingUid for a GLS shipment identified by shipmentNo."""
        for parcel in (self.data or []):
            if not isinstance(parcel, dict):
                continue
            ts = parcel.get("trackingShipment")
            candidates = [parcel, ts] if isinstance(ts, dict) else [parcel]
            for candidate in candidates:
                if str(candidate.get("shipmentNo") or "") == str(shipment_no):
                    uid = candidate.get("trackingUid")
                    if uid:
                        return str(uid)
        return None

    async def _fetch_single_parcel(self, tracking_number: str):
        """Fetch a single parcel details for couriers that support it."""
        if self.courier == "orlen":
            return await self.api.get_parcel(tracking_number)

        if self.courier in {"inpost", "dpd", "dhl", "gls"}:
            if not hasattr(self.api, "get_parcel"):
                return None
            if self.courier == "gls":
                uid = self._get_gls_tracking_uid(tracking_number)
                if not uid:
                    _LOGGER.debug("GLS: cannot find trackingUid for shipmentNo=%s", tracking_number)
                    return None
                data = await self.api.get_parcel(uid)
                self._persist_gls_auth_if_changed()
            else:
                data = await self.api.get_parcel(tracking_number)
            return self._extract_single_parcel(data, tracking_number)

        if self.courier == "pocztex":
            if not hasattr(self.api, "get_parcel_details"):
                return None
            detail_id = tracking_number
            current_data = self.data or []
            existing_parcel = next(
                (
                    item
                    for item in current_data
                    if str(get_parcel_id(item, self.courier) or "") == str(tracking_number)
                ),
                None,
            )
            if isinstance(existing_parcel, dict):
                detail_id = get_parcel_detail_id(existing_parcel, self.courier) or tracking_number

            data = await self.api.get_parcel_details(detail_id)
            if not isinstance(data, dict):
                return None
            merged = dict(existing_parcel) if isinstance(existing_parcel, dict) else {}
            merged.update(data)
            merged["_raw_response"] = data
            return merged

        return None

    def _extract_single_parcel(self, data, tracking_number: str):
        """Extract a single parcel dict from varied courier response formats."""
        if isinstance(data, dict):
            candidate_dicts = [data]
            for key in ("parcel", "shipment", "package", "data", "item"):
                nested = data.get(key)
                if isinstance(nested, dict):
                    candidate_dicts.append(nested)
                elif isinstance(nested, list):
                    candidate_dicts.extend([x for x in nested if isinstance(x, dict)])
            for candidate in candidate_dicts:
                if str(get_parcel_id(candidate, self.courier) or "") == str(tracking_number):
                    return candidate
            return data

        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and str(get_parcel_id(item, self.courier) or "") == str(tracking_number):
                    return item
            return None

        return None

    def _suppress(self, parcel) -> None:
        """Remember a parcel hidden because another account shows it."""
        parcel_id = get_parcel_id(parcel, self.courier) if isinstance(parcel, dict) else None
        if parcel_id is not None:
            self._suppressed_ids.add(str(parcel_id))

    def _filter_active_parcels(self, parcels):
        """Keep only active parcels the user has not ignored."""
        if not isinstance(parcels, list):
            return []
        ignored = self.hass.data.get(DOMAIN, {}).get(DATA_IGNORED)
        kept = []
        for parcel in parcels:
            if not isinstance(parcel, dict) or is_delivered(parcel, self.courier):
                continue
            if ignored is not None and ignored.is_ignored(get_parcel_id(parcel, self.courier)):
                continue
            kept.append(parcel)
        return kept

    def _reconcile_ignore_list(self, parcels) -> None:
        """Tell the ignore list which active shipments this account returned."""
        ignored = self.hass.data.get(DOMAIN, {}).get(DATA_IGNORED)
        if ignored is None or not isinstance(parcels, list):
            return
        ignored.async_reconcile(
            self.entry.entry_id,
            {
                normalize_tracking_number(get_parcel_id(parcel, self.courier))
                for parcel in parcels
                if isinstance(parcel, dict) and not is_delivered(parcel, self.courier)
            },
        )

    @callback
    def async_apply_ignore_list(self) -> None:
        """Drop newly ignored parcels from the current data (no refetch)."""
        current = self.data or []
        filtered = self._filter_active_parcels(current)
        if len(filtered) != len(current):
            self.async_set_updated_data(filtered)

    async def async_refresh_parcel(self, tracking_number: str) -> None:
        """Refresh a single parcel when courier API supports it.

        Falls back to full coordinator refresh if single fetch fails or returns unknown shape.
        """
        try:
            parcel = await self._fetch_single_parcel_with_retry(tracking_number)
            self._persist_inpost_auth_if_changed()
        except Exception as err:
            _LOGGER.debug(
                "Single parcel refresh failed for %s %s, falling back to full refresh: %s",
                self.courier,
                tracking_number,
                err,
            )
            await self.async_request_refresh()
            return

        if not isinstance(parcel, dict):
            await self.async_request_refresh()
            return

        current_data = list(self.data or [])
        replaced = False
        for idx, item in enumerate(current_data):
            if str(get_parcel_id(item, self.courier) or "") == str(tracking_number):
                current_data[idx] = parcel
                replaced = True
                break

        if not replaced:
            current_data.append(parcel)

        # A single-parcel refresh can reveal a terminal status too.
        events, _, _ = reconcile_departed_parcels(
            self.data, current_data, self.courier, self._missing_parcel_counts
        )
        self.pending_lifecycle_events = events
        self._missing_parcel_counts.pop(str(tracking_number), None)
        self.async_set_updated_data(self._filter_active_parcels(current_data))

    async def _refresh_token(self):
        """Refresh API token and update config entry."""
        if self.courier == "inpost":
            await self.api.refresh_token()
            new_data = {
                **self.entry.data,
                CONF_TOKEN: self.api._token,
                CONF_REFRESH_TOKEN: self.api._refresh_token,
                CONF_TOKEN_EXPIRES_AT: self.api._expires_at,
            }
        elif self.courier == "dpd":
            await self.api.refresh_access_token()
            new_data = {
                **self.entry.data,
                CONF_TOKEN: self.api._token,
                CONF_REFRESH_TOKEN: self.api._refresh_token,
                CONF_TOKEN_EXPIRES_AT: self.api._expires_at,
            }
        elif self.courier == "dhl":
            await self.api.refresh_token()
            new_data = {
                **self.entry.data,
                CONF_TOKEN: self.api._token,
                "cookies": json.dumps(self.api._cookies),
            }
        elif self.courier == "pocztex":
            await self.api.refresh_token()
            new_data = {
                **self.entry.data,
                CONF_TOKEN: self.api._token,
                CONF_REFRESH_TOKEN: self.api._refresh_token,
                CONF_TOKEN_EXPIRES_AT: self.api._expires_at,
                CONF_REFRESH_EXPIRES_AT: self.api._refresh_expires_at,
            }
        elif self.courier == "gls":
            await self.api.refresh_token()
            await self.api.ensure_session()
            new_data = {
                **self.entry.data,
                CONF_TOKEN: self.api._token,
                CONF_REFRESH_TOKEN: self.api._refresh_token,
                CONF_ID_TOKEN: self.api._id_token,
                CONF_TOKEN_EXPIRES_AT: self.api._expires_at,
                CONF_SESSION_ID: self.api._session_id,
                CONF_SESSION_REGISTERED: self.api._session_registered,
            }
        else:
            return

        self.hass.config_entries.async_update_entry(self.entry, data=new_data)

    def _persist_auth_if_changed(self):
        """Persist auth/session refreshed in-line, whatever the courier.

        Dispatches to the per-courier persister. Called on the normal path and
        again after a transient fetch failure, so a token the API client rotated
        in-line (InPost and GLS refresh tokens rotate on every use) is saved even
        when the fetch that followed it failed for an unrelated reason. Never
        called on an auth rejection — that token is already dead.
        """
        if self.courier == "inpost":
            self._persist_inpost_auth_if_changed()
        elif self.courier == "gls":
            self._persist_gls_auth_if_changed()
        elif self.courier == "ups":
            self._persist_ups_cookies_if_changed()

    def _persist_inpost_auth_if_changed(self):
        """Save InPost tokens renewed in-line by the API client.

        The OAuth refresh token is replaced on every refresh, so a renewed
        token that is not saved would force a new sign-in after a restart.
        """
        if self.courier != "inpost":
            return
        new_data = {
            **self.entry.data,
            CONF_TOKEN: self.api._token,
            CONF_REFRESH_TOKEN: self.api._refresh_token,
            CONF_TOKEN_EXPIRES_AT: self.api._expires_at,
        }
        if new_data != self.entry.data:
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)

    def _persist_gls_auth_if_changed(self):
        """Persist GLS auth/session changes made during automatic refresh."""
        if self.courier != "gls":
            return

        new_data = {
            **self.entry.data,
            CONF_TOKEN: self.api._token,
            CONF_REFRESH_TOKEN: self.api._refresh_token,
            CONF_ID_TOKEN: self.api._id_token,
            CONF_TOKEN_EXPIRES_AT: self.api._expires_at,
            CONF_SESSION_ID: self.api._session_id,
            CONF_SESSION_REGISTERED: self.api._session_registered,
        }
        if new_data != self.entry.data:
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)
