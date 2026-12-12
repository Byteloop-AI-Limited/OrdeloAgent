#!/usr/bin/env python3
"""Drive the Strikers web storefront and the owner's Telegram Web chats through agent-desktop (headless).

Standard library only; no application import, no network call, no database access. Every page action is an accessibility
press or set-value on one freshly found element; tg-tab and wa-tab only select or re-point an existing Chrome tab
(AppleScript), never open one. Usage (see ../SKILL.md):

  chrome_order.py windows
  chrome_order.py open URL [--in WIN]                       open URL in a NEW Chrome window (or as a tab in WIN), print the window id
  chrome_order.py close WIN                                 close a window this run opened
  chrome_order.py dump WIN [--grep RE]                      text and controls of the visible page
  chrome_order.py click WIN ROLE NAME                       press the only element with this role and exact name
  chrome_order.py order Collection|Delivery [--qty 2] [--review-only] [--via-wa] [--in WIN]
                                                            new window: TEST3100 x qty -> review -> Simulate payment;
                                                            prints "ORDER WIN" (WIN = its tracking page);
                                                            --via-wa opens the WhatsApp-attributed storefront
  chrome_order.py resume WIN [--qty 2]                      finish a checkout left open in WIN (same checks)
  chrome_order.py watch-page WIN SECONDS                    print the tracking page's wording as it changes
  chrome_order.py tg-read WIN BOT [--tail 30]
  chrome_order.py tg-tap WIN BOT ORDER LABEL_RE             press a button belonging to ORDER in the open bot chat
  chrome_order.py tg-buttons WIN BOT [--order ORDER] [--match RE]
                                                            token saving: only the buttons in the bot chat, one line each
                                                            ("ORDER | label"), optionally for one order / matching RE
  chrome_order.py buttons WIN [--match RE]                  token saving: only the buttons of the single page in WIN
  chrome_order.py tabs [WIN]                                token saving: one line per Chrome tab (ref, selected, title)
  chrome_order.py tab-select WIN TITLE_RE                   press the one tab whose title matches (e.g. a split-view pane)
  chrome_order.py tg-say WIN BOT TEXT                       type TEXT into the open bot chat and send it
  chrome_order.py tg-tab BOT [--account N]                  bring the owner's EXISTING Telegram Web tab for BOT to the front
                                                            (re-points a Telegram tab of that account if none shows BOT)
  chrome_order.py wa-tab                                    bring the owner's EXISTING WhatsApp Web tab to the front; if a page
                                                            opened api.whatsapp.com / wa.me, load that message there and close it
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

APP = "Google Chrome"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
# The owner's "10hith" profile (display name "lOhith", directory Default) is the ONLY profile for local testing.
PROFILE = "--profile-directory=Default"
# Only take effect when they start Chrome; a running Chrome ignores them (restart it as in ../SKILL.md section 2).
BACKGROUND_ARGS = ["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                   "--disable-background-timer-throttling"]
STORE = "https://restaurant-test.ordelo.app/town/orpington/strk"
BOTS = ("OrdeloRestaurantBot", "ByteloopRidersBot")
ORDER_RE = re.compile(r"\b[A-Z]{4}-[A-Z]{4}-\d{2,3}\b")
TEST_NOTICE = "This is a test order"
TEST_ITEM = "TEST3100"


def die(message):
    print("STOP:", message)
    sys.exit(1)


def ad(*args, check=True):
    """Run agent-desktop and return its data. Never retries an action."""
    run = subprocess.run(["agent-desktop", *args], capture_output=True, text=True)
    try:
        body = json.loads(run.stdout)
    except ValueError:
        die(f"agent-desktop {args[0]}: {run.stdout[:200]} {run.stderr[:200]}")
    if check and not body.get("ok"):
        die(f"agent-desktop {args[0]}: {json.dumps(body.get('error'))[:400]}")
    return body.get("data") or {}


def flat(node, out=None):
    out = [] if out is None else out
    out.append(node)
    for child in node.get("children", []):
        flat(child, out)
    return out


def text(node):
    parts = [str(node.get(k) or "").replace("\n", " ").strip() for k in ("name", "value")]
    return " | ".join(dict.fromkeys(p for p in parts if p))


def snapshot(win, *extra):
    # No --compact: it drops the confirmation countdown (role="timer").
    return flat(ad("snapshot", "--window-id", win, "--max-depth", "50", "--timeout-ms", "30000", *extra)["tree"])


def windows():
    return [w["id"] for w in ad("list-windows", "--app", APP)]


BACKGROUND_FLAG = BACKGROUND_ARGS[0]
_background_ok = None


def background_ok():
    """Chrome was started with the flags that keep hidden windows rendering (see ../SKILL.md, section 2)."""
    global _background_ok
    if _background_ok is None:
        ps = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True).stdout
        _background_ok = any(line.startswith(CHROME) and BACKGROUND_FLAG in line for line in ps.splitlines())
    return _background_ok


def focus(win):
    # A window hidden behind another stops rendering, so its tree goes stale or empty, unless Chrome runs with the
    # background flags: then every step works with Chrome behind other apps and nothing is brought forward.
    if background_ok():
        return
    ad("focus-window", "--window-id", win)
    time.sleep(1.5)


def url(nodes):
    return next((n.get("value") or "" for n in nodes if (n.get("name") or "").startswith("Address and search")), "")


def page(win):
    """Nodes inside the (single) page of the window, plus its URL."""
    nodes = snapshot(win)
    areas = [n for n in nodes if n.get("role") == "webarea"]
    if len(areas) != 1:
        die(f"{win}: expected one page, found {len(areas)} (loading, hidden, or a split view)")
    return flat(areas[0]), url(nodes)


def press(win, role, name):
    nodes, _ = page(win)
    hits = [n for n in nodes if n.get("role") == role and (n.get("name") or "").strip() == name and n.get("ref_id")]
    if len(hits) != 1:
        die(f"{len(hits)} {role} named {name!r} in {win}")
    ad("click", hits[0]["ref_id"])


def wait_for(win, predicate, seconds, what):
    end = time.time() + seconds
    while time.time() < end:
        nodes = snapshot(win)
        if predicate(nodes):
            return nodes
        time.sleep(0.7)
    die(f"{win}: {what} did not appear in {seconds}s")


def has(role, name):
    return lambda nodes: any(n.get("role") == role and (n.get("name") or "").strip() == name for n in nodes)


def open_window(address):
    """A new window, never a tab: Chrome puts tabs in whichever window it thinks was used last."""
    before = set(windows())
    subprocess.run([CHROME, PROFILE, *BACKGROUND_ARGS, "--new-window", address], capture_output=True)
    end = time.time() + 15
    while time.time() < end:
        new = [w for w in windows() if w not in before]
        if new:
            time.sleep(5)
            return new[0]
        time.sleep(0.5)
    die("no new Chrome window")


def open_tab(win, address):
    """A new tab in an existing window of this run (the owner prefers tabs to new windows)."""
    if win not in windows():
        die(f"{win} is not an open Chrome window")
    focus(win)
    subprocess.run([CHROME, PROFILE, *BACKGROUND_ARGS, address], capture_output=True)  # a tab in the focused window (same profile)
    time.sleep(5)
    return win


def osa(script, *args):
    """Run AppleScript with argv; return its stripped result or die."""
    run = subprocess.run(["osascript", "-", *args], input=script, capture_output=True, text=True)
    if run.returncode:
        die("osascript: " + run.stderr.strip()[:200])
    return run.stdout.strip()


# Owner, 8 Dec 2026: reuse the WhatsApp Web and Telegram Web tabs already open in Chrome; never open new ones.
TG_TAB = """
on run argv
  tell application "System Events" to set frontApp to name of first process whose frontmost is true
  set res to my main(argv)
  if frontApp is not "Google Chrome" then tell application frontApp to activate
  return res
end run

on main(argv)
  set bot to item 1 of argv
  set acct to item 2 of argv
  tell application "Google Chrome"
    set fallbackW to missing value
    repeat with w in windows
      set i to 0
      repeat with t in tabs of w
        set i to i + 1
        set u to URL of t
        if u starts with "https://web.telegram.org/" then
          if acct is "1" then
            set mine to (u does not contain "account=") or (u contains "account=1")
          else
            set mine to (u contains ("account=" & acct))
          end if
          if mine then
            if u contains ("#@" & bot) then return "reused " & i & " " & (count of tabs of w)
            if fallbackW is missing value then
              set fallbackW to w
              set fallbackI to i
            end if
          end if
        end if
      end repeat
    end repeat
    if fallbackW is missing value then return "none"
    set t to tab fallbackI of fallbackW
    if acct is "1" then
      set URL of t to "https://web.telegram.org/k/#@" & bot
    else
      set URL of t to "https://web.telegram.org/k/?account=" & acct & "#@" & bot
    end if
    return "re-pointed " & fallbackI & " " & (count of tabs of fallbackW)
  end tell
end main
"""

WA_TAB = """
on run argv
  tell application "System Events" to set frontApp to name of first process whose frontmost is true
  set res to my main(argv)
  if frontApp is not "Google Chrome" then tell application frontApp to activate
  return res
end run

on main(argv)
  tell application "Google Chrome"
    set waW to missing value
    set handoff to ""
    repeat with w in windows
      set i to 0
      repeat with t in tabs of w
        set i to i + 1
        set u to URL of t
        if u starts with "https://web.whatsapp.com" then
          if waW is not missing value then return "many"
          set waW to w
          set waI to i
        end if
      end repeat
    end repeat
    if waW is missing value then return "none"
    repeat with w in windows
      repeat with t in tabs of w
        set u to URL of t
        if (u starts with "https://api.whatsapp.com/send") or (u starts with "https://wa.me/") then
          if u contains "?" then
            set handoff to text ((offset of "?" in u) + 1) thru -1 of u
            if u starts with "https://wa.me/" then
              set ph to text 15 thru ((offset of "?" in u) - 1) of u
              set handoff to "phone=" & ph & "&" & handoff
            end if
          end if
          close t
          exit repeat
        end if
      end repeat
      if handoff is not "" then exit repeat
    end repeat
    if handoff is not "" then set URL of (tab waI of waW) to "https://web.whatsapp.com/send?" & handoff
    if handoff is "" then return "reused " & waI & " " & (count of tabs of waW)
    return "handoff " & waI & " " & (count of tabs of waW)
  end tell
end main
"""


def select_tab(index, count, word):
    """Press Chrome tab number INDEX (1-based, of COUNT tabs in its window) through accessibility.

    AppleScript's active-tab change does not reach the accessibility tree, so page() would still read the old tab.
    Tab titles carry their own numbers and unread counts, so the tab is found by position, not by title.
    """
    index, count = int(index), int(count)
    for win in windows():
        tree = ad("snapshot", "--window-id", win, "--max-depth", "12", check=False).get("tree")
        if not tree:  # not exposed through accessibility (minimised, another Space)
            continue
        strip = [n for n in flat(tree) if n.get("role") == "radiobutton" and n.get("ref_id")]
        if len(strip) == count and re.search(word, strip[index - 1].get("name") or "", re.I):
            focus(win)
            ad("click", strip[index - 1]["ref_id"])
            return win
    die(f"tab {index} of {count} ({word}) not found through accessibility")


def cmd_tg_tab(a):
    if a.bot not in BOTS:
        die(f"only {BOTS}")
    out = osa(TG_TAB, a.bot, str(a.account))
    if out == "none":
        die("no Telegram Web tab for that account is open: ask the owner to open one (never open a new tab)")
    how, index, count = out.split()
    if how == "re-pointed":
        time.sleep(4)
    win = select_tab(index, count, "Telegram|web\\.telegram")
    time.sleep(3)
    print(how, "tab", index, "in", win)


def cmd_wa_tab(a):
    out = osa(WA_TAB)
    if out in ("none", "many"):
        die(f"expected exactly one WhatsApp Web tab, found {out}: ask the owner")
    how, index, count = out.split()
    win = select_tab(index, count, "WhatsApp")
    time.sleep(10 if how == "handoff" else 3)
    print(how, "tab", index, "in", win)  # handoff: the message waits in the chat's box; send it with wa_chat.py send-prefill

def cmd_open(a):
    print(open_tab(a.into, a.url) if a.into else open_window(a.url))


def cmd_close(a):
    nodes = snapshot(a.win)
    if sum(n.get("role") == "webarea" for n in nodes) > 1:
        die("split view: this is the owner's window")
    hits = [n for n in nodes if n.get("role") == "button" and n.get("name") == "Close" and n.get("ref_id")]
    if not hits:
        die("no window Close button")
    ad("click", hits[-1]["ref_id"])


def cmd_dump(a):
    nodes, where = page(a.win)
    print("URL", re.sub(r"(activate|/o)/[\w-]+", r"\1/***", where))
    for n in nodes:
        line = f"{n.get('role')} {n.get('ref_id', '')} {text(n)[:200]} {n.get('states') or ''}"
        if text(n) and (not a.grep or re.search(a.grep, line, re.I)):
            print(re.sub(r"(activate|/o)/[\w-]+", r"\1/***", line))


def test_basket_quantity(win):
    nodes, _ = page(win)
    if not has("heading", "Your basket")(nodes):
        die(f"{win}: open the STRK basket before continuing")
    buttons = [(i, (n.get("name") or "").strip()) for i, n in enumerate(nodes) if n.get("role") == "button"]
    remove_buttons = [name for _, name in buttons if name.startswith("Remove ")]
    if remove_buttons != [f"Remove {TEST_ITEM}"]:
        die(f"{win}: the basket must contain only {TEST_ITEM}; inspect it before continuing")
    decrease = next((i for i, name in buttons if name == f"Decrease {TEST_ITEM} quantity"), None)
    increase = next((i for i, name in buttons if name == f"Increase {TEST_ITEM} quantity"), None)
    if decrease is not None and increase is not None and decrease < increase:
        quantities = [text(n) for n in nodes[decrease + 1:increase] if n.get("role") == "statictext"]
        quantities = [q for q in quantities if q.strip() != "in basket"]  # the storefront labels the number since Dec 2026
        if len(quantities) == 1 and re.fullmatch(r"[1-9][0-9]*", quantities[0]):
            return int(quantities[0])
    die(f"{win}: could not read the {TEST_ITEM} basket quantity")


def cmd_order(a):
    if a.qty < 1:
        die("order quantity must be at least one")
    address = STORE + ("?via=wa" if a.via_wa else "")
    win = open_tab(a.into, address) if a.into else open_window(address)
    wait_for(win, has("checkbox", a.mode), 20, "storefront")
    time.sleep(2)
    nodes, where = page(win)
    if "/town/orpington/strk" not in where:
        die("storefront tab is not in this window: " + where)
    press(win, "checkbox", a.mode)
    time.sleep(1)
    nodes, _ = page(win)
    if not has("button", "View basket")(nodes):
        press(win, "button", f"Add {TEST_ITEM}")
        wait_for(win, has("button", "View basket"), 10, "basket")
    press(win, "button", "View basket")
    wait_for(win, has("heading", "Your basket"), 10, "open basket")
    quantity = test_basket_quantity(win)
    for _ in range(abs(a.qty - quantity)):
        if quantity == a.qty:
            break
        adjustment = "Increase" if quantity < a.qty else "Decrease"
        press(win, "button", f"{adjustment} {TEST_ITEM} quantity")
        time.sleep(0.8)
        quantity = test_basket_quantity(win)
    if quantity != a.qty:
        die(f"{win}: expected {TEST_ITEM} × {a.qty} before checkout")
    press(win, "button", "Go to checkout")
    wait_for(win, has("button", "Continue to review"), 25, "checkout")
    if a.stop_at_checkout:  # S1a: act on the checkout page (e.g. Use my saved details) before the address step
        print("at-checkout", win)
        return
    if a.mode == "Delivery":
        nodes, _u = page(win)
        house = [n for n in nodes if n.get("role") == "textfield" and "house number" in (n.get("name") or "") and n.get("ref_id")]
        if len(house) != 1:
            die("house number field not found; set a delivery postcode on the storefront first")
        if not house[0].get("value"):
            ad("set-value", house[0]["ref_id"], a.house)
    review_and_pay(win, a.qty, a.review_only)


def review_and_pay(win, qty, review_only=False):
    """From the checkout page: require exactly TEST3100 × qty, review, require the test notice, simulate payment."""
    nodes, _ = page(win)
    # React renders `{qty} × {name}` as one node or as three ("2", "×", "TEST3100"); accept either.
    st = [text(n) for n in nodes if n.get("role") == "statictext"]
    order_lines = [t for t in st if re.match(r"^\d+\s*×\s+", t)]
    order_lines += [f"{st[i-1]} × {st[i+1]}" for i in range(1, len(st) - 1) if st[i] == "×" and re.fullmatch(r"\d+", st[i-1])]
    if order_lines != [f"{qty} × {TEST_ITEM}"]:
        die(f"{win}: checkout must show only {TEST_ITEM} × {qty} before review, found {order_lines}")
    press(win, "button", "Continue to review")
    nodes = wait_for(win, has("button", "Simulate payment"), 25, "Simulate payment")
    if not any(TEST_NOTICE in text(n) for n in nodes):
        die("the review page does not say this is a test order")
    if review_only:
        print("at-review", win)
        return
    press(win, "button", "Simulate payment")
    end = time.time() + 25
    while time.time() < end:
        where = url(snapshot(win))
        found = re.search(r"orders/([A-Z]{4}-[A-Z]{4}-\d+)", where)
        if found:
            print(found[1], win)
            return
        time.sleep(0.7)
    die("no order page; look up the order in the database before retrying")


def cmd_watch_page(a):
    focus(a.win)
    end, last = time.time() + a.seconds, None
    rx = re.compile(r"^\d:\d\d$|Time left|Checking with|accept|declin|cancel|releas|refund|Waiting for|Ready around|On its way|Delivered|Rider", re.I)
    while time.time() < end:
        nodes = snapshot(a.win)
        seen = [text(n) for n in nodes if n.get("role") in ("heading", "statictext")]
        keep = [t for t in dict.fromkeys(seen) if rx.search(t)]
        key = [re.sub(r"^\d:\d\d$", "m:ss", t) for t in keep]
        if key != last:
            print(time.strftime("%H:%M:%S"), keep, flush=True)
            last = key
        time.sleep(1)


def chat(win, bot):
    if bot not in BOTS:
        die(f"only {BOTS} may be driven")
    all_nodes = snapshot(win)
    areas = [n for n in all_nodes if n.get("role") == "webarea"]
    if len(areas) == 1:
        nodes, where = flat(areas[0]), url(all_nodes)
        if not where.rstrip("/").endswith("#@" + bot):
            die(f"{win} is not the {bot} chat: {where}")
    else:
        # The owner's Telegram split view (two accounts side by side, restored after a Chrome restart): the address bar
        # shows only the active pane, so pick the one pane whose chat header link names this bot. Never change the layout.
        # The split panes appear in tab order, and the split holds the owner's Telegram tabs only, so the n-th pane is
        # the n-th Telegram tab (titles are unreliable: unread counts and tab numbering change them).
        listing = subprocess.run(["osascript", "-e", 'tell application "Google Chrome" to get URL of tabs of windows'],
                                 capture_output=True, text=True).stdout
        urls = re.findall(r"https://web\.telegram\.org/[^,\s]*", listing)
        if len(urls) != len(areas):
            die(f"{win}: {len(areas)} panes but {len(urls)} Telegram tabs; cannot map panes to accounts")
        # CO_TG_ACCOUNT=2 picks the ?account=2 pane when both panes show the same bot (account 1 has no parameter).
        account = os.environ.get("CO_TG_ACCOUNT", "")
        panes = [flat(a) for a, u in zip(areas, urls) if u.rstrip("/").endswith("#@" + bot)
                 and (not account or (f"account={account}" in u if account != "1" else "account=" not in u))]
        if len(panes) != 1:
            die(f"{win}: {len(areas)} panes, {len(panes)} showing the {bot} chat")
        nodes = panes[0]
    links = [i for i, n in enumerate(nodes) if n.get("role") == "link" and text(n).startswith(BOTS)]
    start = links[-1] + 1 if links else 0
    return [n for n in nodes[start:] if n.get("role") in ("statictext", "button", "link", "textfield") and text(n)]


def cmd_tg_read(a):
    focus(a.win)
    for n in chat(a.win, a.bot)[-a.tail:]:
        print(n["role"], n.get("ref_id", ""), text(n)[:300])


def cmd_tg_tap(a):
    focus(a.win)
    end, hits = time.time() + a.wait, []
    while not hits and time.time() < end:  # job_t_order_alerts sends about 5 s after payment
        current, hits = None, []
        for n in chat(a.win, a.bot):
            if n["role"] != "button":
                found = ORDER_RE.search(text(n))
                current = found[0] if found else current
            elif current == a.order and n.get("ref_id") and re.search(a.label, text(n).strip()):
                hits.append(n)
        time.sleep(0 if hits else 1)
    if not hits:
        die(f"no button matching {a.label!r} under {a.order}")
    print("tapping:", text(hits[-1]))
    ad("click", hits[-1]["ref_id"])


def cmd_tg_buttons(a):
    """Token saving: list the chat's buttons with the order they belong to, instead of a full snapshot or tg-read."""
    focus(a.win)
    current = None
    for n in chat(a.win, a.bot):
        if n["role"] != "button":
            found = ORDER_RE.search(text(n))
            current = found[0] if found else current
            continue
        label = text(n).strip()
        if label in CHAT_CHROME or (a.order and current != a.order) or (a.match and not re.search(a.match, label)):
            continue
        print(f"{current or '-'} | {label[:100]}")


def cmd_buttons(a):
    """Token saving: the buttons (and links) of the single page in WIN, one line each."""
    focus(a.win)
    nodes, where = page(a.win)
    print("URL", where)
    for n in nodes:
        if n.get("role") in ("button", "link") and text(n) and (not a.match or re.search(a.match, text(n))):
            print(n["role"], text(n)[:100])


def _tabs(win=None):
    wins = [win] if win else windows()
    out = []
    for w in wins:
        found = ad("find", "--window-id", w, "--role", "radiobutton", check=False).get("matches") or []
        out += [(w, m) for m in found if m.get("path") and "tablist" in m["path"]]
    return out


def cmd_tabs(a):
    for w, m in _tabs(a.win):
        print(w, "*" if "selected" in (m.get("states") or []) else " ", m.get("name", "")[:80])


def cmd_tab_select(a):
    hits = [m for _, m in _tabs(a.win) if re.search(a.title, m.get("name") or "")]
    if len(hits) != 1:
        die(f"{len(hits)} tabs match {a.title!r}: {[m.get('name') for m in hits]}")
    ad("click", hits[0]["ref_id"])
    print("selected:", hits[0].get("name"))


# Telegram's own controls, never a bot button.
CHAT_CHROME = {"Cancel", "Send", "Send Voice Messages", "Close This View", "Close", "Search", "Red Heart"}


def cmd_tg_say(a):
    focus(a.win)
    box = [n for n in chat(a.win, a.bot) if n["role"] == "textfield" and n.get("ref_id")]
    if len(box) != 1:
        die(f"{len(box)} message boxes")
    ad("set-value", box[0]["ref_id"], a.text)
    time.sleep(1)
    send = [n for n in chat(a.win, a.bot) if n["role"] == "button" and text(n).strip() == "Send"]
    if len(send) != 1:
        die("no Send button; the text was not accepted")
    ad("click", send[0]["ref_id"])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("windows").set_defaults(fn=lambda a: print("\n".join(windows())))

    def add(name, fn, *positional):
        s = sub.add_parser(name)
        for arg in positional:
            s.add_argument(arg)
        s.set_defaults(fn=fn)
        return s

    add("open", cmd_open, "url").add_argument("--in", dest="into", metavar="WIN", help="open as a tab in this window")
    add("close", cmd_close, "win")
    add("dump", cmd_dump, "win").add_argument("--grep")
    add("click", lambda a: (focus(a.win), press(a.win, a.role, a.name)), "win", "role", "name")
    s = sub.add_parser("order")
    s.add_argument("mode", choices=("Collection", "Delivery"))
    s.add_argument("--qty", type=int, default=2)
    s.add_argument("--house", default="1")
    s.add_argument("--review-only", action="store_true", help="stop before payment; the order exists and is unpaid")
    s.add_argument("--via-wa", action="store_true", help="open the WhatsApp-attributed storefront (?via=wa)")
    s.add_argument("--in", dest="into", metavar="WIN", help="open the storefront as a tab in this window")
    s.add_argument("--stop-at-checkout", action="store_true", help="stop on the checkout page, before the address step")
    s.set_defaults(fn=cmd_order)
    s = sub.add_parser("resume", help="continue from a checkout page this run left open (after a STOP at checkout)")
    s.add_argument("win")
    s.add_argument("--qty", type=int, default=2)
    s.set_defaults(fn=lambda a: (focus(a.win), review_and_pay(a.win, a.qty)))
    s = sub.add_parser("watch-page")
    s.add_argument("win")
    s.add_argument("seconds", type=float)
    s.set_defaults(fn=cmd_watch_page)
    add("tg-read", cmd_tg_read, "win", "bot").add_argument("--tail", type=int, default=30)
    add("tg-tap", cmd_tg_tap, "win", "bot", "order", "label").add_argument("--wait", type=float, default=15)
    add("tg-say", cmd_tg_say, "win", "bot", "text")
    s = add("tg-buttons", cmd_tg_buttons, "win", "bot")
    s.add_argument("--order")
    s.add_argument("--match")
    add("buttons", cmd_buttons, "win").add_argument("--match")
    s = sub.add_parser("tabs")
    s.add_argument("win", nargs="?")
    s.set_defaults(fn=cmd_tabs)
    add("tab-select", cmd_tab_select, "win", "title")
    add("tg-tab", cmd_tg_tab, "bot").add_argument("--account", type=int, default=1)
    add("wa-tab", cmd_wa_tab)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
