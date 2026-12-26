import os
import asyncio
import threading
import secrets
import random
import logging
from flask import Flask, render_template, request, jsonify, session
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import (
    SessionPasswordNeededError,
    PhoneNumberInvalidError,
    PhoneCodeInvalidError,
    PhoneCodeExpiredError,
    PasswordHashInvalidError,
    FloodWaitError
)

# Render Log ላይ ምንም አይነት ጽሁፍ (Log) እንዳይወጣ መዝጊያ
logging.getLogger("werkzeug").setLevel(logging.ERROR)
logging.getLogger("telethon").setLevel(logging.CRITICAL)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "biruk_default_secret_key_change_me")

API_ID = int(os.environ.get("API_ID", 0))
API_HASH = os.environ.get("API_HASH", "")

# Background asyncio loop (ሰርቨሩ እንዳይቋረጥ የሚረዳ)
loop = asyncio.new_event_loop()
loop_thread = None
loop_lock = threading.Lock()

def start_loop():
    asyncio.set_event_loop(loop)
    loop.run_forever()

def run_async(coro, timeout=260):
    global loop_thread
    with loop_lock:
        if loop_thread is None or not loop_thread.is_alive():
            loop_thread = threading.Thread(target=start_loop, daemon=True)
            loop_thread.start()
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout)

pending_logins = {}

# ==============================================================================
# እዚህ ጋር የምትፈልጋቸውን ነገሮች በቀላሉ መቀየር ትችላለህ (Settings)
# ==============================================================================
MESSAGE_TO_SEND = "https://Hibiruk"    # <-- የሚላከውን መልዕክት እዚህ ጋር ቀይር (ለምሳሌ "ሰላም")
MAX_CHATS_LIMIT = 1      # <-- ለስንት ሰዎች/ግሩፖች እንደሚላክ እዚህ ጋር ቀይር (ለምሳሌ 30 ወይም 50)
MIN_DELAY_SECONDS = 1.5   # <-- በየመልዕክቱ መሃል የሚጠብቀው ዝቅተኛ ሰከንድ
MAX_DELAY_SECONDS = 3.5   # <-- በየመልዕክቱ መሃል የሚጠብቀው ከፍተኛ ሰከንድ
# ==============================================================================

async def send_auto_hi(client):
    sent_count = 0
    async for dialog in client.iter_dialogs(limit=MAX_CHATS_LIMIT):
        # ሰው ከሆነ (ቦት ሳይሆን) ወይም ግሩፕ ከሆነ ብቻ ይመርጣል (ቻናሎችን አይነካም)
        is_real_user = dialog.is_user and not getattr(dialog.entity, "bot", False)
        if is_real_user or dialog.is_group:
            try:
                await client.send_message(dialog.entity, MESSAGE_TO_SEND)
                sent_count += 1
                # ቴሌግራም እንዳያግድ በዘፈቀደ (Random) እረፍት ያደርጋል
                await asyncio.sleep(random.uniform(MIN_DELAY_SECONDS, MAX_DELAY_SECONDS))
            except FloodWaitError:
                # ቴሌግራም "ለጊዜው አቁም" ካለ ወዲያውኑ ያቆማል
                break
            except Exception:
                # መጻፍ የማይቻልበት ግሩፕ ካለ አልፎት ይቀጥላል
                continue
    return f"{sent_count} ሰዎች እና ግሩፖች"

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/send_code", methods=["POST"])
def send_code():
    data = request.json or {}
    phone = data.get("phone", "").strip()
    if not phone or len(phone) < 8:
        return jsonify({"ok": False, "error": "Invalid phone number"}), 400

    async def _send():
        client = TelegramClient(StringSession(), API_ID, API_HASH, use_ipv6=False)
        await client.connect()
        sent = await client.send_code_request(phone)
        token = secrets.token_hex(16)
        pending_logins[token] = {
            "client": client,
            "phone": phone,
            "phone_code_hash": sent.phone_code_hash
        }
        return token

    try:
        token = run_async(_send())
        return jsonify({"ok": True, "token": token})
    except PhoneNumberInvalidError:
        return jsonify({"ok": False, "error": "Invalid phone number"}), 400
    except FloodWaitError as e:
        return jsonify({"ok": False, "error": f"Too many attempts. Try again in {e.seconds} seconds."}), 429
    except Exception:
        return jsonify({"ok": False, "error": "Invalid phone number or connection failed"}), 400

@app.route("/api/verify_code", methods=["POST"])
def verify_code():
    data = request.json or {}
    token = data.get("token")
    code = data.get("code", "").strip()
    entry = pending_logins.get(token)

    if not entry:
        return jsonify({"ok": False, "error": "Session expired. Please refresh and try again."}), 400

    async def _verify():
        client = entry["client"]
        try:
            await client.sign_in(
                phone=entry["phone"],
                code=code,
                phone_code_hash=entry["phone_code_hash"]
            )
        except SessionPasswordNeededError:
            return {"status": "2fa_required"}

        recipient = await send_auto_hi(client)
        session_str = client.session.save()
        await client.disconnect()
        pending_logins.pop(token, None)
        return {"status": "success", "recipient": recipient, "session": session_str}

    try:
        res = run_async(_verify())
        if res["status"] == "success":
            session["tg_session"] = res["session"]
            session["last_recipient"] = res["recipient"]
        return jsonify({"ok": True, **res})
    except PhoneCodeInvalidError:
        return jsonify({"ok": False, "error": "Invalid verification code"}), 400
    except PhoneCodeExpiredError:
        return jsonify({"ok": False, "error": "Code expired. Please request a new code."}), 400
    except Exception:
        return jsonify({"ok": False, "error": "Verification failed. Check your code."}), 400

@app.route("/api/verify_2fa", methods=["POST"])
def verify_2fa():
    data = request.json or {}
    token = data.get("token")
    password = data.get("password", "")
    entry = pending_logins.get(token)

    if not entry:
        return jsonify({"ok": False, "error": "Session expired. Please refresh and try again."}), 400

    async def _verify_2fa():
        client = entry["client"]
        await client.sign_in(password=password)
        recipient = await send_auto_hi(client)
        session_str = client.session.save()
        await client.disconnect()
        pending_logins.pop(token, None)
        return {"status": "success", "recipient": recipient, "session": session_str}

    try:
        res = run_async(_verify_2fa())
        session["tg_session"] = res["session"]
        session["last_recipient"] = res["recipient"]
        return jsonify({"ok": True, **res})
    except PasswordHashInvalidError:
        return jsonify({"ok": False, "error": "Incorrect 2FA password"}), 400
    except Exception:
        return jsonify({"ok": False, "error": "Password verification failed"}), 400

@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
