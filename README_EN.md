# Polish Shipment Tracking

Polska wersja: [README.md](README.md)

![Shipment Tracking card](images/screenshot.png)


[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

Home Assistant integration for tracking shipments from popular carriers in Poland. It creates sensor entities for active shipments and includes a Lovelace card with a list of shipments.

## Features

- Multiple carriers supported in a single integration (Config Flow)
- Sensor entities for active shipments
- Status normalization into a common set of states
- Automatic discovery of new shipments and cleanup of old entities
- Built-in Lovelace card:
  - served by the integration
  - automatic resource registration for storage dashboards

> [!TIP]
> You can add multiple entries for the same carrier (e.g., your number and your spouse's account) – this works for every carrier, see [Multiple accounts per carrier](#multiple-accounts-per-carrier).

## Supported carriers

| Carrier | Login | Multiple accounts | Account identified by |
|---|---|:---:|---|
| InPost | sign-in on the InPost website in your browser (you paste the address the sign-in ends on) | ✅ | phone number |
| DPD | phone number + SMS code | ✅ | phone number |
| DHL | phone number + SMS code | ✅ | phone number |
| Pocztex (Poczta Polska) | e-mail + password | ✅ | e-mail address |
| GLS | phone number + myGLS account password | ✅ | phone number |
| Allegro | `QXLSESSID` session cookie + account context (private / business) | ✅ | cookie and context (optional custom label) |
| UPS | pasted "Copy as cURL" of the `GetIncomingShipments` request from the ups.com dashboard | ✅ | pasted session |
| ORLEN Paczka | phone number + SMS code | ✅ | phone number |

### Multiple accounts per carrier

Every carrier supports multiple accounts – add the integration again and pick the same carrier with different credentials (e.g. two people's phone numbers). Each account is a separate entry with its own entities; the sensor's `account_contact` attribute tells you which account a shipment belongs to.

| Carrier | How multiple accounts behave |
|---|---|
| InPost | A parcel shared between your own accounts shows up only once (under the owner). Parcels shared by people outside the integration are still shown. |
| DPD, Pocztex | Accounts are independent – each has its own token. |
| DHL, GLS | Each account gets its own isolated session, so the accounts' cookies never mix. |
| Allegro | One entry per cookie and context. The same login can be added twice: as a private account and as Allegro Business. |
| UPS | One entry per pasted browser session. |

Notes:

- **Allegro** returns active packages only. A package already tracked through the real carrier's account (e.g. InPost or DHL) is not duplicated. When the cookie expires, the entry has to be added again.
- **UPS** has no login inside the integration – the session is taken over from the browser and kept alive by periodic polling.

> [!WARNING]
> The integration relies on unofficial APIs used by carrier apps/services. These APIs may change without notice.

> [!CAUTION]
> I am not responsible if a carrier blocks or limits a user account in any way.


## Requirements

- Home Assistant 2024.6 or newer
- (Optional) HACS 1.30 or newer

## Installation

### HACS (recommended)

1. Open HACS -> Integrations.
2. Add this repository as a Custom repository:
   - Repository: https://github.com/radzio/polish_shipment_tracking
   - Category: Integration
3. Install the integration.
4. Restart Home Assistant.

### Manual install

1. Copy `custom_components/polish_shipment_tracking` into:
   `<config>/custom_components/polish_shipment_tracking`
2. Restart Home Assistant.

## Configuration

1. Settings -> Devices and Services -> Add Integration
2. Search for "Polish Shipment Tracking"
3. Pick a carrier and provide the required credentials
4. Save

Sensor entities should appear after the first refresh.

## Entities

The integration creates one `sensor` per active (not delivered) shipment.

- `delivery_type` attribute: where the shipment is going – `home`, `parcel_locker`, `pickup_point` or `unknown`; the same values for every carrier
- unique_id: `<courier>_<shipment_id>`
- sensor state: normalized status (for example: in_transport)
- attributes: carrier-specific, commonly:
  - shipment number
  - raw status
  - event history
  - event timestamps
  - pickup point details

The integration also exposes a ready-for-pickup count on each courier account
device and one overall count across all configured accounts and couriers
(`sensor.polish_shipment_tracking_ready_for_pickup_shipments`, next to
`sensor.polish_shipment_tracking_active_shipments`). These counts use the
normalized `waiting_for_pickup` status and decrease when a parcel leaves the
active list. The overall count includes every configured account; use the
account device sensors when accounts should stay separate.

## ORLEN Paczka

Signs in like the ORLEN Paczka app: enter your phone number, get an SMS code and type it in (the same as InPost/DPD). The phone number is the account id.

Only **incoming** (received) parcels are shown, not ones you send. Each parcel has its status, history, pickup point (locker/point) and sender. The collection code (PIN) appears only once the parcel is in the locker or point; ORLEN sends it earlier, but it does not open anything before then.

Adding an account registers Home Assistant as another device – the phone app keeps working (ORLEN allows several devices).

## InPost: signing in

InPost turned off the SMS-code login (October 2026). An InPost account now signs in on the InPost website: the integration shows a link, you sign in in your browser and paste the whole address of the page the sign-in ends on (`account.inpost-group.com/callback?code=…`). Do it on a computer and paste the address right away, because the code expires quickly.

Accounts added earlier with the SMS code have to sign in again once: Home Assistant shows a re-authentication notification. With several InPost accounts, open the link in a private window for each one, because the InPost page remembers the signed-in account.

## InPost: redirected parcels

InPost removes a courier parcel from the account's list once it is redirected to another address, although the parcel is still on its way. The integration then keeps tracking such a parcel by its number until delivery, so it does not disappear from Home Assistant.

If the parcel was not in Home Assistant before, add it with the `polish_shipment_tracking.track_shipment` action and its `tracking_number`. The number must belong to one of the configured InPost accounts.

## Ignoring shipments

A shipment that will never arrive (e.g. the sender generated a new label and the old one is still in the carrier's system) can be hidden. This works for every carrier.

- **From the card:** open the shipment details and click the crossed-out eye icon in the header, then click it again to confirm.
- **With an action:** `polish_shipment_tracking.ignore_shipment` with the `tracking_number` field.

An ignored shipment disappears from every account (including its Allegro copy) and stays hidden across restarts. The list of ignored shipments is in the `ignored_shipments` attribute of the "Active shipments" sensor.

To bring a shipment back, call `polish_shipment_tracking.unignore_shipment` with the same `tracking_number`. An entry leaves the list on its own: once the account that used to return the shipment stops returning it, the entry is removed after 24 hours (the delay guards against a carrier briefly answering with an empty list).

## Events (custom)

The integration fires events on the `hass.bus`:

- `polish_shipment_tracking_new_shipment` - new shipment detected
- `polish_shipment_tracking_shipment_status_changed` - shipment status changed
- `polish_shipment_tracking_shipment_removed` - a tracked shipment disappeared
  from the carrier feed or was archived without a known terminal status

Terminal status changes (`delivered`, `returned`, `cancelled`) are emitted before
the shipment sensor is removed. When the carrier omits the shipment entirely,
the integration waits for two consecutive successful polls before emitting
`polish_shipment_tracking_shipment_removed`, rather than guessing a final
status from one incomplete response. The parcel sensor remains available
during the first miss. The event includes the old status and a `reason` of
`missing_from_feed` or `archived` (for an explicit Pocztex/ORLEN archive marker).
A parcel hidden because another of your accounts shows it (shared InPost
parcels, DHL parcels visible in two accounts, Allegro orders tracked by their
carrier) leaves without an event.

Example payload:

```json
{
  "courier": "inpost",
  "shipment_id": "1234567890",
  "entity_id": "sensor.inpost_paczka_1234567890",
  "status_raw": "in_transit",
  "status_key": "in_transport"
}
```

For `polish_shipment_tracking_shipment_status_changed`, additional fields are present:

- `old_status_raw`
- `old_status_key`
- `new_status_raw`
- `new_status_key`

## Status normalization

Carrier-specific status names are mapped to a common set, for example:
- created
- in_transport
- waiting_for_pickup
- delivered
- exception
- cancelled
- returned
- unknown

> [!NOTE]
> Status mapping is not complete yet; PRs with new mappings are welcome.

See the implementation in the integration code (sensor.py).

## Lovelace card


The integration bundles a Lovelace card (JavaScript module) and will automatically add it to Lovelace Resources.

The Filters section of the card editor narrows a card down, for example to have
one card per household member:

- Show only these accounts: selected accounts (integration entries),
- Show only parcels for phone numbers / e-mails: a parcel matches when the
  number or e-mail belongs to the account or to the parcel recipient. The
  number format does not matter.

Both filters apply together. Not every carrier reports recipient data (DPD does
not, for example), so such parcels match on the account data only.

```yaml
type: custom:shipment-tracking-card
contacts:
  - "+48 600 100 200"
  - jan@example.com
```

## Debugging

Enable debug logs:

```yaml
logger:
  default: info
  logs:
    custom_components.polish_shipment_tracking: debug
```

## Known issues

* Carrier API/auth changes can break login or tracking.

## Issues and support

* Issues: [https://github.com/radzio/polish_shipment_tracking/issues](https://github.com/radzio/polish_shipment_tracking/issues)
* Pull requests are welcome.

When reporting a bug, include:

* Home Assistant version
* logs (with debug enabled)
* selected carrier
* reproduction steps

## License

GNU General Public License v3.0. See LICENSE.
