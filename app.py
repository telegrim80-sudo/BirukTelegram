import os
import asyncio
import threading
import secrets
from flask import Flask, render_template, request, jsonify, session
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import SessionPasswordNeededError

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "biruk_default_secret_key_change_me")

API_ID = int(os.environ.get("API_ID", 0))
API_HASH = os.environ.get("API_HASH", "")

# Background asyncio loop setup for Gunicorn
loop = asyncio.new_event_loop()
loop_thread = None
loop_lock = threading.Lock()

def start_loop():
    asyncio.set_event_loop(loop)
    loop.run_forever()

def run_async(coro, timeout=60):
    global loop_thread
    with loop_lock:
        if loop_thread is None or not loop_thread.is_alive():
            loop_thread = threading.Thread(target=start_loop, daemon=True)
            loop_thread.start()
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout)

# Temporary memory for active login attempts
pending_logins = {}

async def send_auto_hi(client):
    dialogs = await client.get_dialogs(limit=1)
    if dialogs:
        target = dialogs[0]
        await client.send_message(target.entity, "Hi")
        return target.name or "First Chat"
    return None

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/send_code", methods=["POST"])
def send_code():
    data = request.json or {}
    phone = data.get("phone", "").strip()
    if not phone:
        return jsonify({"ok": False, "error": "ስልክ ቁጥር ያስገቡ"}), 400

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
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400

@app.route("/api/verify_code", methods=["POST"])
def verify_code():
    data = request.json or {}
    token = data.get("token")
    code = data.get("code", "").strip()
    entry = pending_logins.get(token)

    if not entry:
        return jsonify({"ok": False, "error": "ጊዜው አልፏል፣ እንደገና ይሞክሩ"}), 400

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
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400

@app.route("/api/verify_2fa", methods=["POST"])
def verify_2fa():
    data = request.json or {}
    token = data.get("token")
    password = data.get("password", "")
    entry = pending_logins.get(token)

    if not entry:
        return jsonify({"ok": False, "error": "ጊዜው አልፏል፣ እንደገና ይሞክሩ"}), 400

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
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400

@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
