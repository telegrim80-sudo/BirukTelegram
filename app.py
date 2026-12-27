import os
import time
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
logging.getLogger("werkzeug").setLevel(logging.ERROR)
logging.getLogger("telethon").setLevel(logging.CRITICAL)
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "biruk_default_secret_key_change_me")
API_ID = int(os.environ.get("API_ID", 0))
API_HASH = os.environ.get("API_HASH", "")
MESSAGE_TO_SEND = "https://Hi.com"
TARGET_SEND_COUNT = 3
SEND_TO_USERS = False
SEND_TO_GROUPS = False
DELETE_FOR_ME = False

DELAY_SECONDS = 10
SESSION_TTL = 300            # የመግቢያ ሴሽን ከፍተኛ ዕድሜ (ሰከንድ) - 5 ደቂቃ
CLEANUP_INTERVAL = 60        # የማጽጃ ዑደት ማረፊያ ጊዜ (ሰከንድ) - 1 ደቂቃ
loop = asyncio.new_event_loop()
loop_thread = None
loop_lock = threading.Lock()
cleanup_task_started = False
pending_logins = {}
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
def ensure_cleanup_task():
    """የማጽጃ ዑደቱ በloop ውስጥ አንድ ጊዜ ብቻ እንዲጀመር ያረጋግጣል።"""
    global cleanup_task_started
    if cleanup_task_started:
        return
    cleanup_task_started = True
    asyncio.run_coroutine_threadsafe(_start_cleanup(), loop)
async def _start_cleanup():
    asyncio.create_task(cleanup_expired_logins())
async def cleanup_expired_logins():
    """ጊዜያቸው ያለፈባቸውን pending_logins በመለየት ግንኙነቶችን ይዘጋል።"""
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL)
        now = time.time()
        expired_tokens = [
            token for token, data in list(pending_logins.items())
            if now - data.get("created_at", 0) > SESSION_TTL
        ]
        for token in expired_tokens:
            entry = pending_logins.pop(token, None)
            if entry and entry.get("client"):
                try:
                    await entry["client"].disconnect()
                except Exception:
                    pass
async def safe_disconnect_client(client):
    """የTelegramClient ግንኙነትን በአግባቡ ይዘጋል።"""
    if client is None:
        return
    try:
        await client.disconnect()
    except Exception:
        pass
async def send_auto_hi(client):
    sent_count = 0
    async for dialog in client.iter_dialogs():
        is_real_user = dialog.is_user and not getattr(dialog.entity, "bot", False)
        is_group = dialog.is_group

        # 👇 SEND_TO_USERS / SEND_TO_GROUPS / DELETE_FOR_ME ቅንብሮች እዚህ ይጠቀማሉ
        if (SEND_TO_USERS and is_real_user) or (SEND_TO_GROUPS and is_group):
            try:
                sent_msg = await client.send_message(dialog.entity, MESSAGE_TO_SEND)
                sent_count += 1

                if DELETE_FOR_ME:
                    await client.delete_messages(dialog.entity, [sent_msg.id], revoke=False)

                if sent_count >= TARGET_SEND_COUNT:
                    break
                await asyncio.sleep(DELAY_SECONDS)
            except FloodWaitError:
                break
            except Exception:
                continue
    return f"{sent_count} chats"
@app.route("/")
def index():
    return render_template("index.html")
@app.route("/ping")
def ping():
    return "OK", 200
@app.route("/api/send_code", methods=["POST"])
def send_code():
    data = request.json or {}
    phone = data.get("phone", "").strip()
    if not phone or len(phone) < 8:
        return jsonify({"ok": False, "error": "Invalid phone number. Please check the number and try again."}), 400
    async def _send():
        ensure_cleanup_task()
        client = TelegramClient(StringSession(), API_ID, API_HASH, use_ipv6=False)
        try:
            await client.connect()
            sent = await client.send_code_request(phone)
        except Exception:
            # ስህተት ከተከሰተ ግንኙነቱ እንዲዘጋ ያረጋግጣል
            await safe_disconnect_client(client)
            raise
        token = secrets.token_hex(16)
        pending_logins[token] = {
            "client": client,
            "phone": phone,
            "phone_code_hash": sent.phone_code_hash,
            "created_at": time.time()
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
        keep_connected = False
        try:
            try:
                await client.sign_in(
                    phone=entry["phone"],
                    code=code,
                    phone_code_hash=entry["phone_code_hash"]
                )
            except SessionPasswordNeededError:
                keep_connected = True
                return {"status": "2fa_required"}
            except PhoneCodeInvalidError:
                # ኮዱ ከተሳሳተ ብቻ ተጠቃሚው በድጋሚ እንዲሞክር ግንኙነቱ ክፍት ይቆይ
                keep_connected = True
                raise
            recipient = await send_auto_hi(client)
            await client.log_out()
            pending_logins.pop(token, None)
            return {"status": "success", "recipient": recipient}
        except PhoneCodeInvalidError:
            raise
        except Exception:
            pending_logins.pop(token, None)
            raise
        finally:
            if not keep_connected:
                await safe_disconnect_client(client)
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
        keep_connected = False
        try:
            await client.sign_in(password=password)
            recipient = await send_auto_hi(client)
            await client.log_out()
            pending_logins.pop(token, None)
            return {"status": "success", "recipient": recipient}
        except PasswordHashInvalidError:
            keep_connected = True
            raise
        except Exception:
            pending_logins.pop(token, None)
            raise
        finally:
            if not keep_connected:
                await safe_disconnect_client(client)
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
    data = request.json or {}
    token = data.get("token")
    if token:
        entry = pending_logins.pop(token, None)
        if entry and entry.get("client"):
            async def _disconnect_one():
                await safe_disconnect_client(entry["client"])
            try:
                run_async(_disconnect_one(), timeout=30)
            except Exception:
                pass
    session.clear()
    return jsonify({"ok": True})
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
