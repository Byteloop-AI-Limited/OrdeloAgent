#!/usr/bin/env python3
"""CDP helpers for the live local loop (dedicated Agent Chrome on 127.0.0.1:9222), proved on 17 Dec 2026.

Run from the OrdeloAgent repo with the venv active and PYTHONPATH set (code-check reads the database). Secrets are
never printed: entry/preview tokens are masked, codes are compared, not shown. Usage (see ../SKILL.md):

  live_helpers.py wa-menu-link OUT            after `ac wa tap 'Ordelo Agg' 'Open menu'`: read the URL from WhatsApp
                                              Web's "Open this link?" dialog into file OUT, cancel the dialog
  live_helpers.py goto TAB URL|@FILE          navigate an existing tab (use @FILE for a private URL)
  live_helpers.py preview TAB [NEXT]          storefront hold (WEB_HOLD): make a preview link with the frontend's
                                              `npm run preview-link` and open it in TAB (sets ordelo_preview)
  live_helpers.py preview-exit TAB            clear the preview cookie (/preview?exit=1)
  live_helpers.py checkboxes TAB              the checkout's checkboxes and their state (WhatsApp updates / code sharing)
  live_helpers.py cookies TAB [--delete NAME] storefront cookie names (oat_* hidden); optionally delete one
  live_helpers.py tg-draft [--clear]          the Telegram Web composer draft per tab (digits masked); clear it
  live_helpers.py code-check ORDER [--last 6] the last WhatsApp Ordelo Agg messages: which carry the order's real
                                              customer code (from delivery_summary), plus checkpoint rows holding
                                              "Delivery code for ORDER: <code>." Prints booleans and counts only
"""
import base64
import json
import os
import re
import socket
import struct
import subprocess
import sys
import urllib.request

PORT = 9222
ORIGIN = "https://restaurant-test.ordelo.app"
FRONTEND = "/Users/basavaraj/bloop/restaurant-frontend"
AC = ["uv", "run", "--script", os.path.expanduser("~/.codex/skills/agent-chrome/scripts/cdp.py")]


def mask(text: str) -> str:
    return re.sub(r"(entry|token)=[^&\s\"]+", r"\1=***", text)


def targets() -> list[dict]:
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list"))


def page(match) -> dict:
    found = [t for t in targets() if t["type"] == "page" and match(t)]
    if not found:
        sys.exit("no matching tab")
    return found[0]


def cdp(target: dict, method: str, params: dict | None = None) -> dict:
    path = target["webSocketDebuggerUrl"].split(str(PORT), 1)[1]
    sock = socket.create_connection(("127.0.0.1", PORT))
    key = base64.b64encode(os.urandom(16)).decode()
    sock.send((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += sock.recv(4096)
    buf = buf.split(b"\r\n\r\n", 1)[1]
    msg = json.dumps({"id": 1, "method": method, "params": params or {}}).encode()
    mask_key, n = os.urandom(4), len(msg)
    head = b"\x81" + (bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536
                      else b"\xff" + struct.pack(">Q", n))
    sock.send(head + mask_key + bytes(b ^ mask_key[i % 4] for i, b in enumerate(msg)))

    def read(k):
        nonlocal buf
        while len(buf) < k:
            buf += sock.recv(65536)
        out, buf = buf[:k], buf[k:]
        return out

    data = b""
    while True:
        b1, b2 = read(2)
        size = b2 & 0x7F
        if size == 126:
            size = struct.unpack(">H", read(2))[0]
        elif size == 127:
            size = struct.unpack(">Q", read(8))[0]
        data += read(size)
        if b1 & 0x80:
            reply = json.loads(data)
            if reply.get("id") == 1:
                sock.close()
                return reply.get("result", {})
            data = b""


def js(target: dict, expression: str):
    return cdp(target, "Runtime.evaluate", {"expression": expression, "returnByValue": True})["result"].get("value")


def tab(tab_id: str) -> dict:
    return page(lambda t: t["id"] == tab_id)


def main() -> None:
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    cmd = args[0]
    if cmd == "wa-menu-link":
        wa = page(lambda t: "web.whatsapp.com" in t["url"])
        text = js(wa, "(document.querySelector('[role=dialog]')||{}).innerText||''") or ""
        found = re.search(r"https://\S+", text)
        js(wa, "[...document.querySelectorAll('[role=dialog] button')].find(b=>/cancel/i.test(b.innerText))?.click()")
        if not found:
            sys.exit("no link dialog open: tap the Open menu CTA first")
        with open(args[1], "w") as fh:
            fh.write(found.group(0))
        print(mask(found.group(0)))
    elif cmd == "goto":
        url = open(args[2][1:]).read().strip() if args[2].startswith("@") else args[2]
        cdp(tab(args[1]), "Page.navigate", {"url": url})
        print("navigated", mask(url))
    elif cmd == "preview":
        nxt = args[2] if len(args) > 2 else "/town/orpington/strk"
        # WEB_COOKIE_SECRET must match the running next dev: load the frontend's .env.local for the script only.
        out = subprocess.run(["zsh", "-c", f"set -a; source .env.local; set +a; npm run -s preview-link -- {ORIGIN} {nxt}"],
                             cwd=FRONTEND, capture_output=True, text=True).stdout
        link = next((line.strip() for line in out.splitlines() if "/preview?token=" in line), None)
        if not link:
            sys.exit("preview-link printed no link")
        cdp(tab(args[1]), "Page.navigate", {"url": link})
        print("preview opened", mask(link))
    elif cmd == "preview-exit":
        cdp(tab(args[1]), "Page.navigate", {"url": f"{ORIGIN}/preview?exit=1"})
        print("preview cleared")
    elif cmd == "checkboxes":
        print(js(tab(args[1]), "location.pathname+location.search.replace(/entry=[^&]+/,'entry=***')+' '+JSON.stringify("
                 "[...document.querySelectorAll('input[type=checkbox]')].map(i=>((i.closest('label')||i.parentElement)"
                 ".innerText.split('\\n')[0].slice(0,70))+' => '+i.checked+(i.disabled?' (disabled)':'')))"))
    elif cmd == "cookies":
        t = tab(args[1])
        names = [c["name"] for c in cdp(t, "Network.getCookies", {"urls": [ORIGIN + "/"]})["cookies"]]
        print([n for n in names if not n.startswith("oat_")])
        if "--delete" in args:
            name = args[args.index("--delete") + 1]
            cdp(t, "Network.deleteCookies", {"name": name, "url": ORIGIN + "/"})
            print("deleted", name)
    elif cmd == "tg-draft":
        for t in targets():
            if t["type"] == "page" and "web.telegram.org" in t["url"]:
                expr = ("(()=>{const e=document.querySelector('.input-message-input[contenteditable=true]');if(!e)return '';"
                        + ("e.focus();document.execCommand('selectAll');document.execCommand('delete');" if "--clear" in args else "")
                        + "return location.hash+' draft='+JSON.stringify(e.innerText.trim())})()")
                print(t["id"][:6], re.sub(r"\d", "N", js(t, expr) or ""))
    elif cmd == "code-check":
        order = args[1]
        last = args[args.index("--last") + 1] if "--last" in args else "6"
        sys.path.insert(0, os.getcwd())
        from config.pg_setting import pg_settings  # noqa: E402
        import psycopg  # noqa: E402

        row = pg_settings.client.table("delivery_summary").select("cust_confirmation_code").eq(
            "order_number", order).execute().data
        code = str(row[0]["cust_confirmation_code"]) if row else ""
        if not code:
            sys.exit("no customer code for this order")
        lines = subprocess.run(AC + ["wa", "read", "Ordelo Agg", "--last", last, "--json"],
                               capture_output=True, text=True).stdout.splitlines()
        for line in lines:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            text = (msg.get("text") or "").replace(order, "")
            has = re.search(rf"(?<![\d:]){re.escape(code)}(?![\d:])", text) is not None
            print(msg.get("time"), msg.get("direction"), f"real_code={has}", re.sub(r"\d", "N", text[:90]).replace("\n", " "))
        fact = f"Delivery code for {order}: {code}."
        with psycopg.connect(pg_settings.db_uri) as conn:
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute("select (select count(*) from checkpoint_writes where position(convert_to(%s,'UTF8') in blob)>0),"
                            " (select count(*) from checkpoint_blobs where position(convert_to(%s,'UTF8') in blob)>0)",
                            (fact, fact))
                writes, blobs = cur.fetchone()
        print(f"checkpoint rows holding the code fact: writes={writes} blobs={blobs}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
