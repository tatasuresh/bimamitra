const $ = id => document.getElementById(id);
const LABEL = { loss_date: 'Kab', loss_time: 'Samay', location: 'Kahan', description: 'Kya hua', damaged_areas: 'Nuksan', vehicle_use: 'Kaam', licence_status: 'Licence' };
const MISSING = { 'Safety check': 'chot ki jaankari', 'Policy verified': 'policy', 'Accident date': 'tareekh', 'Accident time': 'samay', 'Accident place': 'jagah', 'What happened': 'kya hua', 'Damaged parts': 'nuksan', 'Driver licence': 'licence', 'Purpose of the trip': 'safar ka kaam', 'Front photo': 'saamne ka photo', 'Close damage photo': 'nuksan ka photo', 'Number plate photo': 'plate ka photo' };
const KINDS = { front: 'Saamne', damage: 'Nuksan', plate: 'Plate' };
const ERR = { not_configured: 'Voice service abhi juda nahi hai.', busy: 'Line vyast hai. Thodi der mein koshish karein.', voice_unavailable: 'Awaaz seva nahi mil rahi. Thodi der mein koshish karein.', model: 'Awaaz seva mein dikkat aayi.' };

let callId = localStorage.getItem('call_id'), ws, ctx, mic, node, playAt = 0, playing = new Set(), wantOn = false, saidNew = true, retries = 0;
let speechEnd = 0, speaking = false, waiting = false, wake;

async function ensureCall() {
  if (callId) {
    const r = await fetch('/api/calls/' + callId);
    if (r.ok) { const d = await r.json(); render(d); return; }
    if (r.status !== 404) throw Error('server');
  }
  const r = await fetch('/api/calls', { method: 'POST' });
  if (!r.ok) throw Error('busy');
  callId = (await r.json()).call_id; localStorage.setItem('call_id', callId);
}

// ---- voice ----
async function startVoice() {
  wantOn = true; document.body.classList.add('busy');
  try {
    ctx = new AudioContext(); await ctx.resume();
    mic = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    await ctx.audioWorklet.addModule('/worklet.js');
    await ensureCall();
    node = new AudioWorkletNode(ctx, 'mic'); ctx.createMediaStreamSource(mic).connect(node);
    node.port.onmessage = e => { level(e.data.rms); if (ws?.readyState === 1) ws.send(e.data.pcm); };
    wake = await navigator.wakeLock?.request('screen').catch(() => null);
    connect();
  } catch (e) {
    note(e.name === 'NotAllowedError' ? 'Mic ki anumati dijiye.' : 'Shuru nahi ho paya. Network dekhiye.'); stopVoice();
  }
}
function connect() {
  ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/${callId}`); ws.binaryType = 'arraybuffer';
  ws.onopen = () => { document.body.classList.remove('busy'); document.body.classList.add('on'); $('mic').setAttribute('aria-label', 'Baat rokein'); note(''); };
  ws.onmessage = e => typeof e.data === 'string' ? onEvent(JSON.parse(e.data)) : play(e.data);
  ws.onclose = () => { flush(); if (!wantOn) return; if (retries++ < 4) { note('Network kamzor. Aapki baat surakshit hai...'); setTimeout(() => wantOn && connect(), 1500 * retries); } else stopVoice(); };
}
function stopVoice() {
  wantOn = false; retries = 0; document.body.classList.remove('on', 'busy'); $('mic').setAttribute('aria-label', 'Baat shuru karein');
  ws?.close(); node?.disconnect(); mic?.getTracks().forEach(t => t.stop()); flush(); ctx?.close().catch(() => {}); wake?.release?.(); ctx = node = mic = ws = null; $('mic').style.removeProperty('--lvl');
}
function level(rms) {
  $('mic').style.setProperty('--lvl', Math.min(1, rms * 8));
  const now = performance.now();
  if (rms > 0.02) { speaking = true; speechEnd = now; waiting = false; }
  else if (speaking && now - speechEnd > 350) { speaking = false; waiting = true; }
}
function play(buf) {
  if (!ctx) return;
  if (waiting) { waiting = false; const ms = performance.now() - speechEnd; if (ms < 15000) { ws?.send(JSON.stringify({ type: 'latency', ms })); $('net').textContent = (ms / 1000).toFixed(1) + ' s'; } }
  const pcm = new Int16Array(buf), b = ctx.createBuffer(1, pcm.length, 24000), ch = b.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
  const s = ctx.createBufferSource(); s.buffer = b; s.connect(ctx.destination);
  playAt = Math.max(playAt, ctx.currentTime + 0.03); s.start(playAt); playAt += b.duration; playing.add(s); s.onended = () => playing.delete(s);
}
function flush() { playing.forEach(s => { try { s.stop(); } catch {} }); playing.clear(); playAt = 0; }
function onEvent(m) {
  if (m.type === 'interrupted') { flush(); saidNew = true; }
  else if (m.type === 'heard') $('heard').textContent = m.text;
  else if (m.type === 'said') { $('said').textContent = saidNew ? m.text : $('said').textContent + m.text; saidNew = false; retries = 0; }
  else if (m.type === 'turn_complete') { saidNew = true; const w = ws; setTimeout(() => w?.readyState === 1 && w.send('{"type":"played"}'), Math.max(0, (playAt - (ctx?.currentTime ?? 0)) * 1000) + 60); }
  else if (m.type === 'error') { note(ERR[m.code] || 'Dikkat aayi.'); if (m.code !== 'model') stopVoice(); }
  else if (m.type === 'tool') {
    render(m);
    if (m.clauses?.length) { $('clause').hidden = false; $('clause').textContent = 'Policy: ' + m.clauses.join(', '); }
    if (m.name === 'read_back') $('yes').hidden = !m.result.ready;
    if (m.name === 'save_draft' || m.result.registered) $('yes').hidden = true;
    if (m.name === 'book_survey' && m.result.booked) $('slot').textContent = 'Survey: ' + m.result.slot;
  }
}
function note(t) { $('net').textContent = t; }

function render(d) {
  const rows = Object.entries(LABEL).filter(([k]) => d.draft?.[k]);
  $('card').hidden = !rows.length || !!d.claim_id;
  $('facts').replaceChildren(...rows.map(([k, l]) => {
    const w = document.createElement('div'), t = document.createElement('dt'), v = document.createElement('dd');
    t.textContent = l; v.textContent = [].concat(d.draft[k]).join(', '); w.append(t, v); return w;
  }));
  const r = d.readiness;
  if (r) { $('pct').textContent = r.percent + '%'; $('readyText').textContent = r.missing.length ? 'Claim ban raha hai' : 'Claim taiyaar'; $('missing').textContent = r.missing.length ? 'Baaki: ' + MISSING[r.missing[0]] + (r.missing.length > 1 ? ` +${r.missing.length - 1}` : '') : ''; }
  if (d.claim_id) { $('done').hidden = false; $('ref').textContent = d.claim_id; }
}
$('mic').onclick = () => wantOn ? stopVoice() : startVoice();
$('yes').onclick = () => { if (ws?.readyState === 1) { ws.send('{"type":"confirm"}'); $('yes').hidden = true; } else note('Mic dabaiye, phir haan boliye.'); };

// ---- camera ----
let kind = 'front', stream, state = {};
function kinds() {
  $('kinds').replaceChildren(...Object.entries(KINDS).map(([k, l]) => { const b = document.createElement('button'); b.textContent = l + (state[k] ? (state[k] === 'ok' ? ': ठीक' : ': फिर') : ''); b.className = (k === kind ? 'sel ' : '') + (state[k] || ''); b.onclick = () => { kind = k; live(); kinds(); }; return b; }));
}
function live() { $('shot').hidden = true; }
$('cam').onclick = async () => {
  try { await ensureCall(); } catch { return note('Network nahi hai. Photo ke liye dobara koshish karein.'); }
  $('camera').showModal(); kinds();
  try { stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment', width: { ideal: 1280 } } }); $('video').srcObject = stream; await $('video').play(); $('snap').disabled = false; }
  catch { $('snap').disabled = true; $('coach').textContent = 'Camera nahi khula. Gallery se photo chuniye.'; }
};
const closeCam = () => { stream?.getTracks().forEach(t => t.stop()); stream = null; };
$('closeCam').onclick = () => $('camera').close(); $('camera').onclose = closeCam;
$('snap').onclick = () => { const v = $('video'), c = document.createElement('canvas'); c.width = v.videoWidth; c.height = v.videoHeight; c.getContext('2d').drawImage(v, 0, 0); c.toBlob(upload, 'image/jpeg', 0.85); };
$('file').onchange = e => { if (e.target.files[0]) upload(e.target.files[0]); e.target.value = ''; };
async function upload(blob) {
  const k = kind; $('shot').src = URL.createObjectURL(blob); $('shot').hidden = false; $('coach').textContent = 'Dekh raha hoon...'; $('snap').disabled = true;
  try {
    const f = new FormData(); f.append('kind', k); f.append('file', blob, 'p.jpg');
    const r = await fetch(`/api/calls/${callId}/photos`, { method: 'POST', body: f }); if (!r.ok) throw Error();
    const d = await r.json(); state[k] = d.usable ? 'ok' : 'bad'; $('coach').textContent = d.coach_hinglish || 'Theek hai.';
    if (d.usable) { const next = Object.keys(KINDS).find(x => state[x] !== 'ok'); if (next) kind = next; }
    const c = await (await fetch('/api/calls/' + callId)).json(); render(c);
  } catch { $('coach').textContent = 'Photo nahi gaya. Network aane par dobara bhejiye.'; }
  $('snap').disabled = !stream; kinds(); if (stream) setTimeout(live, 1800);
}

// ---- PWA ----
let prompt; addEventListener('beforeinstallprompt', e => { e.preventDefault(); prompt = e; $('install').hidden = false; });
$('install').onclick = async () => { prompt?.prompt(); $('install').hidden = true; };
addEventListener('offline', () => note('Offline')); addEventListener('online', () => note(''));
if (new URLSearchParams(location.search).has('new')) { localStorage.removeItem('call_id'); callId = null; history.replaceState(null, '', '/'); }
else if (callId) ensureCall().catch(() => note('Offline'));
navigator.serviceWorker?.register('/sw.js');
