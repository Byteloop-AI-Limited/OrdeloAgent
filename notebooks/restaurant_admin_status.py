# %% Set the restaurant, then run the cells below. Everything here is READ-ONLY.
rest_ref = "CRMS"

# %% Setup: service-role client (these roster objects are service-role only). Blocking calls are fine in a notebook.
import pandas as pd
from config import client_ordelo_service as db

MASK = True  # set False to see full phone numbers (local debugging only)
pd.set_option("display.width", 220)
pd.set_option("display.max_columns", 30)
pd.set_option("display.max_colwidth", 60)


def mask(phone):
    s = str(phone or "")
    return f"{s[:4]}•••••{s[-3:]}" if MASK and len(s) > 7 else s


def rpc(name, **args):
    return db.rpc(name, args).execute().data


def table(rows, phone_cols=("phone", "raw")):
    df = pd.DataFrame(rows or [])
    for col in phone_cols:
        if col in df:
            df[col] = df[col].map(mask)
    return df


restaurant = db.table("restaurant_master").select(
    "rest_ref,rest_name,mode,mode_since,city,regular_city,auto_accept,public_phone").eq("rest_ref", rest_ref).execute().data
assert len(restaurant) == 1, f"{rest_ref} matches {len(restaurant)} restaurants"

# %% 1. Restaurant and live mode
r = restaurant[0]
print(f"{r['rest_ref']}  {r['rest_name']}  mode={r['mode']} since {r['mode_since']}  city={r['city']} (regular {r['regular_city']})")
if r["mode"] == "test":
    print("TEST MODE: the testers below are the roster in force; regular admins are inactive until live/closed.")

# %% 2. Roster in force with Telegram link status (who actually receives alerts, and where)
#      linked=True means the admin shared their phone with OrdeloRestaurantBot; channels shows where alerts go.
roster = table(rpc("admin_roster_status", p_rest_ref=rest_ref))
roster

# %% 3. Regular admin memberships (real admins, whatever the mode) with Telegram link state
#      In test mode these are not on the roster in force, but they can still link (the bot says "not active yet").
memberships = rpc("admin_memberships", p_rest_ref=rest_ref)
members = table(memberships["members"]) if memberships.get("result") == "ok" else pd.DataFrame()
members if len(members) else memberships

# %% 4. Onboarding summary: who of the real admins is linked, and who still has to link
if len(members):
    waiting = members[~members["linked"]]
    print(f"Regular admins: {int(members['linked'].sum())} of {len(members)} linked to Telegram"
          + (" (restaurant in test: alerts start when it goes live)" if r["mode"] == "test" else ""))
    if len(waiting):
        print("Still to link (Start in the bot, then Share my phone number):")
        print(waiting[["name", "phone", "channels"]].to_string(index=False))
else:
    print("No regular admins.")
if r["mode"] == "test" and len(roster):
    print(f"Roster in force (testers): {int(roster['linked'].sum())} of {len(roster)} linked")

# %% 5. Testers for this restaurant (the roster in force while in test mode) and removal history
testers = rpc("admin_testers", p_rest_ref=rest_ref)
print("result:", testers["result"])
table(testers["testers"])

# %% 6. Other restaurants each current admin also manages
admins = [m["phone"] for m in memberships.get("members", [])]
rows = db.table("admin_roster").select("rest_ref,phone").in_("phone", admins).execute().data if admins else []
table(rows).sort_values(["phone", "rest_ref"]) if rows else "none"

# %% 7. Sys-admin (overwatch) access of these phones: these see the System dashboard but are not restaurant admins
overwatch = (db.table("ordelo_config").select("config_value").eq("config_key", "overwatch_list").execute().data or [{}])[0].get("config_value", "")
listed = {p.strip() for p in overwatch.split(",") if p.strip()}
pd.DataFrame([{"phone": mask(p), "in_overwatch": p in listed} for p in admins])
