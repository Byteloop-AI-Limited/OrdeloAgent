"""Callback-data conventions for Ordelo Telegram bots.

One CallbackData subclass per action family, each with a short `prefix`. Payloads carry
opaque short refs, never authority: every handler re-checks the actor and current state
(ADR 0011 decision 5). Telegram limits callback_data to 64 BYTES after .pack().
"""

from typing import Literal

from aiogram.filters.callback_data import CallbackData

CALLBACK_DATA_MAX_BYTES = 64


def fits_callback_limit(data: CallbackData) -> bool:
    return 1 <= len(data.pack().encode()) <= CALLBACK_DATA_MAX_BYTES


class InviteDecision(CallbackData, prefix="inv"):
    """Confirm (y) or decline (n) linking this chat via an invite code, e.g. 'inv:Ab3_xY9kLm0Q:y'.

    The code is the invite's opaque secret; the claim still checks it atomically in the database.
    """

    code: str
    action: Literal["y", "n"]


class OrderAction(CallbackData, prefix="ord"):
    """A tap on an order card or kitchen receipt, e.g. 'ord:ELAS-CEKT-22:d:pk:15'.

    o: order number; t: 'd' delivery / 't' takeaway; a: 'acc' accept, 'dec' decline, 'pk' pickup
    time (order cards); 'rdy' food ready, 'adj' move pickup later, 'col' takeaway collected, 'st' tap on the status badge
    (kitchen receipts; 'st' changes nothing: it only redraws the receipt's copies from the database), 'cc' Contact customer
    (kitchen receipts of Ordelo orders: an audited reveal of name and phone, sent privately to the tapper; changes nothing).
    m: minutes after the order time for 'pk'; +minutes over the ORIGINAL pickup (10 or 20) for 'adj'; 0 otherwise.
    Carries no authority: the database re-checks who tapped and the order's current state on every tap.
    """

    o: str
    t: Literal["d", "t"]
    a: Literal["acc", "dec", "pk", "rdy", "adj", "col", "st", "cc"]
    m: int = 0


# ---- rider bot (bot_key 'rider'; ADR 0011, Amendment 3) ------------------------------------------------------


class RiderSignup(CallbackData, prefix="rsu"):
    """A sign-up choice on the rider bot, e.g. 'rsu:t:Salisbury' (town) or 'rsu:v:bike' (vehicle type).

    v is the chosen value as t_rider_choices() listed it. Carries no authority and no phone: t_rider_set_profile() finds
    the rider by the tapping person's from_user.id and accepts only values that are still listed (D39, D41).
    """

    s: Literal["t", "v"]
    v: str


class RiderInviteSignup(CallbackData, prefix="ris"):
    # Scope the choice to the non-secret reference of the current invite claim.

    c: int
    s: Literal["t", "v"]
    v: str


class RiderOffer(CallbackData, prefix="ro1"):
    """Accept (a) or decline (d) a job offer on the rider bot, e.g. 'ro1:84217:a' (phase R4, D48).

    d is the delivery_dispatch id. Packing is serialisation, not authorisation: the handler checks that the tapping
    person's tuid is the dispatch's rider and that the offer is still open before calling respond_to_offer().
    """

    d: int
    a: Literal["a", "d"]


class RiderJobAction(CallbackData, prefix="rj1"):
    """A tap on a job-card button on the rider bot, e.g. 'rj1:84217:pk' (pickup pin), 'dr' (drop-off pin), 'cc' (customer
    contact), 'cx' (Cancel job; the confirm step then happens inside the card). The handler checks the tapping person is the dispatch's rider and the dispatch thread is open, then gives the
    agent the same words a WhatsApp tap gives it (ordelo/rider_messaging/models.JOB_CARD_ACTIONS)."""

    d: int
    a: Literal["pk", "dr", "cc", "cx"]


class RiderInstructionAck(CallbackData, prefix="ri1"):
    """The optional "👍 Got it" under updated delivery instructions on the rider bot, e.g. 'ri1:84217:3' (d = dispatch id,
    r = instruction revision). Carries no authority: the handler checks the tapping rider owns the dispatch, the job is still
    inflight and rider_instruction_acknowledge() accepts only the latest revision."""

    d: int
    r: int


class RiderCancelConfirm(CallbackData, prefix="rc1"):
    """Cancel confirmation; the handler checks the rider and dispatch."""
    d: int
    t: str
    a: Literal["y", "n"]


class RiderCancelReason(CallbackData, prefix="rr1"):
    """The reason picked under a cancelled job card, e.g. 'rr1:84217:vehicle' (D4). c is the reason CODE only (at most 16
    chars, a-z0-9_; the RPC is the authority on which codes exist). Carries no authority: the handler finds the rider by the
    tapping person's tuid and the RPC checks the dispatch belongs to them."""

    d: int
    c: str


class RiderPause(CallbackData, prefix="rp1"):
    """A break length picked under /off on the rider bot, e.g. 'rp1:6h' (phase R5, ADR 0013).

    k is a duration key as pause_options('rider') listed it. Carries no authority: the handler finds the rider by the
    tapping person's from_user.id, and pause_start() accepts only keys still listed in ordelo_config.
    """

    k: str


class AdminChannels(CallbackData, prefix="ac1"):
    """A channel choice under /channels on the restaurant bot: 't' Telegram only, 'w' WhatsApp only, 'b' both, e.g. 'ac1:t'.

    Carries no authority: the handler finds the admin record by the tapping person's from_user.id (t_admin_profile) and
    admin_set_channels() changes only that record.
    """

    c: Literal["t", "w", "b"]


class AdminPause(CallbackData, prefix="ap1"):
    """An alert-pause length picked under /off on the restaurant bot, e.g. 'ap1:1d' (phase R6, D52).

    k is a duration key as pause_options('rest_admin') listed it. Carries no authority: t_admin_pause() finds the
    restaurants and the admin phone by the tapping person's from_user.id and applies the last-admin guard.
    """

    k: str


class SysAdminLink(CallbackData, prefix="sa1"):
    """The "System dashboard" button under /manage on the restaurant bot: 'sa1:go'.
    Carries no identity and no token: the handler asks dashboard_links.issue("sys_admin") for the TAPPING person
    (from_user.id), which re-checks overwatch membership in SQL, so an old button on a removed member gets nothing.
    """
    a: Literal["go"] = "go"


class SurveyTap(CallbackData, prefix="sv1"):
    """An answer button under a survey question, e.g. 'sv1:12:q1:y' (survey id, question id, option key).

    Question ids and option keys match ^[a-z0-9]{1,8}$ (validated when the survey is defined), so the data is at most
    about 30 bytes. Carries no authority: t_survey_respond() checks the tapping person (from_user.id) is a recipient.
    """

    survey_id: int
    qid: str
    opt: str


class SimOfferTap(CallbackData, prefix="so1"):
    """Accept/Decline under a simulated offer card (ordelo_surveys/sim_offer), e.g. 'so1:12:a' (survey id, a=accept d=decline).

    About 12 bytes. Carries no authority: t_survey_respond() checks the tapping person (from_user.id) is a recipient.
    It never reaches delivery_dispatch, rider_links or the rider agent.
    """

    survey_id: int
    a: Literal["a", "d"]


class DemoTap(CallbackData, prefix="dm1"):
    """A tap in a guided practice run (/demo), on the rider bot or the restaurant bot, e.g. 'dm1:12:offer:accept'.

    r is t_survey_run.run_id; s is the demo step the button belongs to. Rider steps: intro, offer, card, question.
    Restaurant steps: intro, order, pickup, finding, receipt, pickedup, question. a is the action: start, accept,
    decline, p5/p15/p25, next, st, replay, y/n, the rider actions pk, dr, cc, cx, or a question option key. At most about 50 bytes (step ids are at most
    12 characters, option keys at most 8). Carries no authority: the run RPCs check the tapping person (from_user.id) owns
    the run and that it is still active.
    """

    r: int
    s: str
    a: str
