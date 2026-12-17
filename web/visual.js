// RHRE Access 見える画面(晴眼者向け)
//
// タイムラインとパターン一覧をマウスで操作できるようにする。読み上げ用の画面(index.html の
// 編集エリアとフォーム)はそのまま使い、この画面は aria-hidden でVoiceOverからは隠す。
// 状態(ゲーム・パターン・カーソル・エンティティ)は index.html のものをそのまま共有する。
(() => {
'use strict';

const RULER_H = 24, MARK_H = 18, TRACK_H = 36, EDGE_PX = 7, WAVE_FULL = 34;
let WAVE_H = 0;   // 音楽があるときだけ波形の行を出す
const store = {
  get(k, d) { try { const v = localStorage.getItem('rv.' + k); return v === null ? d : v; } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem('rv.' + k, v); } catch (e) {} },
};

// ------------------------------------------------ 共有状態(index.html のものに加えて)
const V = {
  list: null,            // /api/list の最新
  secs: null,            // 拍0からの秒(0.25拍ごと)
  selUids: new Set(),    // 選択中(複数)
  pxPerBeat: parseFloat(store.get('zoom', '48')) || 48,
  scrollBeat: 0,
  drag: null,
  playStartBeat: 0,
  playheadBeat: null,
  clip: '',
  taps: [],
  seriesFilter: null,
  lastGameIndex: -1, lastObjects: null, lastObjIndex: -1,
  icons: {},
};
window.RhreAccessVisual = V;

// ------------------------------------------------ 画面を作る
const root = document.createElement('div');
root.id = 'visual';
root.setAttribute('aria-hidden', 'true');
root.innerHTML = `
<div class="v-toolbar">
  <button class="v-play" data-act="play" title="カーソルから再生 / 停止 (スペース)">▶</button>
  <button data-act="metronome" title="メトロノーム (M)">♩ メトロノーム</button>
  <label>スナップ <select class="v-snap"></select></label>
  <label>速度 <select class="v-speed">
    <option value="0.5">0.5倍</option><option value="0.75">0.75倍</option><option value="1" selected>1倍</option>
    <option value="1.25">1.25倍</option><option value="1.5">1.5倍</option><option value="2">2倍</option></select></label>
  <span class="v-sep"></span>
  <button data-act="undo" title="元に戻す (Z / ⌘Z)">↶</button>
  <button data-act="redo" title="やり直す (Y)">↷</button>
  <button data-act="copy" title="コピー (⌘C)">コピー</button>
  <button data-act="cut" title="切り取り (⌘X)">切り取り</button>
  <button data-act="paste" title="カーソル位置に貼り付け (⌘V)">貼り付け</button>
  <button data-act="delete" title="削除 (Delete)">削除</button>
  <button data-act="savePattern" title="選択したものをカスタムパターンとして保存">パターン保存</button>
  <span class="v-sep"></span>
  <button data-act="tap" title="曲に合わせて叩くとテンポを測ります (T)">タップ</button>
  <button data-act="applyTap" title="測ったテンポをカーソル位置に設定 (Shift+T)" disabled>テンポに設定</button>
  <button data-act="timesig" title="カーソル位置の拍子を設定">拍子</button>
  <label>トラック <button data-act="trackMinus">−</button><span class="v-tracks">5</span><button data-act="trackPlus">＋</button></label>
  <span class="v-grow"></span>
  <span class="v-pos"></span>
  <button data-act="zoomOut" title="縮小 (⌘ホイール)">−</button>
  <button data-act="zoomIn" title="拡大 (⌘ホイール)">＋</button>
  <button data-act="hide" title="見える画面を隠す">隠す</button>
</div>
<div class="v-main">
  <aside class="v-picker">
    <input class="v-search" type="text" placeholder="ゲームを探す(日本語・英語)">
    <div class="v-series"></div>
    <div class="v-games"></div>
    <div class="v-objhead"></div>
    <div class="v-objects"></div>
  </aside>
  <div class="v-tlwrap">
    <div class="v-canvasbox"><canvas class="v-timeline"></canvas></div>
    <div class="v-hscroll"><div></div></div>
  </div>
</div>
<div class="v-status"></div>`;
const q = sel => root.querySelector(sel);
// この画面は読み上げから隠しているので、タブキーでも入らないようにする
// (入れてしまうと、VoiceOverでは何も読まれない場所でフォーカスが止まる)
const untab = el => el.querySelectorAll('button, select, input, [tabindex]').forEach(x => { x.tabIndex = -1; });
untab(root);
const canvas = q('.v-timeline'), ctx = canvas.getContext('2d');
const hscroll = q('.v-hscroll');

const showBtn = document.createElement('button');
showBtn.id = 'visualShow';
showBtn.textContent = '見える画面(タイムライン)を表示';
showBtn.onclick = () => setVisible(true);

const editorEl = document.getElementById('editor');
editorEl.parentNode.insertBefore(root, editorEl);
editorEl.parentNode.insertBefore(showBtn, editorEl);

function setVisible(on) {
  root.hidden = !on;
  showBtn.hidden = on;
  document.body.classList.toggle('v-on', on);
  store.set('visual', on ? '1' : '0');
  if (on) { resize(); renderPicker(true); }
}

// ------------------------------------------------ 小道具
const snapNow = () => parseFloat(document.getElementById('snap').value) || 0.25;
const snapTo = (b, s) => { s = s || snapNow(); return Math.round(Math.round(b / s) * s * 48) / 48; };
const player = () => document.getElementById('player');
const byUid = uid => entities.findIndex(e => e.uid === uid);
function selectedEntities() {
  const out = entities.filter(e => V.selUids.has(e.uid));
  if (!out.length && selEntity >= 0 && entities[selEntity]) out.push(entities[selEntity]);
  return out;
}
function setSelection(uids, primary) {
  V.selUids = new Set(uids);
  const p = primary !== undefined ? primary : uids[0];
  selEntity = p === undefined ? -1 : byUid(p);
}
function hue(id) {
  let h = 0;
  for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) >>> 0;
  return h % 360;
}
function icon(gameId) {
  if (!gameId) return null;
  let img = V.icons[gameId];
  if (!img) {
    img = new Image();
    img.onerror = () => { img.failed = true; };
    const url = RV.iconUrl(gameId);
    if (url) img.src = url; else img.failed = true;
    V.icons[gameId] = img;
  }
  return img.complete && !img.failed && img.naturalWidth ? img : null;
}
function fmtTime(sec) {
  if (sec == null || !isFinite(sec)) return '--:--.---';
  const m = Math.floor(sec / 60), s = sec - m * 60;
  return `${m}:${s.toFixed(3).padStart(6, '0')}`;
}
function secondsAt(beat) {
  const t = V.secs;
  if (!t || !t.length) return beat * 0.5;
  const f = beat / 0.25, i = Math.floor(f);
  if (i >= t.length - 1) {
    const slope = (t[t.length - 1] - t[t.length - 2]) || 0.125;
    return t[t.length - 1] + (f - (t.length - 1)) * slope;
  }
  if (i < 0) return 0;
  return t[i] + (t[i + 1] - t[i]) * (f - i);
}
function beatAtSeconds(sec) {
  const t = V.secs;
  if (!t || t.length < 2) return sec * 2;
  let lo = 0, hi = t.length - 1;
  if (sec >= t[hi]) return hi * 0.25 + (sec - t[hi]) / ((t[hi] - t[hi - 1]) || 0.125) * 0.25;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (t[mid] <= sec) lo = mid; else hi = mid; }
  return (lo + (sec - t[lo]) / ((t[hi] - t[lo]) || 1e-9)) * 0.25;
}
function measureAt(beat) {
  const sigs = (V.list && V.list.time_signatures) || [];
  let cur = null;
  for (const s of sigs) if (s.beat <= beat + 1e-9) cur = s;
  if (!cur) return null;
  const frac = 4 / (cur.beatUnit || 4), per = Math.max(1, cur.divisions || 4);
  const diff = beat - cur.beat;
  return { measure: Math.floor(diff / (frac * per) + 1e-9) + (cur.measure || 1),
           part: Math.floor(diff / frac + 1e-9) % per, per, frac };
}
async function say(text) { if (text) ann(text); }
async function act(path, opts) { const d = await apiJson(path, opts); if (d && d.message) say(d.message); return d; }

// ------------------------------------------------ index.html の処理に相乗りする
// /api/list の結果を横取りして描画に使う(同じ通信を二度しないため)
const origApiJson = apiJson;
apiJson = async (path, opts) => {
  const d = await origApiJson(path, opts);
  if (typeof path === 'string' && path.startsWith('/api/list')) onList(d);
  return d;
};
function onList(d) {
  V.list = d;
  const alive = new Set((d.entities || []).map(e => e.uid));
  for (const u of [...V.selUids]) if (!alive.has(u)) V.selUids.delete(u);
  q('.v-tracks').textContent = d.track_count;
  q('[data-act=metronome]').classList.toggle('on', !!d.metronome);
  const m = document.getElementById('metronomeBox');
  if (m) m.checked = !!d.metronome;
  if (!V.secsVersion || V.secsVersion !== d.version) {
    V.secsVersion = d.version;
    origApiJson('/api/beat_times?from=0').then(r => { V.secs = r.secs; }).catch(() => {});
    origApiJson('/api/waveform').then(r => {
      V.wave = r.present ? r : null;
      WAVE_H = V.wave ? WAVE_FULL : 0;
      resize();
    }).catch(() => {});
  }
  resize();
}

// 再生を見張って再生位置を出す(再生の仕組みは index.html のまま)
player().addEventListener('play', () => {
  V.playStartBeat = cursorBeat;
  const p = player();
  p.preservesPitch = false; p.mozPreservesPitch = false; p.webkitPreservesPitch = false;
  p.playbackRate = parseFloat(q('.v-speed').value) || 1;
});
player().addEventListener('pause', () => { V.playheadBeat = null; });
player().addEventListener('ended', () => { V.playheadBeat = null; });

// ------------------------------------------------ ツールバー
const snapSel = q('.v-snap'), mainSnap = document.getElementById('snap');
for (const o of mainSnap.options) snapSel.add(new Option(o.textContent, o.value));
snapSel.value = mainSnap.value;
snapSel.onchange = () => { mainSnap.value = snapSel.value; mainSnap.dispatchEvent(new Event('change')); };
mainSnap.addEventListener('change', () => { snapSel.value = mainSnap.value; });
q('.v-speed').onchange = () => { player().playbackRate = parseFloat(q('.v-speed').value) || 1; };

const actions = {
  play: () => playFromCursor(),
  metronome: () => toggleMetronome(),
  undo: () => undo(),
  redo: () => redo(),
  copy: () => copySelection(false),
  cut: () => copySelection(true),
  paste: () => pasteAt(cursorBeat, '', true),
  delete: () => deleteSelection(),
  savePattern: () => saveSelectionAsPattern(),
  tap: () => tapTempo(),
  applyTap: () => applyTapTempo(),
  timesig: () => editTimeSignature(),
  trackMinus: () => changeTracks(-1),
  trackPlus: () => changeTracks(1),
  zoomIn: () => zoomAt(1.25, null),
  zoomOut: () => zoomAt(0.8, null),
  hide: () => setVisible(false),
};
q('.v-toolbar').addEventListener('click', ev => {
  const b = ev.target.closest('[data-act]');
  if (b && actions[b.dataset.act]) { actions[b.dataset.act](); }
});

async function toggleMetronome(force) {
  const on = force !== undefined ? force : !(V.list && V.list.metronome);
  await act('/api/metronome?on=' + (on ? 1 : 0));
  await refreshRemix();
}
async function copySelection(cut) {
  const sel = selectedEntities();
  if (!sel.length) { say(T('エンティティが選択されていません')); return; }
  const d = await origApiJson('/api/copy?uids=' + sel.map(e => e.uid).join(','));
  V.clip = d.data;
  try { await navigator.clipboard.writeText(d.data); } catch (e) {}
  if (cut) {
    await origApiJson('/api/delete_many?uids=' + sel.map(e => e.uid).join(','));
    V.selUids.clear(); selEntity = -1;
    await refreshRemix();
    say(T('{0}個を切り取りました', sel.length));
  } else {
    say(d.message);
  }
}
async function pasteAt(beat, text, askClipboard) {
  // RHRE Accessの中でコピーしたものを優先。ボタンから貼るときだけ、ほかのアプリのコピーも読みに行く
  // (キー操作の貼り付けは paste イベントで中身が届くので、許可の確認を出さずに済む)
  let data = text || '';
  if (!data && askClipboard && !V.clip) { try { data = await navigator.clipboard.readText(); } catch (e) {} }
  if (!data || !data.trim().startsWith('[')) data = V.clip;
  if (!data) { say(T('貼り付けるものがありません。先にコピーしてください')); return; }
  const d = await origApiJson('/api/paste?beat=' + beat, { method: 'POST', body: data });
  await refreshRemix();
  if (d.uids && d.uids.length) setSelection(d.uids);
  say(d.message);
}
async function deleteSelection() {
  const sel = selectedEntities();
  if (!sel.length) { say(T('エンティティが選択されていません')); return; }
  await act('/api/delete_many?uids=' + sel.map(e => e.uid).join(','));
  V.selUids.clear(); selEntity = -1;
  await refreshRemix();
}
async function saveSelectionAsPattern(nameGiven) {
  const sel = selectedEntities();
  if (!sel.length) { say(T('パターンにするエンティティを選んでください')); return; }
  const name = nameGiven !== undefined ? nameGiven : window.prompt(T('選んだ{0}個をパターンとして保存します。名前は?', sel.length), '');
  if (name === null) return;
  await act('/api/pattern_save?uids=' + sel.map(e => e.uid).join(','), { method: 'POST', body: name });
  if (games[gameIndex] && games[gameIndex].stored) { await reloadObjects(); }
  renderPicker(true);
}
function tapTempo() {
  const now = performance.now();
  if (V.taps.length && now - V.taps[V.taps.length - 1] > 2000) V.taps = [];
  V.taps.push(now);
  if (V.taps.length > 9) V.taps.shift();
  const b = q('[data-act=tap]');
  if (V.taps.length < 2) { b.textContent = T('タップ…'); return null; }
  const n = V.taps.length - 1;
  const bpm = Math.round(60000 / ((V.taps[V.taps.length - 1] - V.taps[0]) / n) * 10) / 10;
  V.tapBpm = bpm;
  b.textContent = `♩=${bpm}`;
  q('[data-act=applyTap]').disabled = V.taps.length < 4;
  return bpm;
}
async function applyTapTempo() {
  if (!V.tapBpm || V.taps.length < 4) { say(T('4回以上タップしてからにしてください')); return; }
  await act(`/api/tempo?beat=${cursorBeat}&bpm=${V.tapBpm}`);
  await refreshRemix();
}
async function editTimeSignature(beat) {
  beat = beat !== undefined ? beat : cursorBeat;
  const cur = measureAt(beat);
  const text = window.prompt(T('拍{0}からの拍子(例: 4/4、3/4、6/8)。空にするとその拍の拍子を消します', beat),
                             cur ? `${cur.per}/${Math.round(4 / cur.frac)}` : '4/4');
  if (text === null) return;
  if (!text.trim()) { await act('/api/timesig_delete?beat=' + beat); await refreshRemix(); return; }
  const m = text.match(/(\d+)\s*\/\s*(\d+)/);
  if (!m) { say(T('「4/4」のように入力してください')); return; }
  await act(`/api/timesig?beat=${beat}&divisions=${m[1]}&unit=${m[2]}`);
  await refreshRemix();
}
async function changeTracks(d) {
  const n = ((V.list && V.list.track_count) || 5) + d;
  await act('/api/track_count?n=' + n);
  await refreshRemix();
}

// ------------------------------------------------ パターン一覧(左)
const seriesBox = q('.v-series'), gamesBox = q('.v-games'), objBox = q('.v-objects'), searchBox = q('.v-search');
searchBox.addEventListener('input', () => renderPicker(true));
function renderSeries() {
  const names = [];
  for (const g of games) if (!names.includes(g.series)) names.push(g.series);
  seriesBox.innerHTML = '';
  for (const n of names) {
    const b = document.createElement('button');
    b.textContent = n || T('その他');
    b.classList.toggle('on', V.seriesFilter === n);
    b.onclick = () => { V.seriesFilter = V.seriesFilter === n ? null : n; searchBox.value = ''; renderPicker(true); };
    seriesBox.appendChild(b);
  }
}
function renderPicker(force) {
  if (root.hidden || !games.length) return;
  if (force || !seriesBox.childElementCount) renderSeries();
  if (force || V.lastGameIndex !== gameIndex) {
    const word = searchBox.value.trim().toLowerCase();
    gamesBox.innerHTML = '';
    games.forEach((g, i) => {
      if (word ? !(g.name || '').toLowerCase().includes(word) && !(g.id || '').toLowerCase().includes(word)
               : (V.seriesFilter !== null && g.series !== V.seriesFilter)) return;
      const row = document.createElement('div');
      row.className = 'v-game' + (i === gameIndex ? ' cur' : '');
      if (!g.stored) {
        const img = document.createElement('img');
        img.loading = 'lazy'; img.alt = '';
        img.onerror = () => { img.style.visibility = 'hidden'; };
        const url = RV.iconUrl(g.id);
        if (url) img.src = url; else img.style.visibility = 'hidden';
        row.appendChild(img);
      } else {
        const sp = document.createElement('span'); sp.textContent = '★'; sp.style.width = '28px'; sp.style.textAlign = 'center';
        row.appendChild(sp);
      }
      const nm = document.createElement('span');
      nm.className = 'v-gname'; nm.textContent = g.name; nm.title = g.name + '(' + g.series + ')';
      row.appendChild(nm);
      row.onclick = async () => {
        gameIndex = i; objIndex = 0;
        await reloadObjects(); renderPicker(true);
      };
      gamesBox.appendChild(row);
      if (i === gameIndex && force) row.scrollIntoView({ block: 'nearest' });
    });
    V.lastGameIndex = gameIndex;
    V.lastObjects = null;
  }
  if (force || V.lastObjects !== objects || V.lastObjIndex !== objIndex) {
    const g = games[gameIndex];
    q('.v-objhead').textContent = g ? g.name : '';
    objBox.innerHTML = '';
    if (!objects.length) {
      const d = document.createElement('div'); d.className = 'v-okind'; d.style.padding = '8px';
      d.textContent = (g && g.stored) ? T('まだありません。タイムラインで選んで「パターン保存」を押すと、ここに入ります。') : T('パターンがありません');
      objBox.appendChild(d);
    }
    objects.forEach((o, i) => {
      const row = document.createElement('div');
      row.className = 'v-obj' + (i === objIndex ? ' cur' : '');
      row.draggable = true;
      row.innerHTML = '<span class="v-oname"></span><span class="v-okind"></span>';
      row.querySelector('.v-oname').textContent = o.name;
      row.querySelector('.v-okind').textContent = T('{0} {1}拍', o.kind, o.dur);
      row.title = T('クリックで試聴、ダブルクリックでカーソル位置に置く。タイムラインへドラッグしても置けます');
      if (o.own) {
        const ren = document.createElement('button'); ren.className = 'v-mini'; ren.textContent = T('名前');
        ren.onclick = async ev => { ev.stopPropagation(); const n = window.prompt(T('新しい名前'), o.name); if (n) { await act('/api/pattern_rename?id=' + encodeURIComponent(o.id) + '&name=' + encodeURIComponent(n)); await reloadObjects(); renderPicker(true); } };
        const del = document.createElement('button'); del.className = 'v-mini'; del.textContent = T('削除');
        del.onclick = async ev => { ev.stopPropagation(); if (window.confirm(T('「{0}」を削除しますか?', o.name))) { await act('/api/pattern_delete?id=' + encodeURIComponent(o.id)); await reloadObjects(); renderPicker(true); } };
        row.appendChild(ren); row.appendChild(del);
      }
      row.onclick = () => { objIndex = i; schedulePreview(); renderPicker(false); };
      row.ondblclick = async () => { objIndex = i; stopPreview(); await placeAt(o, cursorBeat, null); };
      row.ondragstart = ev => { objIndex = i; ev.dataTransfer.setData('text/rv-obj', String(i)); ev.dataTransfer.effectAllowed = 'copy'; };
      objBox.appendChild(row);
      if (i === objIndex) row.scrollIntoView({ block: 'nearest' });
    });
    V.lastObjects = objects; V.lastObjIndex = objIndex;
  }
  untab(root);
}
async function placeAt(o, beat, track) {
  const d = await apiJson(`/api/place?id=${encodeURIComponent(o.id)}&beat=${beat}` + (track !== null ? `&track=${track}` : ''));
  await refreshRemix();
  if (d.uids && d.uids.length) setSelection(d.uids);
  else if (d.index >= 0 && entities[d.index]) setSelection([entities[d.index].uid]);
  ann(d.message);
}

// ------------------------------------------------ タイムライン
const box = q('.v-canvasbox');
function contentBeats() {
  const end = Math.max((V.list && V.list.end_beat) || 0, cursorBeat, V.playheadBeat || 0);
  return end + Math.max(32, box.clientWidth / V.pxPerBeat);
}
function resize() {
  if (root.hidden) return;
  const dpr = window.devicePixelRatio || 1;
  const w = box.clientWidth, tracks = (V.list && V.list.track_count) || 5;
  const h = RULER_H + MARK_H + WAVE_H + tracks * TRACK_H + 8;
  canvas.style.width = w + 'px'; canvas.style.height = h + 'px';
  canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  hscroll.firstElementChild.style.width = Math.ceil(contentBeats() * V.pxPerBeat) + 'px';
  syncHScroll();
}
function syncHScroll() {
  const want = Math.round(V.scrollBeat * V.pxPerBeat);
  if (Math.abs(hscroll.scrollLeft - want) > 1) { V.ignoreScroll = true; hscroll.scrollLeft = want; }
}
hscroll.addEventListener('scroll', () => {
  if (V.ignoreScroll) { V.ignoreScroll = false; return; }
  V.scrollBeat = hscroll.scrollLeft / V.pxPerBeat;
});
new ResizeObserver(() => resize()).observe(box);

const xOf = beat => (beat - V.scrollBeat) * V.pxPerBeat;
const beatOf = x => x / V.pxPerBeat + V.scrollBeat;
const trackTop = t => RULER_H + MARK_H + WAVE_H + t * TRACK_H;

function draw() {
  if (root.hidden) return;
  const dpr = window.devicePixelRatio || 1;
  const W = canvas.width / dpr, H = canvas.height / dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = '#1d1f27'; ctx.fillRect(0, 0, W, H);
  const tracks = (V.list && V.list.track_count) || 5;
  const b0 = V.scrollBeat, b1 = beatOf(W);

  // トラックの帯
  for (let t = 0; t < tracks; t++) {
    ctx.fillStyle = t % 2 ? '#20232c' : '#242833';
    ctx.fillRect(0, trackTop(t), W, TRACK_H);
  }
  // 目盛り: スナップ・拍・小節
  const snap = snapNow();
  if (snap * V.pxPerBeat >= 7) {
    ctx.strokeStyle = '#2b2f3b'; ctx.lineWidth = 1; ctx.beginPath();
    for (let b = Math.floor(b0 / snap) * snap; b <= b1; b += snap) {
      const x = Math.round(xOf(b)) + 0.5; ctx.moveTo(x, trackTop(0)); ctx.lineTo(x, H);
    }
    ctx.stroke();
  }
  const labelEvery = [1, 2, 4, 8, 16, 32, 64, 128].find(n => n * V.pxPerBeat >= 36) || 256;
  ctx.font = '11px -apple-system, sans-serif'; ctx.textBaseline = 'middle';
  for (let b = Math.max(0, Math.floor(b0)); b <= b1; b++) {
    const x = Math.round(xOf(b)) + 0.5;
    const m = measureAt(b);
    const bar = m ? m.part === 0 && Math.abs(b - Math.round(b)) < 1e-9 : false;
    if (V.pxPerBeat >= 6 || bar || b % labelEvery === 0) {
      ctx.strokeStyle = bar ? '#6b7390' : '#353a49';
      ctx.beginPath(); ctx.moveTo(x, RULER_H - (bar ? 12 : 6)); ctx.lineTo(x, H); ctx.stroke();
    }
    if (bar && (m.per * m.frac * V.pxPerBeat >= 22 || m.measure % 4 === 1)) {
      // 小節の頭: 小節番号を目立たせる
      ctx.fillStyle = '#e8e9ee'; ctx.font = 'bold 11px -apple-system, sans-serif';
      ctx.fillText(String(m.measure), x + 3, RULER_H / 2 - 2);
      ctx.font = '11px -apple-system, sans-serif';
    } else if (!m && b % labelEvery === 0) {
      ctx.fillStyle = '#9aa0b0';
      ctx.fillText(String(b), x + 3, RULER_H / 2 - 2);
    } else if (m && !bar && V.pxPerBeat >= 40 && b % labelEvery === 0) {
      ctx.fillStyle = '#6b7390';
      ctx.fillText(String(m.part + 1), x + 3, RULER_H / 2 - 2);
    }
  }
  ctx.strokeStyle = '#3b4050'; ctx.beginPath(); ctx.moveTo(0, RULER_H + 0.5); ctx.lineTo(W, RULER_H + 0.5);
  ctx.moveTo(0, RULER_H + MARK_H + 0.5); ctx.lineTo(W, RULER_H + MARK_H + 0.5); ctx.stroke();

  // テンポ・拍子の印
  if (V.list) {
    ctx.font = '11px -apple-system, sans-serif';
    for (const t of V.list.tempos || []) {
      const x = xOf(t.beat); if (x < -80 || x > W) continue;
      ctx.fillStyle = '#ff9a1f'; ctx.fillRect(x, RULER_H + 2, 2, MARK_H - 4);
      ctx.fillText(`♩${t.bpm}${t.width ? '→' : ''}`, x + 5, RULER_H + MARK_H / 2);
    }
    for (const s of V.list.time_signatures || []) {
      const x = xOf(s.beat); if (x < -60 || x > W) continue;
      ctx.fillStyle = '#7fb6ff'; ctx.fillRect(x, RULER_H + 2, 2, MARK_H - 4);
      ctx.fillText(`${s.divisions}/${s.beatUnit}`, x + 5 + (V.list.tempos.some(t => Math.abs(t.beat - s.beat) < 1e-6) ? 50 : 0), RULER_H + MARK_H / 2);
    }
  }

  // 音楽の波形(ドラッグで鳴り始める位置を動かせる)
  if (V.wave && WAVE_H) {
    const top = RULER_H + MARK_H, mid = top + WAVE_H / 2;
    ctx.fillStyle = '#1a2a24'; ctx.fillRect(0, top, W, WAVE_H);
    const start = V.drag && V.drag.kind === 'music' ? V.drag.startSec : V.wave.start_sec;
    const peaks = V.wave.peaks, step = V.wave.step;
    ctx.fillStyle = '#3ddc84';
    for (let x = 0; x < W; x++) {
      const s0 = secondsAt(beatOf(x)) - start, s1 = secondsAt(beatOf(x + 1)) - start;
      if (s1 < 0) continue;
      const i0 = Math.max(0, Math.floor(s0 / step)), i1 = Math.min(peaks.length - 1, Math.ceil(s1 / step));
      if (i0 >= peaks.length) break;
      let m = 0; for (let i = i0; i <= i1; i++) if (peaks[i] > m) m = peaks[i];
      const hh = m / 255 * (WAVE_H / 2 - 2);
      ctx.fillRect(x, mid - hh, 1, hh * 2 || 1);
    }
    const sx = xOf(beatAtSeconds(start));
    ctx.fillStyle = '#3ddc84'; ctx.fillRect(sx - 1, top, 2, WAVE_H);
    ctx.font = '10px -apple-system, sans-serif'; ctx.fillStyle = '#9fe8c0';
    ctx.fillText('♪ ' + (V.wave.name || T('音楽')) + T('(ドラッグで位置を合わせる)'), Math.max(sx, 0) + 4, top + 8);
  }

  // エンティティ
  const drag = V.drag;
  const moving = drag && drag.kind === 'move' && drag.moved ? drag : null;
  ctx.font = '12px -apple-system, sans-serif';
  entities.forEach((e, i) => {
    let beat = e.beat, track = e.track - 1, span = e.span || e.width;
    if (moving && V.selUids.has(e.uid)) { beat = Math.max(0, beat + moving.dbeat); track += moving.dtrack; }
    if (drag && drag.kind === 'resize' && drag.uid === e.uid) span = (e.span || e.width) * drag.width / e.width;
    const x = xOf(beat), w = Math.max(span * V.pxPerBeat, 3);
    if (x + w < 0 || x > W) return;
    const y = trackTop(track) + 3, h = TRACK_H - 6;
    const sel = V.selUids.has(e.uid) || (!V.selUids.size && i === selEntity);
    const hh = hue(e.gameId || e.name);
    ctx.globalAlpha = (e.volume !== undefined && e.volume < 100) ? 0.55 + 0.45 * e.volume / 100 : 1;
    ctx.fillStyle = e.known ? `hsl(${hh},45%,${sel ? 46 : 38}%)` : '#555a66';
    roundRect(x, y, w, h, 5); ctx.fill();
    ctx.globalAlpha = 1;
    // 基本の長さ(等間隔などは全体の一部)を少し明るく
    if (e.span && e.width < e.span - 1e-6) {
      ctx.fillStyle = 'rgba(255,255,255,0.12)'; roundRect(x, y, e.width * V.pxPerBeat, h, 5); ctx.fill();
    }
    ctx.lineWidth = sel ? 2.5 : 1;
    ctx.strokeStyle = sel ? '#ffd23f' : `hsl(${hh},55%,62%)`;
    if (!e.known) ctx.setLineDash([4, 3]);
    roundRect(x, y, w, h, 5); ctx.stroke(); ctx.setLineDash([]);
    ctx.save(); ctx.beginPath(); ctx.rect(x + 2, y, Math.max(w - 4, 0), h); ctx.clip();
    let tx = x + 5;
    const img = icon(e.gameId);
    if (img && w > 30) { ctx.drawImage(img, x + 4, y + (h - 20) / 2, 20, 20); tx += 22; }
    ctx.fillStyle = '#f4f5f8';
    ctx.fillText(e.name, tx, y + h / 2 - (e.semitone ? 5 : 0));
    if (e.semitone || e.stop) {
      ctx.font = '10px -apple-system, sans-serif'; ctx.fillStyle = '#d0d4e0';
      ctx.fillText((e.semitone ? T('{0}半音 ', (e.semitone > 0 ? '+' : '') + e.semitone) : '') + (e.stop ? T('■止') : ''), tx, y + h / 2 + 8);
      ctx.font = '12px -apple-system, sans-serif';
    }
    ctx.restore();
  });

  // 範囲選択の枠
  if (drag && drag.kind === 'band' && drag.moved) {
    const x0 = Math.min(drag.x0, drag.x1), y0 = Math.min(drag.y0, drag.y1);
    ctx.fillStyle = 'rgba(255,210,63,0.12)'; ctx.strokeStyle = '#ffd23f'; ctx.lineWidth = 1;
    ctx.fillRect(x0, y0, Math.abs(drag.x1 - drag.x0), Math.abs(drag.y1 - drag.y0));
    ctx.strokeRect(x0 + 0.5, y0 + 0.5, Math.abs(drag.x1 - drag.x0), Math.abs(drag.y1 - drag.y0));
  }
  // 置く場所の目印(パターンをドラッグ中)
  if (V.dropHint) {
    const x = xOf(V.dropHint.beat);
    ctx.strokeStyle = '#ff9a1f'; ctx.setLineDash([5, 4]); ctx.lineWidth = 2;
    ctx.strokeRect(x, trackTop(V.dropHint.track) + 3, Math.max((V.dropHint.dur || 1) * V.pxPerBeat, 8), TRACK_H - 6);
    ctx.setLineDash([]);
  }

  // カーソル(再生開始位置)
  const cx = Math.round(xOf(cursorBeat)) + 0.5;
  ctx.strokeStyle = '#ff9a1f'; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(cx, 0); ctx.lineTo(cx, H); ctx.stroke();
  ctx.fillStyle = '#ff9a1f'; ctx.beginPath(); ctx.moveTo(cx - 6, 0); ctx.lineTo(cx + 6, 0); ctx.lineTo(cx, 9); ctx.fill();
  // 再生位置
  if (V.playheadBeat !== null) {
    const px = Math.round(xOf(V.playheadBeat)) + 0.5;
    ctx.strokeStyle = '#3ddc84'; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(px, 0); ctx.lineTo(px, H); ctx.stroke();
  }
}
function roundRect(x, y, w, h, r) {
  r = Math.min(r, w / 2, h / 2);
  ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
}

// ------------------------------------------------ マウス
function pointer(ev) {
  const r = canvas.getBoundingClientRect();
  return { x: ev.clientX - r.left, y: ev.clientY - r.top };
}
function hit(x, y) {
  const tracks = (V.list && V.list.track_count) || 5;
  const t = Math.floor((y - RULER_H - MARK_H - WAVE_H) / TRACK_H);
  if (t < 0 || t >= tracks) return null;
  const beat = beatOf(x);
  // 後ろに描いたもの(同じ場所なら新しいほう)を優先
  for (let i = entities.length - 1; i >= 0; i--) {
    const e = entities[i];
    const span = e.span || e.width;
    if (e.track - 1 === t && beat >= e.beat && beat <= e.beat + Math.max(span, 3 / V.pxPerBeat)) {
      const edge = (x > xOf(e.beat + e.width) - EDGE_PX) && (x < xOf(e.beat + e.width) + 3) && e.stretch;
      return { i, e, edge };
    }
  }
  return null;
}
canvas.addEventListener('mousedown', ev => {
  if (ev.button !== 0) return;
  closeMenu();
  editorEl.focus({ preventScroll: true });
  const p = pointer(ev);
  if (p.y < RULER_H + MARK_H) {
    V.drag = { kind: 'cursor' };
    cursorBeat = Math.max(0, snapTo(beatOf(p.x)));
    return;
  }
  if (WAVE_H && p.y < RULER_H + MARK_H + WAVE_H) {
    V.drag = { kind: 'music', x0: p.x, startSec0: V.wave.start_sec, startSec: V.wave.start_sec };
    return;
  }
  const h = hit(p.x, p.y);
  const additive = ev.shiftKey || ev.metaKey || ev.ctrlKey;
  if (h) {
    if (h.edge && !additive) {
      setSelection([h.e.uid]);
      V.drag = { kind: 'resize', uid: h.e.uid, x0: p.x, width0: h.e.width, width: h.e.width };
      return;
    }
    if (additive) {
      if (V.selUids.has(h.e.uid)) V.selUids.delete(h.e.uid); else V.selUids.add(h.e.uid);
      selEntity = V.selUids.size ? byUid([...V.selUids][V.selUids.size - 1]) : -1;
    } else if (!V.selUids.has(h.e.uid)) {
      setSelection([h.e.uid]);
    } else {
      selEntity = h.i;
    }
    V.drag = { kind: 'move', x0: p.x, y0: p.y, dbeat: 0, dtrack: 0, moved: false, beat0: h.e.beat };
  } else {
    if (!additive) { V.selUids.clear(); selEntity = -1; }
    V.drag = { kind: 'band', x0: p.x, y0: p.y, x1: p.x, y1: p.y, moved: false, base: new Set(V.selUids) };
  }
});
window.addEventListener('mousemove', ev => {
  const d = V.drag;
  if (!d) { hoverTip(ev); return; }
  const p = pointer(ev);
  if (d.kind === 'cursor') {
    cursorBeat = Math.max(0, snapTo(beatOf(p.x)));
  } else if (d.kind === 'music') {
    // 拍の上ではなく秒で動かす(音楽は秒で置かれているため)。スナップはせず、細かく合わせられるように
    const startBeat = beatAtSeconds(d.startSec0) + (p.x - d.x0) / V.pxPerBeat;
    d.startSec = Math.round((startBeat >= 0 ? secondsAt(startBeat) : startBeat * (secondsAt(1) - secondsAt(0))) * 1000) / 1000;
    canvas.style.cursor = 'ew-resize';
  } else if (d.kind === 'move') {
    if (Math.abs(p.x - d.x0) + Math.abs(p.y - d.y0) > 4) d.moved = true;
    const target = snapTo(d.beat0 + (p.x - d.x0) / V.pxPerBeat);
    d.dbeat = target - d.beat0;
    d.dtrack = Math.round((p.y - d.y0) / TRACK_H);
    canvas.style.cursor = 'grabbing';
  } else if (d.kind === 'resize') {
    const e = entities[byUid(d.uid)];
    if (e) d.width = Math.max(snapTo(d.width0 + (p.x - d.x0) / V.pxPerBeat), 1 / 48);
    canvas.style.cursor = 'ew-resize';
  } else if (d.kind === 'band') {
    d.x1 = p.x; d.y1 = p.y;
    if (Math.abs(d.x1 - d.x0) + Math.abs(d.y1 - d.y0) > 4) d.moved = true;
    if (d.moved) {
      const bA = beatOf(Math.min(d.x0, d.x1)), bB = beatOf(Math.max(d.x0, d.x1));
      const tA = Math.floor((Math.min(d.y0, d.y1) - RULER_H - MARK_H - WAVE_H) / TRACK_H);
      const tB = Math.floor((Math.max(d.y0, d.y1) - RULER_H - MARK_H - WAVE_H) / TRACK_H);
      const set = new Set(d.base);
      for (const e of entities) {
        const t = e.track - 1, end = e.beat + (e.span || e.width);
        if (t >= tA && t <= tB && e.beat <= bB && end >= bA) set.add(e.uid);
      }
      V.selUids = set;
      selEntity = set.size ? byUid([...set][0]) : -1;
    }
  }
});
window.addEventListener('mouseup', async ev => {
  const d = V.drag;
  if (!d) return;
  V.drag = null;
  canvas.style.cursor = 'default';
  const p = pointer(ev);
  if (d.kind === 'music') {
    if (Math.abs(d.startSec - d.startSec0) > 1e-6) {
      await act('/api/music_start?sec=' + d.startSec);
      V.wave.start_sec = d.startSec;
      await refreshRemix();
    }
    return;
  }
  if (d.kind === 'move' && d.moved && (Math.abs(d.dbeat) > 1e-9 || d.dtrack)) {
    const uids = [...V.selUids];
    const r = await act(`/api/move_many?uids=${uids.join(',')}&dbeat=${d.dbeat}&dtrack=${d.dtrack}`);
    await refreshRemix();
    if (r.uids) setSelection(r.uids);
  } else if (d.kind === 'resize' && Math.abs(d.width - d.width0) > 1e-9) {
    await act(`/api/set_width?uid=${d.uid}&width=${d.width}`);
    await refreshRemix();
  } else if (d.kind === 'band' && !d.moved) {
    // 空いているところをクリック: カーソルを動かす
    cursorBeat = Math.max(0, snapTo(beatOf(p.x)));
  } else if (d.kind === 'move' && !d.moved && !(ev.shiftKey || ev.metaKey || ev.ctrlKey)) {
    // エンティティをクリック: そこだけを選び、読み上げ用の選択も合わせる
    const e = entities[selEntity];
    if (e) setSelection([e.uid]);
  }
});
canvas.addEventListener('dblclick', async ev => {
  const p = pointer(ev);
  if (p.y < RULER_H + MARK_H) { await editTimeSignature(Math.max(0, snapTo(beatOf(p.x), 1))); return; }
  const h = hit(p.x, p.y);
  if (h) {
    V.selUids = new Set([h.e.uid]); selEntity = h.i;
    if (h.e.text) {
      const cur = (h.e.name.split(': ').slice(1).join(': ') || '').replace(T('(文字なし)'), '');
      const t = window.prompt(T('字幕の文字'), cur);
      if (t !== null) { await act(`/api/entity_text?uid=${h.e.uid}&text=${encodeURIComponent(t)}`); await refreshRemix(); }
    }
    return;
  }
  const o = objects[objIndex];
  if (!o) { say(T('左の一覧でパターンを選んでください')); return; }
  const track = Math.floor((p.y - RULER_H - MARK_H - WAVE_H) / TRACK_H);
  await placeAt(o, Math.max(0, snapTo(beatOf(p.x))), track);
});
canvas.addEventListener('wheel', ev => {
  ev.preventDefault();
  if (ev.ctrlKey || ev.metaKey) {
    zoomAt(Math.exp(-ev.deltaY * 0.0025), pointer(ev).x);
  } else {
    const dx = Math.abs(ev.deltaX) > Math.abs(ev.deltaY) ? ev.deltaX : ev.deltaY;
    V.scrollBeat = Math.max(-2, V.scrollBeat + dx / V.pxPerBeat);
    syncHScroll();
  }
}, { passive: false });
function zoomAt(factor, x) {
  const px = x === null ? box.clientWidth / 2 : x;
  const anchor = beatOf(px);
  V.pxPerBeat = Math.max(4, Math.min(400, V.pxPerBeat * factor));
  V.scrollBeat = Math.max(-2, anchor - px / V.pxPerBeat);
  store.set('zoom', String(V.pxPerBeat));
  resize();
}
// パターン一覧からのドラッグ
canvas.addEventListener('dragover', ev => {
  if (!ev.dataTransfer.types.includes('text/rv-obj')) return;
  ev.preventDefault();
  const p = pointer(ev);
  const o = objects[objIndex];
  V.dropHint = { beat: Math.max(0, snapTo(beatOf(p.x))), dur: o ? o.dur : 1,
                 track: Math.max(0, Math.min(Math.floor((p.y - RULER_H - MARK_H - WAVE_H) / TRACK_H), ((V.list && V.list.track_count) || 5) - 1)) };
});
canvas.addEventListener('dragleave', () => { V.dropHint = null; });
canvas.addEventListener('drop', async ev => {
  ev.preventDefault();
  const hint = V.dropHint; V.dropHint = null;
  const i = parseInt(ev.dataTransfer.getData('text/rv-obj'), 10);
  const o = objects[i];
  if (!o || !hint) return;
  objIndex = i;
  await placeAt(o, hint.beat, hint.track);
});
// 右クリックのメニュー
let menuEl = null;
function closeMenu() { if (menuEl) { menuEl.remove(); menuEl = null; } }
canvas.addEventListener('contextmenu', ev => {
  ev.preventDefault();
  const p = pointer(ev);
  const h = hit(p.x, p.y);
  const beat = Math.max(0, snapTo(beatOf(p.x)));
  if (h && !V.selUids.has(h.e.uid)) setSelection([h.e.uid]);
  else if (h) selEntity = h.i;
  const n = selectedEntities().length;
  const items = h ? [
    [T('コピー({0}個)', n), () => copySelection(false)],
    [T('切り取り'), () => copySelection(true)],
    [T('削除'), () => deleteSelection()],
    ['-'],
    [T('音程を半音上げる'), () => pitchEntity(1)],
    [T('音程を半音下げる'), () => pitchEntity(-1)],
    [T('音量を上げる'), () => entVolume(10)],
    [T('音量を下げる'), () => entVolume(-10)],
    [T('終わりで音を止める(切り替え)'), () => toggleStopAtEnd()],
    [T('別の言語版にする'), () => cycleEntityLanguage(1)],
    ['-'],
    [T('選んだ{0}個をパターンとして保存', n), () => saveSelectionAsPattern()],
  ] : [
    [T('ここに貼り付け'), () => pasteAt(beat)],
    [T('ここにカーソルを移動'), () => { cursorBeat = beat; }],
    [T('ここの拍子を設定'), () => editTimeSignature(beat)],
    [T('ここのテンポを変える'), async () => { const b = window.prompt(T('拍{0}からのテンポ(BPM)', beat), '120'); if (b) { await act(`/api/tempo?beat=${beat}&bpm=${parseFloat(b)}`); await refreshRemix(); } }],
  ];
  closeMenu();
  menuEl = document.createElement('div');
  menuEl.className = 'v-menu';
  menuEl.setAttribute('aria-hidden', 'true');
  for (const [label, fn] of items) {
    if (label === '-') { menuEl.appendChild(document.createElement('hr')); continue; }
    const it = document.createElement('div');
    it.textContent = label;
    it.onclick = async () => { closeMenu(); await fn(); await refreshRemix(); };
    menuEl.appendChild(it);
  }
  document.body.appendChild(menuEl);
  menuEl.style.left = Math.min(ev.clientX, window.innerWidth - menuEl.offsetWidth - 8) + 'px';
  menuEl.style.top = Math.min(ev.clientY, window.innerHeight - menuEl.offsetHeight - 8) + 'px';
});
document.addEventListener('mousedown', ev => { if (menuEl && !menuEl.contains(ev.target)) closeMenu(); });
let tipEl = null;
function hoverTip(ev) {
  if (ev.target !== canvas) { if (tipEl) tipEl.hidden = true; canvas.style.cursor = 'default'; return; }
  const p = pointer(ev);
  const h = hit(p.x, p.y);
  canvas.style.cursor = h ? (h.edge ? 'ew-resize' : 'grab') : (p.y < RULER_H + MARK_H ? 'col-resize' : 'default');
  if (!tipEl) { tipEl = document.createElement('div'); tipEl.className = 'v-tip'; tipEl.setAttribute('aria-hidden', 'true'); document.body.appendChild(tipEl); }
  if (!h) { tipEl.hidden = true; return; }
  const e = h.e;
  tipEl.textContent = e.name + (e.game ? '(' + e.game + ')' : '') + ' ' + T('拍{0} 長さ{1}', Math.round(e.beat * 1000) / 1000, Math.round(e.width * 1000) / 1000) +
                      (e.semitone ? T(' 半音{0}', e.semitone) : '') + (e.volume !== 100 ? T(' 音量{0}', e.volume) : '') + (e.known ? '' : T(' (音が見つかりません)'));
  tipEl.hidden = false;
  tipEl.style.left = (ev.clientX + 14) + 'px'; tipEl.style.top = (ev.clientY + 14) + 'px';
}

// ------------------------------------------------ キーボード(編集エリアに足す)
// 既存のキー操作より先に受け取り、コピー・貼り付け・複数選択などを足す。
// 読み上げ用の操作としても使える(結果は ann で読み上げる)。
editorEl.addEventListener('keydown', async ev => {
  const k = ev.key, ctrl = ev.ctrlKey || ev.metaKey, shift = ev.shiftKey;
  const handled = () => { ev.preventDefault(); ev.stopImmediatePropagation(); };
  const multi = V.selUids.size > 0;
  if (ctrl && k.toLowerCase() === 'c') { handled(); await copySelection(false); }
  else if (ctrl && k.toLowerCase() === 'x') { handled(); await copySelection(true); }
  else if (ctrl && k.toLowerCase() === 'v') {
    // 既定の動作(paste イベント)は止めない。イベントで中身が届けばそれを、届かなければ手元のコピーを貼る
    ev.stopImmediatePropagation();
    V.pasteWaiting = true;
    setTimeout(() => { if (V.pasteWaiting) { V.pasteWaiting = false; pasteAt(cursorBeat); } }, 120);
  }
  else if (ctrl && k.toLowerCase() === 'a') {
    handled(); setSelection(entities.map(e => e.uid));
    say(T('すべて選択。{0}個', entities.length));
  }
  else if (!ctrl && k.toLowerCase() === 'k') {
    handled();
    if (selEntity < 0 || !entities[selEntity]) { say(T('カーソルをエンティティに合わせてから押してください')); return; }
    const u = entities[selEntity].uid;
    if (V.selUids.has(u)) { V.selUids.delete(u); say(T('選択から外しました。{0}個選択中', V.selUids.size)); }
    else { V.selUids.add(u); say(T('選択に加えました。{0}個選択中。コマンドとCでコピー、Nでパターンとして保存', V.selUids.size)); }
  }
  else if (k === 'Escape' && multi) { handled(); V.selUids.clear(); say(T('複数選択を解除しました')); }
  else if (!ctrl && k.toLowerCase() === 'm') { handled(); await toggleMetronome(); }
  else if (!ctrl && k.toLowerCase() === 'w') {
    handled();
    const e = entities[selEntity];
    if (!e || !e.text) { say(T('字幕が選ばれていません')); return; }
    const box = document.getElementById('subtitleText');
    box.value = (e.name.split(': ').slice(1).join(': ') || '').replace(T('(文字なし)'), '');
    box.focus();
    say(T('字幕の文字を入力して、エンターを押してください。いまの文字: ') + (box.value || T('なし')));
  }
  else if (!ctrl && k.toLowerCase() === 'n') {
    handled();
    const box = document.getElementById('patternName');
    if (box) { box.focus(); say(T('選んでいる{0}個をパターンとして保存します。名前を入力してエンターを押してください', selectedEntities().length)); }
  }
  else if (!ctrl && k.toLowerCase() === 't' && !shift) {
    handled(); const bpm = tapTempo();
    if (V.taps.length === 4 || (V.taps.length > 4 && V.taps.length % 4 === 0)) say(T('テンポ{0}。シフトとTでカーソル位置に設定', bpm));
  }
  else if (!ctrl && k.toLowerCase() === 't' && shift) { handled(); await applyTapTempo(); }
  else if (multi && (k === 'Delete' || k === 'Backspace' || (!ctrl && k.toLowerCase() === 'x'))) { handled(); await deleteSelection(); }
  else if (multi && !ctrl && (k === ',' || k === '.' || k === '<' || k === '>')) {
    handled();
    const snap = snapNow();
    const dtrack = (k === '<' || (k === ',' && shift)) ? 1 : (k === '>' || (k === '.' && shift)) ? -1 : 0;
    const dbeat = dtrack ? 0 : (k === ',' ? -snap : snap);
    const uids = [...V.selUids];
    const r = await act(`/api/move_many?uids=${uids.join(',')}&dbeat=${dbeat}&dtrack=${dtrack}`);
    await refreshRemix();
    if (r.uids) setSelection(r.uids);
  }
}, true);
// 貼り付けイベント(RHREfreshなど他のアプリからコピーしたもの)
document.addEventListener('paste', async ev => {
  if (document.activeElement !== editorEl) return;
  const text = ev.clipboardData && ev.clipboardData.getData('text/plain');
  if (!V.pasteWaiting) return;
  V.pasteWaiting = false;
  ev.preventDefault();
  await pasteAt(cursorBeat, text && text.trim().startsWith('[') ? text : '');
});

// ------------------------------------------------ 毎フレーム
let lastSig = '';
function frame() {
  if (!root.hidden) {
    const p = player();
    // 何も変わっていなければ描き直さない(開きっぱなしでもMacが熱くならないように)
    const loadedIcons = Object.values(V.icons).filter(i => i.complete).length;
    const sig = [cursorBeat, selEntity, [...V.selUids].join('.'), stateVersion, V.scrollBeat, V.pxPerBeat,
                 JSON.stringify(V.drag), !p.paused, JSON.stringify(V.dropHint), V.list && V.list.version,
                 canvas.width, canvas.height, !!V.wave, V.wave && V.wave.start_sec, loadedIcons, gameIndex, objIndex,
                 objects.length, games.length, snapNow(), V.secs ? V.secs.length : 0].join('|');
    if (sig === lastSig && p.paused) { requestAnimationFrame(frame); return; }
    lastSig = sig;
    if (!p.paused && V.secs) {
      V.playheadBeat = beatAtSeconds(secondsAt(V.playStartBeat) + p.currentTime);
      const W = box.clientWidth / V.pxPerBeat;
      if (V.playheadBeat > V.scrollBeat + W * 0.85 || V.playheadBeat < V.scrollBeat) { V.scrollBeat = V.playheadBeat - W * 0.1; syncHScroll(); }
    }
    q('.v-play').textContent = p.paused ? '▶' : '■';
    const m = measureAt(cursorBeat);
    const n = V.selUids.size || (selEntity >= 0 ? 1 : 0);
    q('.v-pos').textContent = T('カーソル 拍{0}', Math.round(cursorBeat * 1000) / 1000) + (m ? T('({0}小節 {1}拍目)', m.measure, m.part + 1) : '') + '  ' + fmtTime(secondsAt(cursorBeat));
    q('.v-status').innerHTML = '';
    const add = (label, val) => { const s = document.createElement('span'); s.innerHTML = label + ' <b></b>'; s.querySelector('b').textContent = val; q('.v-status').appendChild(s); };
    add(T('エンティティ'), String(entities.length));
    add(T('選択'), n ? T('{0}個', n) + (n === 1 && entities[selEntity] ? `(${entities[selEntity].name})` : '') : T('なし'));
    add(T('長さ'), V.list ? T('{0}拍', Math.round(V.list.end_beat * 100) / 100) + ' / ' + fmtTime(secondsAt(V.list.end_beat)) : '');
    const g = games[gameIndex], o = objects[objIndex];
    add(T('置くもの'), o ? `${o.name}${g ? '(' + g.name + ')' : ''}` : T('なし'));
    add('', T('ダブルクリックで置く ・ ドラッグで移動 ・ 右端で長さ ・ 空いた所をドラッグで範囲選択 ・ 右クリックでメニュー'));
    renderPicker(false);
    draw();
  }
  requestAnimationFrame(frame);
}

// ------------------------------------------------ 始める
setVisible(store.get('visual', '1') !== '0');
const waitGames = setInterval(() => {
  if (games.length) { clearInterval(waitGames); renderPicker(true); resize(); }
}, 200);
requestAnimationFrame(frame);
})();
