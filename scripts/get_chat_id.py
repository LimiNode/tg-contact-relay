"""Print chat/user/topic IDs from Telegram updates without printing the token."""
from __future__ import annotations

import json
import os
import urllib.request


token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
if not token:
    raise SystemExit("Set TELEGRAM_BOT_TOKEN in the local environment")

url = f"https://api.telegram.org/bot{token}/getUpdates"
with urllib.request.urlopen(url, timeout=15) as response:
    payload = json.load(response)
if not payload.get("ok"):
    raise SystemExit("Telegram getUpdates failed")

for update in payload.get("result", []):
    message = update.get("message") or update.get("channel_post") or {}
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    print(json.dumps({
        "update_id": update.get("update_id"),
        "chat_id": chat.get("id"),
        "chat_type": chat.get("type"),
        "user_id": sender.get("id"),
        "message_thread_id": message.get("message_thread_id"),
        "text": message.get("text", "")[:80],
    }, ensure_ascii=False))
