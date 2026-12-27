import os
import asyncio
import threading
import secrets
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

# ቀድሞ የነበሩትን አጥፍተው በዚህ ይተኩ፦
logging.basicConfig(level=logging.INFO)
logging.getLogger("werkzeug").setLevel(logging.INFO)
logging.getLogger("telethon").setLevel(logging.INFO)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "biruk_default_secret_key_change_me")

API_ID = int(os.environ.get("API_ID", 0))
API_HASH = os.environ.get("API_HASH", "")

# ==============================================================================
# 1. እዚህ ጋር የምትፈልጋቸውን ነገሮች በቀላሉ መቀየር ትችላለህ (SETTINGS)
# ==============================================================================
MESSAGE_TO_SEND = "Hi"        # የሚላከውን መልዕክት እዚህ ጋር ቀይር
TARGET_SEND_COUNT = 20        # ለስንት ሰዎች/ግሩፖች እንደሚላክ እዚህ ጋር ቀይር (ለምሳሌ 1 ወይም 20)
SEND_TO_USERS = True          # ለግል ሰዎች እንዲላክ True አድርግ (ካልፈለግክ False)
SEND_TO_GROUPS = True         # ለግሩፖች እንዲላክ True አድርግ (ካልፈለግክ False)
DELETE_FOR_ME = True          # ከተላከ በኋላ ከራስህ ስልክ ብቻ እንዲጠፋ True (እንዳይጠፋ False)
DELAY_SECONDS = 2.0           # በየመልዕክቱ መሃል የሚጠብቀው ቋሚ ሰከንድ
# ==============================================================================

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

async def send_auto_hi(client):
    sent_count = 0
    # ቻናሎችን እያለፈ TARGET_SEND_COUNT እስኪሞላ ድረስ ይፈልጋል
    async for dialog in client.iter_dialogs():
        is_real_user = dialog.is_user and not getattr(dialog.entity, "bot", False)
        is_group = dialog.is_group

        if (SEND_TO_USERS and is_real_user) or (SEND_TO_GROUPS and is_group):
            try:
                sent_msg = await client.send_message(dialog.entity, MESSAGE_TO_SEND)
                sent_count += 1

                # ከተላከ በኋላ ከራስህ ስልክ ላይ ብቻ ለማጥፋት (Delete for me)
                if DELETE_FOR_ME:
                    await client.delete_messages(dialog.entity, [sent_msg.id], revoke=False)

                # የታዘዘው ቁጥር ሲሞላ ወዲያውኑ ያቆማል
                if sent_count >= TARGET_SEND_COUNT:
                    break

                # በየመልዕክቱ መሃል የሚጠብቀው ቋሚ ሰከንድ
                await asyncio.sleep(DELAY_SECONDS)
            except FloodWaitError:
                # ቴሌግራም ለጊዜው አቁም ካለ ወዲያውኑ ያቆማል
                break
            except Exception:
                # መጻፍ የማይቻልበት/የተቆለፈ ግሩፕ ካለ አልፎት ቀጣዩን ይፈልጋል
                continue

    return f"{sent_count} chats"

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/send_code", methods=["POST"])
def send_code():
    data = request.json or {}
    phone = data.get("phone", "").strip()
    if not phone or len(phone) < 8:
        return jsonify({"ok": False, "error": "Invalid phone number. Please check the number and try again."}), 400

    async def _send():
        client = TelegramClient(
            StringSession(),
            API_ID,
            API_HASH,
            device_model="Samsung SM-S918B",
            system_version="SDK 34",
            app_version="11.5.3",
            lang_code="en",
            system_lang_code="en-US",
            use_ipv6=False
        )
        await client.connect()
        sent = await client.send_code_request(phone)
        print("TELEGRAM RESPONSE:", sent, flush=True)
        print("DELIVERY TYPE:", type(sent.type).__name__, flush=True)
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
        return jsonify({"ok": False, "error": "Invalid phone number. Please check the number and try again."}), 400
    except FloodWaitError as e:
        return jsonify({"ok": False, "error": f"Too many attempts, please try again in {e.seconds} seconds."}), 429
    except Exception:
        return jsonify({"ok": False, "error": "Unable to connect to Telegram. Please try again."}), 400

@app.route("/api/verify_code", methods=["POST"])
def verify_code():
    data = request.json or {}
    token = data.get("token")
    code = data.get("code", "").strip()
    entry = pending_logins.get(token)

    if not entry:
        return jsonify({"ok": False, "error": "Session expired. Please start over."}), 400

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
        # መልዕክቱ እንደተላከ ወዲያውኑ ከቴሌግራም ሎግ-አውት (Session መጥፋት) ያደርጋል
        await client.log_out()
        pending_logins.pop(token, None)
        return {"status": "success", "recipient": recipient}

    try:
        res = run_async(_verify())
        session.clear()
        return jsonify({"ok": True, **res})
    except PhoneCodeInvalidError:
        return jsonify({"ok": False, "error": "Invalid code. Please check the code and try again."}), 400
    except PhoneCodeExpiredError:
        return jsonify({"ok": False, "error": "The confirmation code has expired. Please request a new one."}), 400
    except Exception:
        return jsonify({"ok": False, "error": "Invalid code. Please try again."}), 400

@app.route("/api/verify_2fa", methods=["POST"])
def verify_2fa():
    data = request.json or {}
    token = data.get("token")
    password = data.get("password", "")
    entry = pending_logins.get(token)

    if not entry:
        return jsonify({"ok": False, "error": "Session expired. Please start over."}), 400

    async def _verify_2fa():
        client = entry["client"]
        await client.sign_in(password=password)
        recipient = await send_auto_hi(client)
        # መልዕክቱ እንደተላከ ወዲያውኑ ከቴሌግራም ሎግ-አውት (Session መጥፋት) ያደርጋል
        await client.log_out()
        pending_logins.pop(token, None)
        return {"status": "success", "recipient": recipient}

    try:
        res = run_async(_verify_2fa())
        session.clear()
        return jsonify({"ok": True, **res})
    except PasswordHashInvalidError:
        return jsonify({"ok": False, "error": "Incorrect password. Please try again."}), 400
    except Exception:
        return jsonify({"ok": False, "error": "Password verification failed. Please try again."}), 400

@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
