# Agent Desktop fallback

Use this for a run when Agent Chrome is down. Record the fallback in the run report. Use the owner's 10hith Chrome profile and keep the existing WhatsApp Web tab and Telegram split view. Agent Desktop needs Accessibility permission. Ask the owner if permission is missing.

```zsh
SK=.claude/skills/verify-test-order-local-setup/scripts
co() { python "$SK/chrome_order.py" "$@"; }
wa() { python "$SK/wa_chat.py" "$@"; }
agent-desktop permissions
co tg-tab OrdeloRestaurantBot
co tg-tab ByteloopRidersBot --account 2
co wa-tab
```

The `tg-tab` command selects an existing bot tab in the requested account. In split view, click the desired bot's chat-list entry in the correct pane if the helper cannot re-point it. Use `CO_TG_ACCOUNT=1` for kitchen and `CO_TG_ACCOUNT=2` for rider if the panes show the same bot. Confirm the account and order before pressing a button.

| Step | Fallback command |
| --- | --- |
| Checkout | `co order Delivery --qty 2` or `co order Collection --qty 2`; add `--review-only` to stop before payment |
| Track | `co watch-page WIN 60` or `co dump WIN --grep REGEX` |
| Telegram | `co tg-buttons WIN BOT --order "$O"`, `co tg-tap WIN BOT "$O" 'Accept$'`, `co tg-read WIN BOT --tail 12`, `co tg-say WIN BOT TEXT` |
| WhatsApp | `wa read 'Ordelo Agg' --since TEXT`, `wa say 'Ordelo Agg' TEXT`, or `wa say-many 'Ordelo Agg' TEXT1 TEXT2 --gap 30` |
| WhatsApp handoff | `co wa-tab` moves a `wa.me` or `api.whatsapp.com/send` prefill into the one WhatsApp tab. Use `wa send-invite 'Ordelo Agg'` for an invitation. |
| Close | `co close WIN` for the storefront and tracking windows opened for the run |

Use `co buttons` or `co tg-buttons` for a specific page or chat, and `co tabs` / `co tab-select` to verify the tab. Use command-scoped output and avoid whole-window dumps. A stale press requires a fresh read and a database check before retrying. Keep ByteLoop Ai read-only.
