"""Helper functions for Polish Shipment Tracking."""
from .const import DOMAIN

def get_parcel_id(data: dict, courier: str) -> str | None:
    """Extract parcel ID from data based on courier."""
    if courier == "inpost":
        return data.get("shipmentNumber")
    if courier == "dpd":
        return data.get("waybill")
    if courier == "dhl":
        return data.get("shipmentNumber")
    if courier == "pocztex":
        return _pick_pocztex_id(data)
    if courier == "gls":
        return _pick_gls_id(data)
    if courier == "allegro":
        # Prefer the carrier waybill; fall back to the order id for packages that
        # have not been handed to a carrier yet (no waybill assigned).
        return data.get("waybill") or data.get("order_id")
    if courier == "ups":
        return data.get("trackingNumber")
    if courier == "orlen":
        return data.get("barcode")
    return None

def get_parcel_detail_id(data: dict, courier: str) -> str | None:
    """Extract parcel detail endpoint ID from data based on courier."""
    if courier == "pocztex":
        return _pick_pocztex_detail_id(data)
    return get_parcel_id(data, courier)

def _pick_pocztex_id(parcel_data):
    if not parcel_data or not isinstance(parcel_data, dict):
        return None
    keys = [
        "trackingId",
        "trackingNumber",
        "trackingNo",
        "parcelNumber",
        "consignmentNumber",
        "shipmentNumber",
        "number",
        "id",
    ]
    for key in keys:
        if key in parcel_data and parcel_data[key] is not None:
            return str(parcel_data[key])
    return None

def _pick_pocztex_detail_id(parcel_data):
    if not parcel_data or not isinstance(parcel_data, dict):
        return None
    for key in ("id", "trackingId", "trackingID"):
        if key in parcel_data and parcel_data[key] is not None:
            return str(parcel_data[key])
    return None

def get_raw_status(parcel_data: dict, courier: str) -> str | None:
    """Extract raw status from data based on courier."""
    if not parcel_data:
        return None
    if courier == "inpost":
        return parcel_data.get("status")
    if courier == "dpd":
        return (parcel_data.get("main_status") or {}).get("status")
    if courier == "dhl":
        # DHL exposes two status signals: the coarse TT_* code (`status`) and the
        # fine-grained timeline label (`menuTimelineLabel.status`). The TT_* code is
        # ambiguous around the delivery phase — e.g. TT_LK covers both "courier out
        # for delivery" and "on the way to / ready at a POP/BOX point" — while the
        # timeline label distinguishes Delivery / DeliveryToPoint / DeliveredToPoint
        # / RetrievedFromPoint. Prefer the timeline label so the status tracks the
        # DHL app, but let the TT_* code win for problem states (exception /
        # returned / cancelled), which the timeline label does not surface.
        tt = str(parcel_data.get("status") or "").strip()
        timeline = parcel_data.get("menuTimelineLabel")
        menu_status = ""
        if isinstance(timeline, dict):
            menu_status = str(timeline.get("status") or "").strip()

        if tt and normalize_status(tt, "dhl") in ("exception", "returned", "cancelled"):
            return tt
        if menu_status and normalize_status(menu_status, "dhl") != "unknown":
            return menu_status
        return tt or menu_status or None
    if courier == "pocztex":
        return _pick_pocztex_status(parcel_data)
    if courier == "gls":
        return _pick_gls_status(parcel_data)
    if courier == "allegro":
        return parcel_data.get("status")
    if courier == "ups":
        return parcel_data.get("status")
    if courier == "orlen":
        # Primary signal is the machine status id. ORLEN keeps adding point /
        # *_pudo variants that are not in the table, so when the id is unknown
        # fall back to the human Polish ``statusname`` (always present), which
        # normalize_status() classifies for ORLEN below.
        sid = parcel_data.get("statusid")
        if sid and str(sid).strip().upper() in _STATUS_MAP["orlen"]:
            return sid
        return parcel_data.get("statusname") or sid
    return None

def _pick_pocztex_status(parcel_data):
    if not parcel_data or not isinstance(parcel_data, dict):
        return None
    status = parcel_data.get("status")
    if isinstance(status, str):
        return status
    state = parcel_data.get("state")
    if isinstance(state, str):
        return state
    state_code = parcel_data.get("stateCode")
    if state_code is not None:
        return str(state_code)
    if isinstance(status, dict):
        for key in ("name", "label", "description", "code"):
            if status.get(key) is not None:
                return str(status.get(key))
    for key in (
        "statusName",
        "statusText",
        "statusLabel",
        "statusDescription",
        "statusCode",
        "state",
        "stateCode",
    ):
        if parcel_data.get(key) is not None:
            return str(parcel_data.get(key))
    return None

def _pick_gls_id(parcel_data):
    if not parcel_data or not isinstance(parcel_data, dict):
        return None
    tracking_shipment = parcel_data.get("trackingShipment")
    if isinstance(tracking_shipment, dict):
        parcel_data = tracking_shipment
    for key in ("shipmentNo", "trackingId", "trackingUid", "packageNo", "packageUid"):
        if parcel_data.get(key) is not None:
            return str(parcel_data.get(key))
    return None

def _pick_gls_status(parcel_data):
    if not parcel_data or not isinstance(parcel_data, dict):
        return None
    tracking_shipment = parcel_data.get("trackingShipment")
    if isinstance(tracking_shipment, dict):
        return _pick_gls_status(tracking_shipment)
    # progressBarIdent is always the English machine-readable code (e.g. INDELIVERY),
    # while state may be a localized Polish string (e.g. "W doręczeniu") which breaks mapping.
    ident = parcel_data.get("progressBarIdent")
    if isinstance(ident, str) and ident:
        return ident
    status = parcel_data.get("state") or parcel_data.get("status")
    if status is not None:
        return str(status)
    statuses = parcel_data.get("packageStatuses")
    if isinstance(statuses, list) and statuses:
        latest = statuses[0]
        if isinstance(latest, dict):
            for key in ("state", "status", "code", "name"):
                if latest.get(key) is not None:
                    return str(latest.get(key))
    return None

_STATUS_MAP = {
    "orlen": {
        # statusid values from the ORLEN Paczka account API.
        "CREATED": "created",
        "PRESHIPMENT": "created",
        "WAITING": "created",
        "SENT": "in_transport",
        "INTRANSIT": "in_transport",
        "INBOX": "in_transport",
        "SORTINGCENTER": "in_transport",
        "DELIVERYBRANCH": "in_transport",
        "COURIERCOLLECTED": "in_transport",
        "COURIERDEPOSIT": "in_transport",
        "DEPOSITED": "waiting_for_pickup",
        "CUSTOMERCOLLECTION_PUDO": "delivered",
        "CUSTOMERREMOTEOPENINGCOLLECTION": "delivered",
        "COLLECTED": "delivered",
        "EXPIRED": "returned",
        "EXPIRED_PUDO": "returned",
        "RETURNED": "returned",
        "CANCELLED": "cancelled",
        "PROBLEM": "exception",
        "FAILEDPARCELCOLLECTION": "exception",
    },
    "inpost": {
        "CREATED": "created",
        "CONFIRMED": "created",
        "OFFER_SELECTED": "created",
        "OFFERS_PREPARED": "created",
        "DISPATCHED_BY_SENDER": "in_transport",
        "DISPATCHED_BY_SENDER_TO_POK": "in_transport",
        "TAKEN_BY_COURIER": "in_transport",
        "TAKEN_BY_COURIER_FROM_POK": "in_transport",
        "COLLECTED_FROM_SENDER": "in_transport",
        "ADOPTED_AT_SOURCE_BRANCH": "in_transport",
        "ADOPTED_AT_SORTING_CENTER": "in_transport",
        "SENT_FROM_SOURCE_BRANCH": "in_transport",
        "SENT_FROM_SORTING_CENTER": "in_transport",
        "ADOPTED_AT_TARGET_BRANCH": "in_transport",
        "READDRESSED": "in_transport",
        "REDIRECT_TO_BOX": "in_transport",
        "PERMANENTLY_REDIRECTED_TO_BOX_MACHINE": "in_transport",
        "PERMANENTLY_REDIRECTED_TO_CUSTOMER_SERVICE_POINT": "in_transport",
        "UNSTACK_FROM_BOX_MACHINE": "in_transport",
        "AVIZO": "in_transport",
        "OUT_FOR_DELIVERY": "handed_out_for_delivery",
        "OUT_FOR_DELIVERY_TO_ADDRESS": "handed_out_for_delivery",
        "UNSTACK_FROM_CUSTOMER_SERVICE_POINT": "handed_out_for_delivery",
        "PICKUP_REMINDER_SENT_ADDRESS": "handed_out_for_delivery",
        "READY_TO_PICKUP": "waiting_for_pickup",
        "READY_FOR_COLLECTION": "waiting_for_pickup",
        "READY_TO_PICKUP_FROM_BRANCH": "waiting_for_pickup",
        "READY_TO_PICKUP_FROM_POK": "waiting_for_pickup",
        "READY_TO_PICKUP_FROM_POK_REGISTERED": "waiting_for_pickup",
        "PICKUP_REMINDER_SENT": "waiting_for_pickup",
        "STACK_IN_BOX_MACHINE": "waiting_for_pickup",
        "STACK_IN_CUSTOMER_SERVICE_POINT": "waiting_for_pickup",
        "AVIZO_COMPLETED": "waiting_for_pickup",
        "DELIVERED": "delivered",
        "COLLECTED_BY_CUSTOMER": "delivered",
        "RETURNED_TO_SENDER": "returned",
        "RETURN_PICKUP_CONFIRMATION_TO_SENDER": "returned",
        "NOT_COLLECTED": "returned",
        "PICKUP_TIME_EXPIRED": "returned",
        "STACK_PARCEL_PICKUP_TIME_EXPIRED": "returned",
        "STACK_PARCEL_IN_BOX_MACHINE_PICKUP_TIME_EXPIRED": "returned",
        "CANCELED": "cancelled",
        "CANCELLED": "cancelled",
        "CANCELED_REDIRECT_TO_BOX": "cancelled",
        "DELAY_IN_DELIVERY": "exception",
        "DELIVERY_ATTEMPT_FAILED": "exception",
        "UNDELIVERED": "exception",
        "UNDELIVERED_COD_CASH_RECEIVER": "exception",
        "UNDELIVERED_INCOMPLETE_ADDRESS": "exception",
        "UNDELIVERED_LACK_OF_ACCESS_LETTERBOX": "exception",
        "UNDELIVERED_NO_MAILBOX": "exception",
        "UNDELIVERED_NOT_LIVE_ADDRESS": "exception",
        "UNDELIVERED_UNKNOWN_RECEIVER": "exception",
        "UNDELIVERED_WRONG_ADDRESS": "exception",
        "REJECTED_BY_RECEIVER": "exception",
        "MISSING": "exception",
        "OVERSIZED": "exception",
        "CLAIMED": "exception",
        "COD_REJECTED": "exception",
        "C2X_REJECTED": "exception",
        "AVIZO_REJECTED": "exception",
        "COD_COMPLETED": "in_transport",
        "C2X_COMPLETED": "in_transport",
        "OTHER": "unknown",
    },
    "dpd": {
        "READY_TO_SEND": "created",
        "RECEIVED_FROM_SENDER": "in_transport",
        "SENT": "in_transport",
        "IN_TRANSPORT": "in_transport",
        "RECEIVED_IN_DEPOT": "in_transport",
        "REDIRECTED": "in_transport",
        "RESCHEDULED": "in_transport",
        "HANDED_OVER_FOR_DELIVERY": "handed_out_for_delivery",
        # PUDO variant: handed to the courier for delivery to a pickup point
        # (Zabka etc.) rather than to the door. Flips to READY_TO_PICK_UP on
        # arrival at the point. Mapped alongside its non-PUDO sibling; note the
        # generic fallback in normalize_status() cannot catch it, because that
        # tests for "handed over for delivery" with spaces while DPD sends
        # SCREAMING_SNAKE, so an explicit entry here is the only coverage.
        "HANDED_OVER_FOR_DELIVERY_PUDO": "handed_out_for_delivery",
        "READY_TO_PICK_UP": "waiting_for_pickup",
        # PUDO sibling: ready for collection AT a pickup point (vs. at the door).
        "READY_TO_PICK_UP_PUDO": "waiting_for_pickup",
        "SELF_PICKUP": "waiting_for_pickup",
        "HARD_RESERVED": "waiting_for_pickup",
        "DELIVERED": "delivered",
        "PICKED_UP": "delivered",
        "RETURNED_TO_SENDER": "returned",
        "EXPIRED_PICKUP": "returned",
        "UNSUCCESSFUL_DELIVERY": "exception",
    },
    "dhl": {
        "TT_MAG": "in_transport",
        "TT_EDWP": "in_transport",
        "TT_DWP_PUNKT": "handed_out_for_delivery",
        "TT_DWP_INT": "handed_out_for_delivery",
        "TT_DWP": "handed_out_for_delivery",
        "TT_MAG_INT": "in_transport",
        # TT_LK (internalStatus MAGLK) is DHL's "out for delivery" state — the
        # courier is en route, or the parcel is on its way to a POP/BOX point
        # (timelineStep/menuTimelineLabel = "Delivery"). It is NOT "ready to
        # collect at the point"; that is TT_AWI (awizo) below.
        "TT_LK": "handed_out_for_delivery",
        "TT_AWI": "waiting_for_pickup",
        # TT_OWL goes with internalStatus DRPDSP / menuTimelineLabel
        # "DeliveredToPoint" / step "Paczka czeka na odbiór": the parcel is
        # ready for collection at a DHL POP point, not a problem. It was
        # miscategorised as an exception, which made get_raw_status()'s
        # "problem code wins" rule override the correct DeliveredToPoint label.
        "TT_OWL": "waiting_for_pickup",
        "TT_OP": "delivered",
        "TT_DELAY_KUR": "exception",
        "TT_DELAY_MAG": "exception",
        "TT_DOR": "delivered",
        "TT_CS": "in_transport",
        "TT_ZWN": "returned",
        "TT_ZGN": "exception",
        "TT_LIK": "exception",
        "TT_DOR_ZWN": "returned",
        "SP_DSP": "in_transport",
        "TT_PRZEKIERUJ": "in_transport",
        "SP_CN": "cancelled",
        "ERR": "exception",
        "NONE": "created",
        "SHIPMENTINPREPARATION": "created",
        "INPREPARATION": "created",
        "WAITINGFORCOURIERPICKUP": "created",
        "ALLSTATUSES": "in_transport",
        "INDELIVERY": "handed_out_for_delivery",
        "ONTHEROAD": "in_transport",
        "POSTED": "in_transport",
        "SENT": "in_transport",
        "POSTEDATPOINT": "in_transport",
        "PICKEDUPBYCOURIER": "in_transport",
        "ROUTE": "in_transport",
        "REDIRECTED": "in_transport",
        "REDIRECTEDTOPOINT": "in_transport",
        "DELIVERY": "handed_out_for_delivery",
        "FOR_DELIVERY": "handed_out_for_delivery",
        "DELIVERYTOPOINT": "handed_out_for_delivery",
        "DELIVERYTOLOCKER": "handed_out_for_delivery",
        "READY": "waiting_for_pickup",
        "DELIVEREDTOPOINT": "waiting_for_pickup",
        "DELIVEREDTOLOCKER": "waiting_for_pickup",
        "DELIVEREDTOPARCELLOCKER": "waiting_for_pickup",
        "DELIVEREDTOPICKUPPOINT": "waiting_for_pickup",
        "RETRIEVEDFROMPOINT": "delivered",
        "RETRIEVEDFROMLOCKER": "delivered",
        "DELIVERED": "delivered",
        "DELIVEREDTOSENDER": "returned",
        "RETURNTOSENDER": "returned",
        "ROUTETOSENDER": "returned",
        "PARCELRETURNSTOSENDER": "returned",
        "PARCELRETURNEDTOSENDER": "returned",
        "RETURN": "returned",
        "RESIGNED": "cancelled",
        "RESIGNATED": "cancelled",
        "ERROR": "exception",
        "DELIVERYDELAY": "exception",
        "DELIVERYPROBLEM": "exception",
        "UNSUCCESSFULATTEMPTATDELIVERY": "exception",
        "SECONDUNSUCCESSFULATTEMPTATDELIVERY": "exception",
        "REFUSAL": "exception",
        "LOST": "exception",
        "DISPOSED": "exception",
    },
    "pocztex": {
        "PRZYGOTOWANA": "created",
        "NADANA": "in_transport",
        "W TRANSPORCIE": "in_transport",
        "W DORĘCZENIU": "handed_out_for_delivery",
        "W DORECZENIU": "handed_out_for_delivery",
        "AWIZOWANA": "waiting_for_pickup",
        "P_KWD": "waiting_for_pickup",
        "ODEBRANA W PUNKCIE": "delivered",
        "P_OWU": "delivered",
    },
    "gls": {
        "PREADVICE": "created",
        "PROCESSING": "created",
        "INTRANSIT": "in_transport",
        "INWAREHOUSE": "in_transport",
        "INPICKUP": "in_transport",
        "INDELIVERY": "handed_out_for_delivery",
        "READY_FOR_PICKUP": "waiting_for_pickup",
        "DELIVEREDPS": "waiting_for_pickup",
        "DELIVERED": "delivered",
        "RETURNED": "returned",
        "CANCELLED": "cancelled",
        "CANCELED": "cancelled",
        "NOTDELIVERED": "exception",
        "NOTPICKEDUP": "returned",
        "MULTIPACK": "in_transport",
        "UNAVAILABLE": "exception",
    },
    "allegro": {
        # delivery.status values from the /packages feed. The myorders feed
        # names the same stages differently (e.g. /packages PENDING is
        # status.primary.status IN_PREPARATION and delivery.status
        # WAYBILL_CREATED there), so both vocabularies are listed.
        "PENDING": "created",
        "IN_PREPARATION": "created",
        "WAYBILL_CREATED": "created",
        "NEW": "created",
        "BOUGHT": "created",
        "PAID": "created",
        "WAITING_FOR_SENDING": "created",
        "READY_FOR_SHIPMENT": "created",
        "READY_FOR_PROCESSING": "created",
        "SENT": "in_transport",
        "IN_TRANSIT": "in_transport",
        "IN_TRANSPORT": "in_transport",
        "IN_DELIVERY": "handed_out_for_delivery",
        "OUT_FOR_DELIVERY": "handed_out_for_delivery",
        "READY_FOR_PICKUP": "waiting_for_pickup",
        "READY_TO_PICKUP": "waiting_for_pickup",
        "AVAILABLE_FOR_PICKUP": "waiting_for_pickup",
        "DELIVERED": "delivered",
        "PICKED_UP": "delivered",
        "RECEIVED": "delivered",
        "RETURNED": "returned",
        "RETURN_IN_PROGRESS": "returned",
        "CANCELLED": "cancelled",
        "CANCELED": "cancelled",
        "PROBLEM": "exception",
        "DELIVERY_PROBLEM": "exception",
        "NOT_DELIVERED": "exception",
    },
    "ups": {
        # UPS dashboard `status` display strings (English even for pl_PL).
        "DELIVERED": "delivered",
        "OUT FOR DELIVERY": "handed_out_for_delivery",
        "OUT FOR DELIVERY TODAY": "handed_out_for_delivery",
        "ON THE WAY": "in_transport",
        "IN TRANSIT": "in_transport",
        "ARRIVED AT FACILITY": "in_transport",
        "DEPARTED FROM FACILITY": "in_transport",
        "PROCESSING AT UPS FACILITY": "in_transport",
        "ORIGIN SCAN": "in_transport",
        "PICKUP SCAN": "in_transport",
        "ORDER PROCESSED: READY FOR UPS": "created",
        "LABEL CREATED": "created",
        "SHIPMENT READY FOR UPS": "created",
        "READY FOR PICKUP": "waiting_for_pickup",
        "DELIVERED TO ACCESS POINT": "waiting_for_pickup",
        "EXCEPTION": "exception",
        "DELIVERY ATTEMPTED": "exception",
        "RETURNED TO SENDER": "returned",
        "RETURN TO SENDER": "returned",
    },
}

def _normalize_orlen_pl(text):
    """Classify an ORLEN Paczka Polish ``statusname`` to a canonical status.

    Used as a fallback when the machine ``statusid`` is not in the table. Order
    matters: terminal failures that still contain "odebr" (e.g. "nie zostala
    odebrana" = not collected) must be caught before the plain
    collected/delivered rule.
    """
    t = str(text or "").lower().translate(str.maketrans("\u0105\u0107\u0119\u0142\u0144\u00f3\u015b\u017c\u017a", "acelnoszz"))
    if not t:
        return "unknown"
    if "nie" in t and "odebr" in t:
        return "returned"
    if any(x in t for x in ["zwrot", "odesl", "wygasl", "przetermin", "nieodebr"]):
        return "returned"
    if any(x in t for x in ["anulow", "rezygn"]):
        return "cancelled"
    if any(x in t for x in ["problem", "niedorecz", "odmow", "uszkodz", "zagin"]):
        return "exception"
    if any(x in t for x in ["do odbioru", "czeka na odbior", "gotowa do odbior", "oczekuje na odbior", "mozesz odebrac", "odbierz", "awizo"]):
        return "waiting_for_pickup"
    if any(x in t for x in ["odebrana", "odebrano", "odebrane", "dorecz", "dostarcz", "wydano", "wydana"]):
        return "delivered"
    if any(x in t for x in ["przygotowan", "utworzon", "oczekuje na nadanie", "do nadania", "etykiet"]):
        return "created"
    if any(x in t for x in ["w drodze", "sortown", "przyjeta", "przyjeto", "nadana", "nadano", "nadanie", "transport", "przekierow", "magazyn", "doreczeni"]):
        return "in_transport"
    return "unknown"


def normalize_status(raw_status, courier):
    """Normalize status to one of the predefined keys."""
    status_text = str(raw_status or "").strip()
    if not status_text:
        return "unknown"

    status_upper = status_text.upper()
    courier_map = _STATUS_MAP.get(courier, {})
    if status_upper in courier_map:
        return courier_map[status_upper]

    if courier == "orlen":
        # raw is the Polish statusname (unmapped statusid) -> classify it.
        return _normalize_orlen_pl(status_text)

    status_lower = status_text.lower()
    status_ascii = status_lower.translate(str.maketrans("ąćęłńóśżź", "acelnoszz"))
    
    # Generic fallbacks
    if status_lower in {"ready"}:
        return "waiting_for_pickup"
    if any(x in status_lower for x in ["delivered to locker", "delivered to point", "delivered to parcel locker", "delivered to pickup point"]):
        return "waiting_for_pickup"
    if any(x in status_lower for x in ["picked up", "collected by", "collected"]):
        return "delivered"
    if any(x in status_lower for x in ["ready for collection", "ready to pick", "ready for pick"]):
        return "waiting_for_pickup"
    if any(x in status_lower for x in ["pickup", "collection", "locker"]):
        return "waiting_for_pickup"
    if "delivered" in status_lower:
        return "delivered"
    if "awizo" in status_ascii:
        return "waiting_for_pickup"
    if any(x in status_ascii for x in ["odebr", "wydan", "odebrane"]):
        return "delivered"
    if any(x in status_ascii for x in ["dorecz", "dostarcz"]):
        return "delivered"
    if any(x in status_ascii for x in ["zwrot", "odesl"]):
        return "returned"
    if any(x in status_ascii for x in ["anul", "rezygn"]):
        return "cancelled"
    if any(x in status_ascii for x in ["problem", "niedorecz", "odmow"]):
        return "exception"
    if any(x in status_lower for x in ["out for delivery", "handed over for delivery"]):
        return "handed_out_for_delivery"
    if any(x in status_lower for x in ["return", "returned"]):
        return "returned"
    if any(x in status_lower for x in ["cancel", "canceled", "cancelled"]):
        return "cancelled"
    if any(x in status_lower for x in ["fail", "failed", "delay", "exception", "undeliver", "missing", "rejected"]):
        return "exception"
    if any(x in status_lower for x in ["transit", "in transport", "departed", "arrived", "processed", "received", "adopted"]):
        return "in_transport"
    if any(x in status_lower for x in ["created", "pre-transit", "label", "confirmed", "info received", "ready to send"]):
        return "created"

    return "unknown"

def count_ready_for_pickup(parcels: list[dict], courier: str) -> int:
    """Count parcels whose normalized status means they await collection."""
    return sum(
        normalize_status(get_raw_status(parcel, courier), courier) == "waiting_for_pickup"
        for parcel in parcels
        if isinstance(parcel, dict)
    )


def get_orlen_pickup_code(parcel: dict) -> str | None:
    """The collection PIN, once the parcel is in the box (stirante#26).

    ORLEN hands the PIN out as soon as the parcel is created, but it only
    opens the box after the courier has put the parcel in it.
    """
    if normalize_status(get_raw_status(parcel, "orlen"), "orlen") != "waiting_for_pickup":
        return None
    return parcel.get("pickup_code") or None


def is_delivered(data: dict, courier: str) -> bool:
    """Check if parcel is delivered."""
    if is_archived(data, courier):
        return True
    status_key = normalize_status(get_raw_status(data, courier), courier)
    return status_key in {"delivered", "returned", "cancelled"}

def reconcile_departed_parcels(
    previous: list[dict] | None,
    current: list[dict],
    courier: str,
    missing_counts: dict[str, int],
    suppressed: set[str] | frozenset = frozenset(),
) -> tuple[list[tuple[str, dict]], list[dict], dict[str, int]]:
    """Describe parcels that left the active list since the last poll (stirante#13).

    Compare against the fresh, unfiltered response: the coordinator exposes
    only active parcels, so a terminal status would otherwise never be seen.
    A parcel missing from the response is kept for one more poll, so a
    transiently incomplete feed neither removes its entity nor fires a false
    removal. ``suppressed`` holds ids this poll's de-duplication handed to
    another account: those leave silently.

    Returns ``(events, retained, missing_counts)``: events are
    ``(name, data)`` for ``shipment_status_changed`` / ``shipment_removed``;
    retained are previous parcels to keep this poll.
    """
    if previous is None or not isinstance(current, list):
        return [], [], {}

    current_by_id = {}
    for parcel in current:
        if isinstance(parcel, dict):
            parcel_id = get_parcel_id(parcel, courier)
            if parcel_id is not None:
                current_by_id[str(parcel_id)] = parcel

    events = []
    retained = []
    next_missing_counts = {}
    for old_parcel in previous:
        if not isinstance(old_parcel, dict):
            continue
        parcel_id = get_parcel_id(old_parcel, courier)
        if parcel_id is None:
            continue

        parcel_id = str(parcel_id)
        new_parcel = current_by_id.get(parcel_id)
        if new_parcel is not None and not is_delivered(new_parcel, courier):
            continue

        if new_parcel is None:
            if parcel_id in suppressed:
                continue
            missed = missing_counts.get(parcel_id, 0) + 1
            if missed < 2:
                retained.append(old_parcel)
                next_missing_counts[parcel_id] = missed
                continue

        old_raw_status = get_raw_status(old_parcel, courier)
        event_data = {
            "courier": courier,
            "shipment_id": parcel_id,
            "old_status_raw": old_raw_status,
            "old_status_key": normalize_status(old_raw_status, courier),
        }
        if new_parcel is not None:
            new_raw_status = get_raw_status(new_parcel, courier)
            new_status_key = normalize_status(new_raw_status, courier)
            if new_status_key in {"delivered", "returned", "cancelled"}:
                events.append(
                    (
                        "shipment_status_changed",
                        {
                            **event_data,
                            "new_status_raw": new_raw_status,
                            "new_status_key": new_status_key,
                        },
                    )
                )
                continue
            reason = "archived"
        else:
            reason = "missing_from_feed"

        events.append(("shipment_removed", {**event_data, "reason": reason}))

    return events, retained, next_missing_counts


def get_shipment_entity_id(
    registry, domain: str, courier: str, entry_id: str, parcel_id: str
) -> str | None:
    """Find this account's parcel entity across old and account-scoped IDs."""
    for unique_id in (
        f"{courier}_{entry_id}_{parcel_id}",
        f"{courier}_{parcel_id}",
    ):
        entity_id = registry.async_get_entity_id("sensor", domain, unique_id)
        if entity_id is None:
            continue
        entity = registry.async_get(entity_id)
        if entity is not None and entity.config_entry_id == entry_id:
            return entity_id
    return None


def is_archived(data: dict, courier: str) -> bool:
    """Check if the courier has archived the parcel (finished, no longer incoming).

    Pocztex archives a shipment once it has been collected and blanks out its
    ``state``/``stateCode``/``history`` at the same time, so the status can never
    resolve to "delivered" — it normalizes to "unknown" and the parcel would be
    kept as active forever. The ``archived`` flag is the only reliable signal.
    """
    if not isinstance(data, dict):
        return False
    if courier == "pocztex":
        return data.get("archived") is True
    if courier == "orlen":
        return data.get("archived") is True
    return False


# --- Delivery destination -----------------------------------------------------

DELIVERY_HOME = "home"
DELIVERY_PARCEL_LOCKER = "parcel_locker"
DELIVERY_PICKUP_POINT = "pickup_point"
DELIVERY_UNKNOWN = "unknown"

# Checked in this order: a locker is also "a point", and names such as
# "Allegro Automat ORLEN Paczka" or "DPD Pickup Station" must land on locker.
_LOCKER_WORDS = ("automat", "paczkomat", "locker", "apm", "appkomat", "station", "box")
_POINT_WORDS = (
    "punkt", "pudo", "pickup", "pick_up", "pick up", "point", "pop", "odbi",
    "shop", "plac", "kiosk", "access",
)
_HOME_WORDS = ("kurier", "courier", "door", "drzwi", "home", "adres", "address")

# Keys that may name the delivery method on couriers whose schema has not been
# observed yet (Pocztex, UPS). Deliberately narrow: a wrong guess is worse than
# "unknown".
_GENERIC_TYPE_KEYS = (
    "deliverytype", "deliverymethod", "deliveryform", "servicetype",
    "pointtype", "pickuppointtype", "deliverypointtype",
)


def _classify_delivery_text(*values) -> str | None:
    """Classify free text / enum values by keyword."""
    text = " ".join(
        " ".join(str(v) for v in value) if isinstance(value, (list, tuple)) else str(value)
        for value in values
        if value
    ).lower().replace("ó", "o").replace("ł", "l")
    if not text:
        return None
    for words, result in (
        (_LOCKER_WORDS, DELIVERY_PARCEL_LOCKER),
        (_POINT_WORDS, DELIVERY_PICKUP_POINT),
        (_HOME_WORDS, DELIVERY_HOME),
    ):
        if any(word in text for word in words):
            return result
    return None


def _scan_delivery_type_fields(data, depth: int = 0) -> str | None:
    """Look for a recognisable delivery-method field in an unknown schema."""
    if depth > 3 or not isinstance(data, dict):
        return None
    for key, value in data.items():
        if isinstance(value, str) and key.lower() in _GENERIC_TYPE_KEYS:
            result = _classify_delivery_text(value)
            if result:
                return result
    for value in data.values():
        if isinstance(value, dict):
            result = _scan_delivery_type_fields(value, depth + 1)
            if result:
                return result
    return None


def get_delivery_type(parcel: dict, courier: str) -> str:
    """Return where a shipment is delivered: home, parcel_locker, pickup_point.

    Returns "unknown" when the courier's data does not say.
    """
    if not isinstance(parcel, dict):
        return DELIVERY_UNKNOWN
    result = None

    if courier == "inpost":
        point = parcel.get("pickUpPoint")
        if isinstance(point, dict):
            # type is a list such as ["parcel_locker"] or ["pop"].
            result = _classify_delivery_text(point.get("type")) or DELIVERY_PARCEL_LOCKER
        elif parcel.get("shipmentType") == "courier":
            result = DELIVERY_HOME

    elif courier == "dpd":
        delivery = parcel.get("delivery")
        if isinstance(delivery, dict):
            result = _classify_delivery_text(delivery.get("method")) or _classify_delivery_text(
                delivery.get("icon")
            )

    elif courier == "dhl":
        locker = parcel.get("lockerInfo")
        point = parcel.get("dhlPointInfo")
        if isinstance(locker, dict) and locker.get("id"):
            result = DELIVERY_PARCEL_LOCKER
        elif isinstance(point, dict) and point.get("name"):
            result = DELIVERY_PICKUP_POINT
        else:
            result = _classify_delivery_text(parcel.get("packageType"))

    elif courier == "gls":
        data = parcel.get("trackingShipment")
        if not isinstance(data, dict):
            data = parcel
        result = {
            "TO_DOOR": DELIVERY_HOME,
            "APM": DELIVERY_PARCEL_LOCKER,
            "PUDO": DELIVERY_PICKUP_POINT,
        }.get(str(data.get("deliveryMethod") or "").upper())
        if result is None:
            shop = data.get("parcelShop")
            shop_type = shop.get("parcelShopType") if isinstance(shop, dict) else None
            result = _classify_delivery_text(shop_type or data.get("parcelShopType"))

    elif courier == "allegro":
        # delivery_name / pickup_point_name come from the myorders feed, e.g.
        # "Allegro Automat ORLEN Paczka" / "Allegro Kurier DPD".
        result = _classify_delivery_text(parcel.get("delivery_name")) or _classify_delivery_text(
            parcel.get("pickup_point_name")
        )
        if result is None and parcel.get("pickup_point_name"):
            result = DELIVERY_PICKUP_POINT
        if result is None and parcel.get("delivery_name"):
            # Named method without a pickup point: delivered to the address.
            result = DELIVERY_HOME
        if result is None:
            result = _classify_delivery_text(parcel.get("delivery_subtitle"))

    elif courier == "orlen":
        point_type = str(parcel.get("pickup_point_type") or "").lower()
        if point_type in ("machine", "locker"):
            result = DELIVERY_PARCEL_LOCKER
        elif point_type:
            result = DELIVERY_PICKUP_POINT

    if result is None:
        raw = parcel.get("_raw_response")
        result = _scan_delivery_type_fields(raw if isinstance(raw, dict) else parcel)

    return result or DELIVERY_UNKNOWN


# Keys under which carriers put recipient data (name, phone, e-mail, address).
_RECIPIENT_KEYS = (
    "receiver",
    "recipient",
    "courierdeliveryshipmentinfo",
    "deliveryaddress",
    "delivery_address",
    "consignee",
    "pickuppoint",
    "lockerinfo",
    "dhlpointinfo",
    "parcelshop",
    "point",
)


def _digits(text: str) -> str:
    return "".join(ch for ch in str(text) if ch.isdigit())


def _collect_strings(value, out: list[str]) -> None:
    if isinstance(value, dict):
        for item in value.values():
            _collect_strings(item, out)
    elif isinstance(value, list):
        for item in value:
            _collect_strings(item, out)
    elif isinstance(value, (str, int)) and not isinstance(value, bool):
        out.append(str(value))


def get_recipient_texts(parcel: dict) -> list[str]:
    """Collect recipient name, phone and address strings from any carrier payload."""
    texts: list[str] = []

    def _walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                folded = str(key).lower()
                if any(marker in folded for marker in _RECIPIENT_KEYS):
                    _collect_strings(item, texts)
                elif isinstance(item, (dict, list)):
                    _walk(item)
        elif isinstance(value, list):
            for item in value:
                _walk(item)

    _walk(parcel)
    return texts


def get_recipient_contacts(parcel: dict) -> tuple[list[str], list[str]]:
    """Recipient phone numbers (last 9 digits) and e-mails, for the card filter (stirante#5)."""
    phones: list[str] = []
    emails: list[str] = []
    for text in get_recipient_texts(parcel):
        if "@" in text and "." in text.split("@")[-1]:
            email = text.strip().lower()
            if email not in emails:
                emails.append(email)
            continue
        digits = _digits(text)
        # Phone numbers only: tracking and point ids are longer or shorter.
        if 9 <= len(digits) <= 12 and digits[-9:] not in phones:
            phones.append(digits[-9:])
    return phones, emails
