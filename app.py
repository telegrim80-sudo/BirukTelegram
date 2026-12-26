import asyncio, base64, hashlib, io, itertools, json, os, secrets, threading, time
from collections import deque
from functools import wraps
from urllib.parse import quote

from cryptography.fernet import Fernet
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request
from telethon import TelegramClient, errors, events, functions, types, utils
from telethon.sessions import StringSession

load_dotenv()
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024
key = hashlib.sha256(os.environ.get("SECRET_KEY", secrets.token_hex()).encode()).digest()
box = Fernet(base64.urlsafe_b64encode(key))
COOKIE = "biruk_session"

# One event loop in one thread owns every Telethon client. It starts on first use,
# so it always lives in the process that serves requests (even after a Gunicorn fork).
loop = thread = lock = None
start_lock = threading.Lock()
clients, pending = {}, {}

def ensure_loop():
    global loop, thread, lock
    with start_lock:
        if thread is None or not thread.is_alive():
            loop = asyncio.new_event_loop()
            lock = asyncio.Lock()
            clients.clear()  # anything tied to an old loop is unusable
            pending.clear()
            thread = threading.Thread(target=loop.run_forever, name="telethon", daemon=True)
            thread.start()
            app.logger.warning("Telethon loop started in process %s", os.getpid())
        return loop

def run(coro, timeout=120):
    future = asyncio.run_coroutine_threadsafe(coro, ensure_loop())
    try:
        return future.result(timeout)
    except TimeoutError:
        future.cancel()
        raise TimeoutError(str(future.exception() if future.done() and not future.cancelled() else "")
                           or "Telegram did not respond in time. Please try again.")

counter = itertools.count(int(time.time() * 1000))

NETWORK = dict(use_ipv6=False, timeout=20, connection_retries=5, retry_delay=2, request_retries=3)

def new_client(session, api_id, api_hash):
    return TelegramClient(StringSession(session), api_id, api_hash, **NETWORK)

async def step(coro, stage, seconds=60):
    """Bound a Telegram call and say which one timed out."""
    try:
        return await asyncio.wait_for(coro, seconds)
    except asyncio.TimeoutError:
        raise TimeoutError(f"Timed out while {stage}. Check the Render logs and try again.")

def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()

def attach(client):
    queue = deque(maxlen=300)
    async def handler(ev):
        queue.append((next(counter), ev.chat_id))
    for builder in (events.NewMessage(), events.MessageEdited(), events.MessageDeleted(),
                    events.MessageRead(), events.MessageRead(inbox=True)):
        client.add_event_handler(handler, builder)
    client.parse_mode = None
    return client, queue

async def get_client(session, api_id, api_hash):
    async with lock:
        entry = clients.get(digest(session))
        if not entry:
            client = new_client(session, api_id, api_hash)
            await step(client.connect(), "connecting to Telegram")
            if not await client.is_user_authorized():
                await client.disconnect()
                raise PermissionError
            entry = clients[digest(session)] = attach(client)
            await client.get_me()  # starts the update stream
        if not entry[0].is_connected():
            await entry[0].connect()
        return entry

def credentials():
    try:
        return json.loads(box.decrypt(request.cookies[COOKIE].encode()))
    except Exception:
        raise PermissionError

def api(f):
    @wraps(f)
    def wrapper(**kw):
        client, queue = run(get_client(*credentials()))
        return f(client, queue, **kw)
    return wrapper

@app.errorhandler(Exception)
def failed(e):
    if isinstance(e, (PermissionError, errors.UnauthorizedError)):
        return jsonify(error="Please log in again."), 401
    if isinstance(e, errors.FloodWaitError):
        return jsonify(error=f"Telegram rate limit. Wait {e.seconds} seconds."), 429
    code = getattr(e, "code", 400)
    app.logger.warning("Request failed: %r", e, exc_info=e)
    return jsonify(error=str(e) or type(e).__name__), code if isinstance(code, int) and 400 <= code < 600 else 400

async def peer(c, cid):
    try:
        return await c.get_input_entity(cid)
    except ValueError:  # entity cache is empty after a restart
        await c.get_dialogs()
        return await c.get_input_entity(cid)

@app.get("/")
def index():
    return render_template("index.html")

@app.get("/api/config")
def config():
    return jsonify(needs_api=not (os.environ.get("API_ID") and os.environ.get("API_HASH")))

# ---------- authentication ----------
@app.post("/api/auth/phone")
def auth_phone():
    d = request.get_json()
    api_id = int(os.environ.get("API_ID") or d.get("api_id") or 0)
    api_hash = os.environ.get("API_HASH") or d.get("api_hash")

    async def go():
        for token, p in list(pending.items()):
            if time.time() - p["at"] > 600:
                await pending.pop(token)["client"].disconnect()
        client = new_client("", api_id, api_hash)
        try:
            app.logger.warning("Connecting to Telegram")
            await step(client.connect(), "connecting to Telegram")
            app.logger.warning("Connected, requesting login code")
            sent = await step(client.send_code_request(d["phone"]), "requesting the login code")
        except Exception:
            await client.disconnect()
            raise
        token = secrets.token_urlsafe(24)
        pending[token] = dict(client=client, phone=d["phone"], hash=sent.phone_code_hash,
                              api=(api_id, api_hash), at=time.time())
        return token

    return jsonify(token=run(go()))

@app.post("/api/auth/verify")
def auth_verify():
    d = request.get_json()
    p = pending.get(d.get("token"))
    if not p:
        raise ValueError("Login expired. Start again.")

    async def go():
        c = p["client"]
        if d.get("password"):
            await c.sign_in(password=d["password"])
        else:
            try:
                await c.sign_in(p["phone"], d["code"], phone_code_hash=p["hash"])
            except errors.SessionPasswordNeededError:
                return None
        session = c.session.save()
        clients[digest(session)] = attach(c)
        await c.get_me()
        return session

    session = run(go())
    if not session:
        return jsonify(need_password=True)
    pending.pop(d["token"], None)
    res = jsonify(ok=True)
    res.set_cookie(COOKIE, box.encrypt(json.dumps([session, *p["api"]]).encode()).decode(),
                   max_age=30 * 86400, httponly=True, samesite="Strict",
                   secure=request.headers.get("X-Forwarded-Proto") == "https")
    return res

@app.post("/api/auth/logout")
@api
def logout(c, q):
    session = credentials()[0]
    run(c.log_out())
    clients.pop(digest(session), None)
    res = jsonify(ok=True)
    res.delete_cookie(COOKIE)
    return res

# ---------- chats ----------
@app.get("/api/me")
@api
def me(c, q):
    u = run(c.get_me())
    return jsonify(id=u.id, name=utils.get_display_name(u), phone=u.phone, username=u.username)

def status(e):
    s = getattr(e, "status", None)
    if isinstance(s, types.UserStatusOnline):
        return "online"
    if isinstance(s, types.UserStatusOffline):
        return "seen:" + s.was_online.isoformat()
    if isinstance(e, types.User):
        return "bot" if e.bot else "last seen recently"
    n = getattr(e, "participants_count", None)
    return f"{n:,} members" if n else ""

@app.get("/api/chats")
@api
def chats(c, q):
    async def go():
        out = []
        async for d in c.iter_dialogs(limit=200):
            m, e = d.message, d.entity
            out.append(dict(
                id=d.id, title=d.name or "Deleted account",
                type="personal" if d.is_user else "group" if d.is_group else "channel",
                verified=bool(getattr(e, "verified", False)), bot=bool(getattr(e, "bot", False)),
                last=(m.message or ("Media" if m.media else "Service message")) if m else "",
                date=d.date.isoformat() if d.date else None,
                unread=d.unread_count, pinned=d.pinned, status=status(e)))
        return out
    return jsonify(run(go()))

@app.get("/api/avatar/<int(signed=True):cid>")
@api
def avatar(c, q, cid):
    async def go():
        return await c.download_profile_photo(await peer(c, cid), file=bytes, download_big=False)
    data = run(go())
    if not data:
        return "", 404
    return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

# ---------- messages ----------
def kind(m):
    if not m.file:
        return None
    if m.photo:
        return "photo"
    for name in ("voice", "video", "audio"):
        if getattr(m, name):
            return name
    return "document"

def serialize(m, replies):
    r = replies.get(m.reply_to_msg_id)
    return dict(
        id=m.id, text=m.message or ("Service message" if m.action else ""), out=m.out,
        date=m.date.isoformat(), edited=bool(m.edit_date), sender_id=m.sender_id,
        sender=utils.get_display_name(m.sender) if m.sender else "",
        media=kind(m), file=(m.file.name or "file") if m.file else None,
        reply=dict(id=r.id, text=r.message or "Media") if r else None)

@app.get("/api/chats/<int(signed=True):cid>/messages")
@api
def messages(c, q, cid):
    search = request.args.get("q") or None
    before = request.args.get("before", 0, type=int)

    async def go():
        p = await peer(c, cid)
        msgs = await c.get_messages(p, limit=50, search=search, offset_id=before)
        ids = [m.reply_to_msg_id for m in msgs if m.reply_to_msg_id]
        found = await c.get_messages(p, ids=ids) if ids else []
        replies = {r.id: r for r in found if r}
        info = await c(functions.messages.GetPeerDialogsRequest([p]))
        return dict(messages=[serialize(m, replies) for m in reversed(msgs)],
                    read=info.dialogs[0].read_outbox_max_id if info.dialogs else 0)
    return jsonify(run(go()))

@app.post("/api/chats/<int(signed=True):cid>/messages")
@api
def send(c, q, cid):
    text = request.form.get("text", "")
    reply = request.form.get("reply_to", type=int)
    upload = request.files.get("file")
    voice = bool(request.form.get("voice"))
    duration = request.form.get("duration", 0, type=int)

    async def go():
        p = await peer(c, cid)
        if not upload:
            return await c.send_message(p, text, reply_to=reply)
        f = io.BytesIO(upload.read())
        f.name = upload.filename or "file"
        extra = {}
        if voice:
            extra = dict(voice_note=True, attributes=[types.DocumentAttributeAudio(duration, voice=True)])
        return await c.send_file(p, f, caption=text, reply_to=reply, supports_streaming=True, **extra)
    run(go(), timeout=280)
    return jsonify(ok=True)

@app.route("/api/chats/<int(signed=True):cid>/messages/<int:mid>", methods=["PATCH", "DELETE"])
@api
def change(c, q, cid, mid):
    d = request.get_json()

    async def go():
        p = await peer(c, cid)
        if request.method == "PATCH":
            await c.edit_message(p, mid, d["text"])
        else:
            await c.delete_messages(p, [mid], revoke=d.get("revoke", False))
    run(go())
    return jsonify(ok=True)

@app.post("/api/chats/<int(signed=True):cid>/forward")
@api
def forward(c, q, cid):
    d = request.get_json()

    async def go():
        await c.forward_messages(await peer(c, int(d["to"])), int(d["id"]), await peer(c, cid))
    run(go())
    return jsonify(ok=True)

@app.post("/api/chats/<int(signed=True):cid>/read")
@api
def read(c, q, cid):
    async def go():
        await c.send_read_acknowledge(await peer(c, cid))
    run(go())
    return jsonify(ok=True)

@app.get("/api/media/<int(signed=True):cid>/<int:mid>")
@api
def media(c, q, cid, mid):
    async def fetch():
        return await c.get_messages(await peer(c, cid), ids=mid)
    m = run(fetch())
    if not m or not m.file:
        return "", 404
    mime = m.file.mime_type or "application/octet-stream"
    # Only passive media is shown inline, so uploaded HTML/SVG can never run on this origin.
    inline = mime.startswith(("image/", "video/", "audio/")) and "svg" not in mime
    name = m.file.name or f"file_{mid}{m.file.ext or ''}"
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600",
               "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(name)}"}
    if m.photo:
        return Response(run(c.download_media(m, file=bytes)), mimetype="image/jpeg", headers=headers)

    size, start, end, code = m.file.size, 0, m.file.size - 1, 200
    if request.range and request.range.units == "bytes":
        span = request.range.range_for_length(size)
        if span:
            start, end, code = span[0], span[1] - 1, 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers.update({"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1)})

    def stream():
        async def make():
            return c.iter_download(m.document, offset=start, request_size=512 * 1024, file_size=size)
        it, left = run(make()), end - start + 1
        try:
            while left > 0:
                try:
                    chunk = run(it.__anext__())
                except StopAsyncIteration:
                    break
                yield bytes(chunk[:left])
                left -= len(chunk)
        finally:
            run(it.close())

    return Response(stream(), code, headers=headers, mimetype=mime)

@app.get("/api/updates")
@api
def updates(c, q):
    since = request.args.get("since", 0, type=int)
    new = run(snapshot(q))
    return jsonify(seq=new[-1][0] if new else since, chats=[cid for n, cid in new if n > since],
                   changed=any(n > since for n, _ in new))

async def snapshot(queue):
    return list(queue)

if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5000)), threaded=True)
