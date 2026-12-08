#!/usr/bin/env python3
"""Read, or type into, ONE named chat in the owner's existing WhatsApp Web tab through agent-desktop (headless).

Standard library only. Finds the Chrome window whose tab strip has a `WhatsApp` tab, brings that tab to the front,
checks the OPEN chat is the named one (its message box is "Type a message to NAME"), acts, then reselects the tab
that was active before. It never opens, searches or scrolls the chat list: open the chat by hand once, or ask the owner.
Phone numbers, ORDELO-INV invitation tokens, codes and /o/ order links are masked in everything printed. Usage (see ../SKILL.md):

  wa_chat.py read "CHAT NAME" [--tail 14]
  wa_chat.py say  "CHAT NAME" TEXT [--wait 10]          type TEXT, confirm it is in the box, press Send, then read
  wa_chat.py send-invite "CHAT NAME" [--wait 10]        press Send once on a prefilled ORDELO-INV message, then read
  wa_chat.py send-prefill "CHAT NAME" [--wait 10]       same, for any prefilled ORDELO-INV or ORDELO-ME (saved details) message
  (any command) --win WIN                               use this window when more than one has a WhatsApp tab

`say` refuses the Ordelo alert chat (ByteLoop Ai): that chat is read-only.
"""
import argparse
import json
import re
import subprocess
import sys
import time

READ_ONLY = {"ByteLoop Ai"}


def die(message):
    print("STOP:", message)
    sys.exit(1)


def ad(*args):
    run = subprocess.run(["agent-desktop", *args], capture_output=True, text=True)
    try:
        body = json.loads(run.stdout)
    except ValueError:
        die(f"agent-desktop {args[0]}: {run.stdout[:200]} {run.stderr[:200]}")
    if not body.get("ok"):
        die(f"agent-desktop {args[0]}: {json.dumps(body.get('error'))[:300]}")
    return body.get("data") or {}


def nodes(win, depth=50):
    out = []

    def walk(n):
        out.append(n)
        for c in n.get("children", []):
            walk(c)

    walk(ad("snapshot", "--window-id", win, "--max-depth", str(depth))["tree"])
    return out


def tabs(win):
    return [n for n in nodes(win, 12) if n.get("role") == "radiobutton"]


def is_web_tab(t):
    # "WhatsApp", "(6) WhatsApp - High memory usage", "2. WhatsApp"; not the "Share on WhatsApp" landing page.
    return bool(re.match(r"^(\d+\.\s*)?(\(\d+\)\s*)?WhatsApp\b", t.get("name") or ""))


def find_window(win=None):
    if win:  # the order page's link opens WhatsApp Web in a new tab of the run's own window
        # Only the named window is probed: another Chrome window may not be exposed through accessibility.
        if not any(is_web_tab(t) for t in tabs(win)):
            die(f"{win} has no WhatsApp tab")
        return win
    found = [w["id"] for w in ad("list-windows", "--app", "Google Chrome")
             if any(is_web_tab(t) for t in tabs(w["id"]))]
    if len(found) != 1:
        die(f"expected one Chrome window with a WhatsApp tab, found {len(found)}; pass --win")
    return found[0]


def select(win, match):
    hit = [t["ref_id"] for t in tabs(win) if match(t)]
    if len(hit) != 1:
        die("tab not found")
    ad("click", hit[0])
    time.sleep(3)


def mask(s):
    s = re.sub(r"ORDELO-(INV|ME)-[A-Za-z0-9_-]+", r"ORDELO-\1-<redacted>", s)
    s = re.sub(r"(code (?:for \S+ )?is )\d{1,8}", r"\1<code>", s)  # S1a, S3 and delivery handover codes
    s = re.sub(r"/o/[A-Za-z0-9_-]+", "/o/<redacted>", s)  # chat-issued private order-page links
    return re.sub(r"\+?\d[\d \-]{7,}\d", "<num>", s)


def box(ns, chat):
    hit = [n for n in ns if n.get("role") == "textfield" and n.get("name") == f"Type a message to {chat}"]
    if len(hit) != 1:
        die(f"the open chat is not '{chat}'; open it by hand first")
    return hit[0]


def read(win, chat, tail):
    ns = nodes(win)
    box(ns, chat)
    texts = [(n.get("name") or n.get("value") or "").replace("\n", " ") for n in ns
             if n.get("role") == "statictext" and (n.get("name") or n.get("value"))]
    end = texts.index("Contact info") if "Contact info" in texts else len(texts)
    for s in texts[max(0, end - tail):end]:
        print(mask(s)[:220])


def _squash(s):
    return " ".join((s or "").split())


def sent_already(ns, text, last=6):
    """The text is among the chat's last few messages (above the "Contact info" footer)."""
    texts = [_squash(n.get("name") or n.get("value")) for n in ns
             if n.get("role") == "statictext" and (n.get("name") or n.get("value"))]
    end = texts.index("Contact info") if "Contact info" in texts else len(texts)
    return _squash(text) in texts[max(0, end - last):end]


def say(win, chat, text):
    # Chromium's contenteditable box ignores synthetic typing; --headed types real keystrokes. Live (7 Dec 2026) the
    # headed type can submit the message itself (the trailing Enter), so the box may already be empty afterwards.
    ad("type", "--headed", box(nodes(win), chat)["ref_id"], text)
    for _ in range(4):
        time.sleep(1)
        ns = nodes(win)
        boxes = [n for n in ns if n.get("role") == "textfield" and n.get("name") == f"Type a message to {chat}"]
        value = _squash(boxes[0].get("value")) if len(boxes) == 1 else ""
        if value == _squash(text):
            send = [n["ref_id"] for n in ns if n.get("role") == "button" and n.get("name") == "Send"]
            if len(send) != 1:
                die("the text is in the box but there is no single Send button; nothing was sent")
            ad("click", send[0])
            return
        if not value and sent_already(ns, text):
            print("(sent while typing)")
            return
        if value and not _squash(text).startswith(value):  # a prefix may still be arriving
            die("the box holds other text; nothing was sent")
    die("the text is neither in the box nor among the last messages; check the chat by hand before retrying")


def send_invite(win, chat):
    ns = nodes(win)
    # The order page prefills "Get Ordelo updates ORDELO-INV-<token>", so look for the token anywhere in the box.
    if not re.search(r"(?:^|\s)ORDELO-(?:INV|ME)-[A-Za-z0-9_-]{43}", box(ns, chat).get("value") or ""):
        die("the box does not hold a prefilled ORDELO-INV message; open the tracking page's WhatsApp link first")
    send = [n["ref_id"] for n in ns if n.get("role") == "button" and n.get("name") == "Send"]
    if len(send) != 1:
        die("no Send button")
    ad("click", send[0])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=("read", "say", "send-invite", "send-prefill"))
    p.add_argument("chat")
    p.add_argument("text", nargs="?")
    p.add_argument("--tail", type=int, default=14)
    p.add_argument("--wait", type=float, default=10)
    p.add_argument("--win", help="the Chrome window to use when more than one has a WhatsApp tab")
    a = p.parse_args()
    if (a.cmd == "say") != bool(a.text):
        die("say needs TEXT; read takes none")
    if a.cmd != "read" and a.chat in READ_ONLY:
        die(f"'{a.chat}' is read-only")
    win = find_window(a.win)
    before = [t.get("name") for t in tabs(win) if "selected" in (t.get("states") or [])]
    select(win, is_web_tab)
    try:
        if a.cmd != "read":
            say(win, a.chat, a.text) if a.cmd == "say" else send_invite(win, a.chat)  # send-prefill = send-invite
            time.sleep(a.wait)
        read(win, a.chat, a.tail)
    finally:
        if before and "WhatsApp" not in before[0]:
            select(win, lambda t: t.get("name") == before[0])


if __name__ == "__main__":
    main()
