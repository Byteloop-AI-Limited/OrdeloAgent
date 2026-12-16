# Admin handoff: linking Telegram after an add

Read this after `admin-add` succeeds, or when the owner asks why a new admin cannot link.

## What the admin does

1. Opens `https://t.me/<bot>?start=admin`. `<bot>` is `ordelo_config.TGRAM_REST_ADMIN_BOT_USERNAME`
   (`OrdeloRestaurantBot` on live). The link is the same for every admin and is not a secret.
2. Presses **Start** (`cmd_start`, `channels/telegram/rest_admin/router.py:90`). An unlinked chat gets a
   "Share my phone number" button.
3. Taps **Share my phone number**. The bot only accepts the sender's own contact (`on_contact`, `router.py:121`) and
   passes it to `t_admin_link` (`ordelo_datamodels/restaurant_admin/admin_roster.sql:270`).
4. Sends **/manage** for a one-time link to the restaurant dashboard (`channels/telegram/rest_admin/manage.py:65`;
   the link works once and expires in 30 minutes). On WhatsApp, `/login` does the same
   (`watomation/on_message_wa_handler.py:336`).
5. Sends **/demo** for a practice order (`router.py:74`, `:263`; [docs/telegram-surveys.md §10](../../../../docs/telegram-surveys.md)).
   `/demo` is refused while a real order is waiting for Accept or Decline. That is by design.

Once linked, new-order alerts go to Telegram **instead of** WhatsApp: `linked` sets `channels = {telegram}`.
Use `admin-channels … --channels telegram,whatsapp` if the owner wants both.

## The message

`rest_update.py admin-add` builds it in `handoff.message`:

```
Hi {name}, you're now an admin for {rest_name} on Ordelo.
1. Open {link} in Telegram and press Start.
2. Tap "Share my phone number". Use the Telegram account on the number ending {last 3 digits}.
3. Send /manage any time for a one-time link to your restaurant dashboard (it expires in 30 minutes).
4. Send /demo for a short practice order, so you know how Accept, Decline and pickup times work.
New-order alerts will come to Telegram once you're linked (instead of WhatsApp).
```

In test mode the report adds `handoff.note`: the admin can link now and the bot says the restaurant is not active yet;
order alerts and `/manage` start when it goes live (`python -m ordelo_env plan --to live <REF>`, then `apply`, with owner
approval). Give the owner the message and the note together.

## What `t_admin_link` answers, and what to do

| Result | Meaning | Next step |
|---|---|---|
| `linked` | First link for this phone. | Done. Alerts now go to Telegram. |
| `relinked` | Same phone, new Telegram account; old portal sessions were ended. | Done. |
| `already_linked` | This account was already linked to this phone. | Done. |
| `not_on_roster` | The phone is on no restaurant's roster in force, holds no active regular or tester membership and is not overwatch. | Usually a typo in the number or a removed admin. Check `link-status` and the memberships. |
| `tuid_taken` | That Telegram account is linked to a different phone. | Find the other phone; `admin-unlink` it only if the owner confirms it is the same person. |
| `bad_phone` | The shared contact had no usable number. | Ask the admin to share again from the phone itself. |

`python rest_update.py link-status --rest-ref <REF> --phone <phone>` reads `admin_roster_status`
(`admin_roster.sql:435`): `linked`, `channels`, `paused`, Telegram name. An empty roster for the phone means it is not
on the roster in force.

## After a remove

`/start` replies "This number isn't on any restaurant's admin list any more" (`NO_LONGER_ADMIN`, `router.py:64`) when
the phone has no restaurant left. The Telegram link itself stays until `admin-unlink`.
