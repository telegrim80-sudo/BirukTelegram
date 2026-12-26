const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const show = (el, on) => el.classList.toggle('hidden', !on);
const COLORS = ['#e17076', '#7bc862', '#65aadd', '#a695e7', '#ee7aae', '#6ec9cb', '#faa774'];
const color = id => COLORS[Math.abs(id || 0) % COLORS.length];
const S = { step: 'phone', chats: [], tab: 'All', chat: null, msgs: new Map(), read: 0, seq: 0, reply: null, edit: null, me: null };

async function api(url, opts = {}) {
  if (opts.json) {
    opts.body = JSON.stringify(opts.json);
    opts.headers = { 'Content-Type': 'application/json' };
    opts.method ||= 'POST';
  }
  const res = await fetch('/api' + url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401) showLogin();
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}
function toast(msg) {
  $('toast').textContent = msg;
  show($('toast'), true);
  clearTimeout(toast.t);
  toast.t = setTimeout(() => show($('toast'), false), 4000);
}
window.addEventListener('unhandledrejection', e => toast(e.reason.message));

const time = iso => {
  if (!iso) return '';
  const d = new Date(iso);
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    : d.toLocaleDateString([], { day: 'numeric', month: 'short' });
};
const avatar = c => `<div class="avatar" style="background:${color(c.id)}">${esc([...c.title][0])}<img src="/api/avatar/${c.id}" loading="lazy" alt="" onerror="this.remove()"></div>`;

/* ---------- login ---------- */
async function showLogin() {
  S.me = null;
  show($('app'), false);
  show($('login'), true);
  show($('apiFields'), (await api('/config')).needs_api);
}
$('loginForm').onsubmit = async e => {
  e.preventDefault();
  $('next').disabled = true;
  const label = $('next').textContent;
  $('next').textContent = 'Connecting…';
  $('error').textContent = '';
  try {
    if (S.step === 'phone') {
      const phone = ($('cc').value + $('phone').value).replace(/[^\d+]/g, '');
      S.token = (await api('/auth/phone', { json: { phone, api_id: $('apiId').value, api_hash: $('apiHash').value } })).token;
      step('code', 'Enter the code Telegram sent you.');
    } else {
      const r = await api('/auth/verify', { json: { token: S.token, code: $('code').value.trim(), password: $('password').value } });
      if (r.need_password) step('password', 'Enter your two-step verification password.');
      else location.reload();
    }
  } catch (err) {
    $('error').textContent = err.message || 'Request failed. Try again.';
  } finally {
    $('next').disabled = false;
    if ($('next').textContent === 'Connecting…') $('next').textContent = label;
  }
};
function step(name, hint) {
  S.step = name;
  $('hint').textContent = hint;
  for (const id of ['s-phone', 'code', 'password']) show($(id), id === name);
  $('next').textContent = name === 'phone' ? 'Send code' : 'Continue';
  $(name).focus();
}

/* ---------- chat list ---------- */
const TABS = { All: () => true, Personal: c => c.type === 'personal', Groups: c => c.type === 'group', Channels: c => c.type === 'channel', Unread: c => c.unread };
async function loadChats() {
  S.loadedAt = Date.now();
  S.chats = await api('/chats');
  renderChats();
}
function renderChats() {
  $('tabs').innerHTML = Object.keys(TABS).map(t => `<button data-tab="${t}" class="flex-1 py-2 border-b-2 ${t === S.tab ? 'border-[#3390ec] text-[#3390ec]' : 'border-transparent'}">${t}</button>`).join('');
  const q = $('search').value.toLowerCase();
  const list = S.chats.filter(c => TABS[S.tab](c) && c.title.toLowerCase().includes(q)).sort((a, b) => b.pinned - a.pinned);
  $('chats').innerHTML = list.map(c => `<li><button data-id="${c.id}" class="flex w-full gap-3 p-2 text-left ${c.id === S.chat?.id ? 'bg-[#3390ec] text-white' : 'hover:bg-slate-500/10'}">
    ${avatar(c)}<div class="min-w-0 flex-1">
    <div class="flex gap-1"><b class="truncate">${esc(c.title)}</b>${c.verified ? '<span title="Verified">✅</span>' : ''}${c.bot ? '<span class="text-xs">bot</span>' : ''}<span class="ml-auto shrink-0 text-xs opacity-60">${time(c.date)}</span></div>
    <div class="flex gap-2"><span class="truncate flex-1 text-sm opacity-60">${esc(c.last)}</span>${c.pinned ? '<span title="Pinned">📌</span>' : ''}${c.unread ? `<span class="rounded-full bg-emerald-500 px-2 text-xs leading-5 text-white">${c.unread}</span>` : ''}</div>
  </div></button></li>`).join('') || '<li class="p-4 text-center text-slate-500">No chats here.</li>';
}

/* ---------- chat room ---------- */
async function openChat(id) {
  const c = S.chats.find(x => x.id === id) || { id, title: 'Saved Messages', status: '' };
  Object.assign(S, { chat: c, read: 0 });
  S.msgs.clear();
  resetInput();
  $('messages').innerHTML = '';
  $('find').value = '';
  show($('find'), false);
  show($('empty'), false);
  show($('chat'), true);
  $('chat').style.display = 'flex';
  $('app').classList.add('open');
  header();
  $('headAvatar').innerHTML = avatar(c);
  renderChats();
  await loadMessages();
  await markRead();
}
function header() {
  const c = S.chat;
  $('title').textContent = c.id === S.me.id ? 'Saved Messages' : c.title;
  $('sub').textContent = c.status.startsWith('seen:') ? 'last seen ' + time(c.status.slice(5)) : c.status;
}
async function markRead() {
  if (document.hidden) return;
  await api(`/chats/${S.chat.id}/read`, { method: 'POST' });
  S.chat.unread = 0;
  renderChats();
}
async function loadMessages(before = 0) {
  const id = S.chat.id, q = $('find').value;
  const data = await api(`/chats/${id}/messages?before=${before}&q=${encodeURIComponent(q)}`);
  if (S.chat.id !== id || $('find').value !== q) return;
  const box = $('scroll'), atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  const height = box.scrollHeight, first = !S.msgs.size;
  if (!before) {  // drop messages deleted inside the fetched window
    const fresh = new Set(data.messages.map(m => m.id));
    const min = data.messages[0]?.id ?? 0;
    for (const k of S.msgs.keys()) if (k >= min && !fresh.has(k)) S.msgs.delete(k);
  }
  data.messages.forEach(m => S.msgs.set(m.id, m));
  S.read = data.read;
  if (first || before) show($('older'), data.messages.length === 50);
  renderMessages();
  if (before) box.scrollTop += box.scrollHeight - height;
  else if (atBottom || first) box.scrollTop = box.scrollHeight;
}
function media(m) {
  if (!m.media) return '';
  const src = `/api/media/${S.chat.id}/${m.id}`;
  if (m.media === 'photo') return `<a href="${src}" target="_blank"><img src="${src}" alt="Photo" loading="lazy"></a>`;
  if (m.media === 'video') return `<video src="${src}" controls preload="none" playsinline></video>`;
  if (m.media === 'voice' || m.media === 'audio') return `<audio src="${src}" controls preload="none"></audio>`;
  return `<a href="${src}" download class="text-[#3390ec] underline">📄 ${esc(m.file)}</a>`;
}
// Only changed bubbles are rebuilt, so playing audio and video are not interrupted.
function renderMessages() {
  const box = $('messages');
  const old = new Map([...box.children].map(el => [+el.dataset.id, el]));
  let ref = box.firstChild;
  for (const m of [...S.msgs.values()].sort((a, b) => a.id - b.id)) {
    const tick = m.out ? (m.id <= S.read ? '✓✓' : '✓') : '';
    const sig = JSON.stringify([m, tick]);
    let el = old.get(m.id);
    if (el?.sig !== sig) {
      if (el) { if (ref === el) ref = el.nextSibling; el.remove(); }
      el = document.createElement('div');
      el.className = 'bubble' + (m.out ? ' out' : '');
      el.dataset.id = m.id;
      el.sig = sig;
      el.innerHTML = (S.chat.type === 'group' && !m.out ? `<b class="block text-sm" style="color:${color(m.sender_id)}">${esc(m.sender)}</b>` : '')
        + (m.reply ? `<div class="border-l-2 border-[#3390ec] pl-2 text-sm opacity-70 truncate">${esc(m.reply.text)}</div>` : '')
        + media(m) + `<div>${esc(m.text)}</div><div class="text-right text-xs opacity-60">${m.edited ? 'edited ' : ''}${time(m.date)} ${tick} <button data-act="menu" aria-label="Message actions">⋮</button></div>`;
    }
    old.delete(m.id);
    if (el === ref) ref = ref.nextSibling; else box.insertBefore(el, ref);
  }
  old.forEach(el => el.remove());
}

/* ---------- actions ---------- */
function resetInput() {
  if (S.edit) $('text').value = '';
  S.reply = S.edit = null;
  show($('context'), false);
}
function setContext(kind, m) {
  resetInput();
  S[kind] = m.id;
  $('contextText').textContent = `${kind === 'edit' ? 'Editing' : 'Reply to'}: ${m.text || 'Media'}`;
  show($('context'), true);
  if (kind === 'edit') $('text').value = m.text;
  $('text').focus();
}
function actionMenu(btn, m) {
  const items = ['Reply', 'Forward', ...(m.out ? ['Edit'] : []), 'Delete'];
  const el = $('actions'), r = btn.getBoundingClientRect();
  el.innerHTML = items.map(i => `<button data-do="${i}">${i}</button>`).join('');
  el.style.top = Math.min(r.bottom, innerHeight - 180) + 'px';
  el.style.left = Math.max(8, Math.min(r.left - 100, innerWidth - 220)) + 'px';
  S.target = m;
  show(el, true);
}
async function doAction(name) {
  const m = S.target, base = `/chats/${S.chat.id}`;
  if (name === 'Reply') setContext('reply', m);
  if (name === 'Edit') setContext('edit', m);
  if (name === 'Delete' && confirm('Delete this message?')) {
    const revoke = confirm('Also delete it for everyone? Cancel deletes it only for you where Telegram allows.');
    await api(`${base}/messages/${m.id}`, { method: 'DELETE', json: { revoke } });
    S.msgs.delete(m.id);
    renderMessages();
  }
  if (name === 'Forward') {
    $('forward').innerHTML = '<b class="block p-2">Forward to</b>' + S.chats.map(c => `<button class="block w-full truncate p-2 text-left" data-to="${c.id}">${esc(c.title)}</button>`).join('') + '<button class="p-2 text-red-500" data-to="">Cancel</button>';
    $('forward').onclick = async e => {
      const to = e.target.dataset.to;
      if (to === undefined) return;
      $('forward').close();
      if (to) { await api(`${base}/forward`, { json: { id: m.id, to } }); toast('Forwarded'); }
    };
    $('forward').showModal();
  }
}
async function post(fields, id = S.chat.id) {
  const form = new FormData();
  Object.entries(fields).forEach(([k, v]) => v && (Array.isArray(v) ? form.append(k, ...v) : form.append(k, v)));
  await api(`/chats/${id}/messages`, { method: 'POST', body: form });
  if (S.chat.id === id) await loadMessages();
  $('scroll').scrollTop = $('scroll').scrollHeight;
}
async function send() {
  const text = $('text').value.trim(), { edit, reply } = S, id = S.chat.id;
  if (!text || S.sending) return;
  S.sending = true;
  try {
    if (edit) await api(`/chats/${id}/messages/${edit}`, { method: 'PATCH', json: { text } });
    else await post({ text, reply_to: reply });
    $('text').value = '';
    resetInput();
    if (edit) await loadMessages();
  } finally { S.sending = false; }
}
async function upload(files) {
  const id = S.chat?.id;
  if (!id) return;
  for (const f of files) {
    if (f.size > 49e6) { toast(`${f.name} is over the 49 MB limit`); continue; }
    toast(`Uploading ${f.name}…`);
    await post({ file: f, reply_to: S.reply }, id);
    resetInput();
  }
}
async function record() {
  if (S.recorder) return S.recorder.stop();
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const type = ['audio/ogg;codecs=opus', 'audio/mp4', 'audio/webm'].find(t => MediaRecorder.isTypeSupported(t));
  const rec = S.recorder = new MediaRecorder(stream, { mimeType: type });
  const chunks = [], start = Date.now(), id = S.chat.id;
  rec.ondataavailable = e => chunks.push(e.data);
  rec.onstop = async () => {
    stream.getTracks().forEach(t => t.stop());
    $('mic').classList.remove('recording');
    S.recorder = null;
    const ext = type.includes('ogg') ? 'ogg' : type.includes('mp4') ? 'm4a' : 'webm';
    await post({ file: [new Blob(chunks, { type }), 'voice.' + ext], voice: 1, duration: Math.round((Date.now() - start) / 1000) }, id);
  };
  rec.start();
  $('mic').classList.add('recording');
  toast('Recording. Tap the microphone again to send.');
}

/* ---------- events ---------- */
document.addEventListener('click', async e => {
  const t = e.target.closest('button');
  if (!e.target.closest('#menuBtn')) show($('menu'), false);
  show($('actions'), false);
  if (!e.target.closest('#emojiBtn, #emoji')) show($('emoji'), false);
  if (!t) return;
  if (t.dataset.tab) { S.tab = t.dataset.tab; renderChats(); }
  if (t.dataset.id) await openChat(+t.dataset.id);
  if (t.dataset.act) actionMenu(t, S.msgs.get(+t.closest('.bubble').dataset.id));
  if (t.dataset.do) await doAction(t.dataset.do);
  if (t.dataset.menu === 'saved') await openChat(S.me.id);
  if (t.dataset.menu === 'theme') localStorage.theme = document.documentElement.classList.toggle('dark') ? 'dark' : 'light';
  if (t.dataset.menu === 'logout') { await api('/auth/logout', { method: 'POST' }); location.reload(); }
});
$('menuBtn').onclick = () => $('menu').classList.toggle('hidden');
$('search').oninput = renderChats;
$('back').onclick = () => { $('app').classList.remove('open'); };
$('cancel').onclick = resetInput;
$('send').onclick = send;
$('mic').onclick = record;
$('older').onclick = () => loadMessages(Math.min(...S.msgs.keys()));
$('findBtn').onclick = () => { $('find').classList.toggle('hidden'); $('find').value = ''; S.msgs.clear(); loadMessages(); };
$('find').onchange = () => { S.msgs.clear(); $('messages').innerHTML = ''; loadMessages(); };
$('file').onchange = async e => { await upload([...e.target.files]); e.target.value = ''; };
$('text').onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } };
$('emojiBtn').onclick = () => $('emoji').classList.toggle('hidden');
$('emoji').addEventListener('emoji-click', e => $('text').setRangeText(e.detail.unicode, $('text').selectionStart, $('text').selectionEnd, 'end'));
$('room').ondragover = e => e.preventDefault();
$('room').ondrop = e => { e.preventDefault(); upload([...e.dataTransfer.files]); };

/* ---------- real-time polling ---------- */
async function poll() {
  try {
    if (S.me && !document.hidden) {
      const u = await api('/updates?since=' + S.seq);
      S.seq = u.seq;
      if (u.changed) S.stale = true;
      if (S.chat && u.changed && u.chats.some(c => c === null || c === S.chat.id) && !$('find').value) {
        await loadMessages();
        await markRead();
      }
      // The chat list is throttled to stay within Telegram's rate limits.
      const age = Date.now() - S.loadedAt;
      if ((S.stale && age > 5000) || age > 60000) {
        S.stale = false;
        await loadChats();
        const fresh = S.chats.find(c => c.id === S.chat?.id);
        if (fresh) { S.chat = fresh; header(); }
      }
    }
  } catch (err) { toast(err.message); }
  setTimeout(poll, 2000);
}

(async () => {
  document.documentElement.classList.toggle('dark', (localStorage.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')) === 'dark');
  try {
    S.me = await api('/me');
    $('profile').textContent = `${S.me.name} · +${S.me.phone}${S.me.username ? ' · @' + S.me.username : ''}`;
    show($('app'), true);
    await loadChats();
    poll();
  } catch (err) { if ($('login').classList.contains('hidden')) toast(err.message); }
})();
