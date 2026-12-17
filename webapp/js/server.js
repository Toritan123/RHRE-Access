// RHRE Access ブラウザ版の「サーバー」。src/server.py の /api/... をページの中で処理する。
// index.html の fetch('/api/...') は boot.js がここへ回すので、画面の側はPython版のまま動く。
// 返す文(読み上げる文)、設定の既定値、アンドゥの数、自動保存の間隔はPython版と同じ。
(function () {
'use strict';
const RV = window.RV = window.RV || {};
const E = RV.engine, ED = RV.editing, SX = RV.sfxsource, kv = RV.store.kv;
const { SAMPLE_RATE, SERIES_JA, SfxDatabase, Remix, AudioEngine, TempoChange, defaultDuration, normalize,
        detectLeadingSilence, detectBpm, fmtG, pyRound, pyFixed, splitExt, RHRE_MUSIC_EXTS } = E;
const SR = SAMPLE_RATE;
const int = Math.trunc;

const APP_NAME = 'RHRE Access';
const APP_VERSION = '1.1';
const APP_DESC = 'リズム天国のリミックスを、キーボードと読み上げだけで作るエディタ';

// ---------------------------------------------------------------- 状態
const db = new SfxDatabase();
let audio = null;
let remix = null;
let dbIndex = null;           // いま使っている効果音データベースの目録
let dbError = '';
const undoStack = [], redoStack = [];
const previewCache = new Map();
const stateVersion = [0];
const musicAnalysis = { silence: 0.0, bpm: null, conf: 0.0 };
const customIcons = {};       // カスタムのゲームID -> アイコンの blob URL

// ---------------------------------------------------------------- 設定(この端末のブラウザに残す)
const SETTINGS_KEY = 'rhreaccess.settings';
const BRANCH_KEY = 'rhreaccess.branch';
const settings = { metronome: false, name_lang: 'ja', order_mode: 'name', volume_normalize: true,
                   auto_select: true, sfx_lang: 'ja', show_cues: true };
try { Object.assign(settings, JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}')); } catch (e) {}
function systemLang() {
  const l = (navigator.languages && navigator.languages[0]) || navigator.language || 'en';
  return l.toLowerCase().startsWith('ja') ? 'ja' : 'en';
}
if (settings.ui_lang !== 'ja' && settings.ui_lang !== 'en') {
  settings.ui_lang = systemLang();
  if (settings.ui_lang === 'en') settings.name_lang = 'en';
}
function saveSettings() { try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)); } catch (e) {} }
function savedBranch() { const b = localStorage.getItem(BRANCH_KEY); return SX.BRANCHES.includes(b) ? b : 'master'; }
function saveBranch(b) { try { localStorage.setItem(BRANCH_KEY, b); } catch (e) {} }
const BRANCH_JA = { master: '安定版(master)', dev: '開発版(dev)' };

// 画面の言葉の英訳(i18n_en.json と、ブラウザ版で足した i18n_en_web.json)
let I18N_EN = {};
let GAME_NAMES_JA = {};
let GAME_ORDER = {};
function T(text, ...args) {
  if (settings.ui_lang === 'en' && I18N_EN[text] !== undefined) text = I18N_EN[text];
  args.forEach((a, i) => { text = text.split('{' + i + '}').join(String(a)); });
  return text;
}
RV.T = T;

function bumpVersion() { stateVersion[0] += 1; }

const KIND_JA = { cue: '単音', pattern: 'パターン', keepTheBeat: 'キープザビート',
                  randomCue: 'ランダム', equidistant: '等間隔',
                  pitchBenderEntity: 'ピッチベンダー', subtitleEntity: '字幕',
                  shakeEntity: '画面揺れ', endEntity: 'リミックスの終わり', tapeMeasure: '目盛り' };
const NOTE_JA = ['ド', 'ド#', 'レ', 'レ#', 'ミ', 'ファ', 'ファ#', 'ソ', 'ソ#', 'ラ', 'ラ#', 'シ'];

// 登場順の並び位置。定義に無ければ大きい値(=末尾)
function orderIndex(gm) {
  const key = gm._custom ? 'custom' : (gm.series || '');
  const lst = GAME_ORDER[key] || [];
  const m = (gm.name || '').match(/^(.*?)(\s*\(.*\))?$/);
  let base = m[1].trim();
  for (const suf of [' 2', ' Tempo Up!']) if (base.endsWith(suf)) base = base.slice(0, -suf.length).trim();
  const i = lst.indexOf(base);
  return i >= 0 ? i : lst.length + 500;
}

// 英語ゲーム名を日本語名に変換。無ければ null
function jpGameName(enName) {
  if (Object.prototype.hasOwnProperty.call(GAME_NAMES_JA, enName)) return GAME_NAMES_JA[enName];
  const m = enName.match(/^(.*?)(\s*\(.*\))?$/);
  const base = m[1].trim();
  let suffix = (m[2] || '').trim();
  let extra = '', jp;
  if (Object.prototype.hasOwnProperty.call(GAME_NAMES_JA, base)) jp = GAME_NAMES_JA[base];
  else {
    let b = base;
    if (b.endsWith(' Tempo Up!')) { b = b.slice(0, -10).trim(); extra = ' テンポアップ'; }
    else if (b.endsWith(' 2')) { b = b.slice(0, -2).trim(); extra = ' 2'; }
    jp = Object.prototype.hasOwnProperty.call(GAME_NAMES_JA, b) ? GAME_NAMES_JA[b] : undefined;
    if (jp === undefined) return null;
  }
  if (suffix) {
    suffix = suffix.replace('(Megamix)', '(ベスト+)').replace('(Fever)', '(みんなの)')
      .replace('(Remix ', '(リミックス ').replace('(2 Players)', '(2人プレイ)')
      .replace('(DS Remixes)', '(DSのリミックス)').replace('(Original L/R Balance)', '(元の左右バランス)');
  }
  return jp + extra + (suffix ? ' ' + suffix : '');
}

function displayGameName(gm) {
  const en = gm.name !== undefined ? gm.name : gm.id;
  const name = settings.name_lang === 'en' ? en : (jpGameName(en) || en);
  const lang = langLabel(gm);
  return lang ? `${name}(${lang})` : name;
}

// RHRE準拠: repitchableなキューを含むものだけ音程変更できる
function canRepitch(obj) {
  if (obj === null || obj === undefined) return false;
  if (obj.type === 'pitchBenderEntity') return true;
  if (obj.type === 'cue') return !!obj.repitchable;
  if (obj.repitchable) return true;
  for (const p of (obj.cues || [])) {
    const child = db.resolve(String(p.id).split('*').join(obj._game));
    if (child !== null && child.type === 'cue' && child.repitchable) return true;
  }
  return false;
}
// RHRE準拠: 伸縮できるエンティティか
function isStretchable(obj) {
  if (obj === null || obj === undefined) return false;
  if (obj.type === 'pitchBenderEntity' || obj.type === 'keepTheBeat') return true;
  return !!obj.stretchable;
}

// ユーザーが入力した名前を安全なファイル名にする
function safeFilename(name, def, ext) {
  name = (name || '').trim().replace(/[\\/:*?"<>|\r\n\t]/g, '').replace(/^[. ]+|[. ]+$/g, '');
  if (!name) name = def;
  if (Array.from(name).length > 80) name = Array.from(name).slice(0, 80).join('');
  if (name.toLowerCase().endsWith('.' + ext)) name = name.slice(0, -(ext.length + 1));
  return name + '.' + ext;
}

// 秒をおおよその拍に直す(読み上げ用。テンポ変更にも追随する)
function beatOf(sec) {
  if (remix === null) return 0.0;
  let lo = 0.0, hi = 1.0, found = false;
  for (let i = 0; i < 40; i++) {
    if (remix.tempo.beatsToSeconds(hi) >= sec) { found = true; break; }
    lo = hi; hi = hi * 2;
  }
  if (!found) return pyRound(hi, 3);
  if (sec <= 0) return pyRound(sec * remix.tempo.changes[0].bpm / 60.0, 3);
  for (let i = 0; i < 40; i++) {
    const mid = (lo + hi) / 2;
    if (remix.tempo.beatsToSeconds(mid) < sec) lo = mid; else hi = mid;
  }
  return pyRound((lo + hi) / 2, 3);
}

function swingLabel(t) {
  if (t.swing_ratio <= 50) return '';
  const names = { 60: '弱スイング', 67: 'シャッフル', 72: '強スイング', 75: '付点' };
  const nm = names[t.swing_ratio] ? T(names[t.swing_ratio]) : `${t.swing_ratio}%`;
  const unit = t.swing_division >= 1.0 ? T('8分') : T('16分');
  return T(' スイング:{0}({1})', nm, unit);
}

function noteName(obj, semitone) {
  const written = (obj && obj.type === 'cue') ? (obj.writtenPitch || 0) : 0;
  return T(NOTE_JA[(((semitone + written) % 12) + 12) % 12]);
}

// ---------------------------------------------------------------- 状態のスナップショット(アンドゥ)
const clone = x => JSON.parse(JSON.stringify(x));
function snapshot() {
  return {
    entities: remix.entities.map(e => Object.assign({}, e, { extra: clone(e.extra || {}) })),
    tempos: clone(remix.tempo.ordered()),
    volumes: clone(remix.music_volumes),
    sfx_volumes: clone(remix.sfx_volumes || []),
    music_start: remix.music_start_sec,
    music_trim: remix.music_trim_sec || 0.0,
    time_signatures: clone(remix.time_signatures || []),
    track_count: remix.track_count,
  };
}
function restore(s) {
  remix.entities = s.entities.map(e => Object.assign({}, e, { extra: clone(e.extra || {}) }));
  if (s.tempos.length) remix.tempo.changes = clone(s.tempos);
  remix.music_volumes = clone(s.volumes);
  remix.sfx_volumes = clone(s.sfx_volumes || []);
  remix.music_start_sec = s.music_start;
  remix.music_trim_sec = s.music_trim || 0.0;
  remix.time_signatures = clone(s.time_signatures || []);
  remix.track_count = s.track_count !== undefined ? s.track_count : remix.track_count;
  remix.dirty = true;
}
function pushUndo() {
  undoStack.push(snapshot());
  if (undoStack.length > 100) undoStack.shift();
  redoStack.length = 0;
  bumpVersion();
}

// ---------------------------------------------------------------- ゲーム/オブジェクト一覧
function gameHasSound(gm) {
  if ('_has_sound' in gm) return gm._has_sound;
  let hs = gm.objects.some(o => o.type === 'cue' && db.soundPath(o._fullId));
  hs = hs || gm.id === 'specialVfx';
  gm._has_sound = hs;
  return hs;
}
function baseGameId(gm) {
  if (gm._custom) return gm.id;
  return gm.id.replace(/(?<=[A-Za-z0-9])(En|Es|Fr|Ja|Ko|De|It|Pt|Nl|Ru)$/, '');
}
const LANG_JA = { ja: '日本語', en: '英語', de: 'ドイツ語', es: 'スペイン語', fr: 'フランス語', it: 'イタリア語',
                  ko: '韓国語', pt: 'ポルトガル語', nl: 'オランダ語', ru: 'ロシア語' };
const LANG_ORDER = ['ja', 'en', 'de', 'es', 'fr', 'it', 'ko', 'pt', 'nl', 'ru'];
const variants = new Map(), variantOf = new Map();

function cmpTuple(a, b) {
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const x = a[i], y = b[i];
    if (Array.isArray(x)) { const c = cmpTuple(x, y); if (c) return c; continue; }
    if (x < y) return -1;
    if (x > y) return 1;
  }
  return 0;
}

function buildVariants() {
  variants.clear(); variantOf.clear();
  const want = settings.sfx_lang || 'ja';
  const groups = new Map();
  for (const gm of Object.values(db.games)) {
    if (!gameHasSound(gm)) continue;
    const bid = baseGameId(gm);
    if (!groups.has(bid)) groups.set(bid, []);
    groups.get(bid).push(gm);
  }
  const pref = gm => {
    const lang = gm.language || '';
    if (lang === want) return [0, 0];
    if (lang === 'ja') return [1, 0];
    if (lang === 'en' || gm.groupDefault) return [2, 0];
    return [3, LANG_ORDER.includes(lang) ? LANG_ORDER.indexOf(lang) : 99];
  };
  for (const [bid, gs] of groups) {
    gs.sort((a, b) => cmpTuple([pref(a), a.id], [pref(b), b.id]));
    variants.set(bid, gs);
    for (const gm of gs) variantOf.set(gm.id, bid);
  }
}
function gameVariants(gm) {
  const vs = variants.get(variantOf.get(gm.id) || '') || [];
  return vs.length > 1 ? vs : [];
}
function langLabel(gm) {
  const vs = gameVariants(gm);
  if (!vs.length || vs[0].id === gm.id) return '';
  const l = gm.language || '';
  return T(LANG_JA[l] !== undefined ? LANG_JA[l] : l);
}

function sortedGames() {
  const byPlay = settings.order_mode === 'play';
  const seriesOrder = { tengoku: 1, ds: 2, fever: 3, megamix: 4, groove: 5, other: 6, side: 7 };
  const key = gm => {
    const lang = gm.language || '';
    const pref = lang === 'ja' ? 0 : ((gm.groupDefault || lang === '' || lang === 'en') ? 1 : 2);
    const order = gm._custom ? 8 : (seriesOrder[gm.series || ''] || 9);
    const nm = normalize(gm.group || gm.name || '');
    return [order, byPlay ? orderIndex(gm) : nm, nm, pref];
  };
  const games = Object.values(db.games).map(gm => [key(gm), gm]);
  games.sort((a, b) => cmpTuple(a[0], b[0]));
  const seen = new Set();
  const out = [];
  for (const [, gm] of games) {
    if (!gameHasSound(gm)) continue;
    const bid = baseGameId(gm);
    if (seen.has(bid)) continue;
    seen.add(bid);
    const vs = variants.get(bid);
    out.push(vs ? vs[0] : gm);
  }
  return out;
}

// 別の言語版のゲームから、objに当たるオブジェクトを探す(IDの接尾辞で、無ければ名前で)
function sameObjectIn(game, obj) {
  if (!game || !obj) return null;
  const suffix = obj._fullId.slice(obj._game.length);
  const hit = db.objects[game.id + suffix];
  if (hit !== undefined) return hit;
  const name = obj.name || '';
  if (!name) return null;
  const srcGame = db.games[obj._game];
  if (!srcGame) return null;
  if (srcGame.objects.filter(o => (o.name || '') === name).length !== 1) return null;
  const cands = game.objects.filter(o => (o.name || '') === name);
  return cands.length === 1 ? cands[0] : null;
}

function gameObjects(game, includeCues) {
  const objs = game.objects.filter(o => o.type !== 'musicDistortEntity' && o.type !== 'textureEntity');
  const patterns = objs.filter(o => o.type !== 'cue');
  if (includeCues || !patterns.length) return patterns.concat(objs.filter(o => o.type === 'cue'));
  return patterns;
}

const SPECIAL_NAMES_JA = { 'Subtitle': '字幕', 'Song Title': '曲名の表示', 'Song Artist': 'アーティスト名の表示',
  'Shake Screen': '画面を揺らす', 'End Remix': 'リミックスの終わり(End Remix)', 'Pitch Bend': 'ピッチベンド',
  'Tape Measure': '目盛り', 'Game Change': 'ゲーム切り替えの合図', 'silence': '無音' };
function objDisplayName(obj) {
  const name = obj.name !== undefined ? obj.name : '?';
  if (settings.name_lang !== 'en' && (obj._game === 'specialVfx' || obj._game === 'special')) {
    return SPECIAL_NAMES_JA[name] !== undefined ? SPECIAL_NAMES_JA[name] : name;
  }
  return name;
}
function objInfo(obj) {
  return { id: obj._fullId, name: objDisplayName(obj), kind: T(KIND_JA[obj.type] || obj.type),
           dur: pyRound(defaultDuration(obj), 3) };
}

function entityInfo(i, e) {
  const obj = db.resolve(e.datamodel);
  let name = obj ? objDisplayName(obj) : e.datamodel;
  const game = (obj && db.games[obj._game]) ? displayGameName(db.games[obj._game]) : '';
  const extra = e.extra || {};
  const hasSub = Object.prototype.hasOwnProperty.call(extra, 'subtitle');
  if ((obj === null || obj.type === 'subtitleEntity') && hasSub) {
    name = `${obj ? objDisplayName(obj) : T('字幕')}: ${extra.subtitle || T('(文字なし)')}`;
  } else if (obj !== null && obj.type === 'subtitleEntity') {
    name = `${objDisplayName(obj)}: ${T('(文字なし)')}`;
  }
  const isText = (obj !== null && obj.type === 'subtitleEntity') || hasSub;
  return { index: i, uid: e.uid, beat: e.beat, track: e.track + 1, width: e.width, span: remix.entitySpan(e),
           name: name, game: game, gameId: obj ? obj._game : '', known: obj !== null,
           stretch: isStretchable(obj), repitch: canRepitch(obj), text: isText,
           kind: obj ? (obj.type || '') : '', semitone: e.semitone, stop: !!e.stop_at_end, volume: e.volume };
}

const waveformCache = { key: null, data: null };
async function musicWaveform() {
  if (remix.music_bytes === null) return { present: false };
  const trim = Math.max(remix.music_trim_sec || 0.0, 0.0);
  const key = remix.music_bytes.length + '|' + remix.music_name + '|' + trim;
  if (waveformCache.key !== key) {
    let buf = null;
    try { buf = await audio.loadMusic(remix); } catch (e) { buf = null; }
    if (!buf) return { present: false };
    const t0 = int(trim * SR);
    const step = int(SR * 0.01);
    const n = Math.floor(Math.max(buf.length - t0, 0) / step);
    const peaks = new Float32Array(n);
    let top = 0;
    for (let k = 0; k < n; k++) {
      let m = 0;
      for (let i = t0 + k * step, j = i + step; i < j; i++) {
        const a = Math.abs(buf.L[i]), b = Math.abs(buf.R[i]);
        if (a > m) m = a;
        if (b > m) m = b;
      }
      peaks[k] = m;
      if (m > top) top = m;
    }
    if (!n) top = 1.0;
    const div = top || 1.0;
    waveformCache.key = key;
    waveformCache.data = Array.from(peaks, v => int(Math.min(Math.max(v / div * 255, 0), 255)));
  }
  return { present: true, start_sec: remix.music_start_sec, step: 0.01, name: remix.music_name, peaks: waveformCache.data };
}

function fixedWidthsNote() {
  const n = remix.fixed_widths || 0;
  if (!n) return '';
  remix.dirty = true;
  bumpVersion();
  return T('。{0}個のパターンの長さが以前の版の計算違いで違う長さで保存されていたので、' +
           'RHREと同じ長さに直しました。保存し直すとRHREでも正しい速さで鳴ります', n);
}

function entitiesByUids(text) {
  const want = new Set();
  for (const part of String(text || '').split(',')) { const v = Number(part); if (part.trim() !== '' && Number.isInteger(v)) want.add(v); }
  return remix.entities.filter(e => want.has(e.uid));
}

const bshow = x => fmtG(pyRound(Number(x), 3));
const snapBeat = (x, grid) => { grid = grid || 48; return pyRound(pyRound(Number(x) * grid, 0) / grid, 4); };

function findFreeTrack(beat, width) {
  for (let track = 0; track < remix.track_count; track++) {
    let ok = true;
    for (const e of remix.entities) if (e.track === track && e.beat < beat + width && beat < e.beat + e.width) { ok = false; break; }
    if (ok) return track;
  }
  return 0;
}

// ---------------------------------------------------------------- 音を用意する
// 鳴らす前に、要る効果音をダウンロード・デコードしておく(エンジンの計算は同期で、用意済みの音を使う)
// pinTag: 用意した音をキャッシュに残しておく名札(編集中のリミックスは 'remix'、試聴は使い終わったら外す)
async function prepareRemix(r, progress, pinTag) {
  if (r.music_bytes !== null) { try { await audio.loadMusic(r); } catch (e) { /* 鳴らせない音楽は飛ばす */ } }
  const events = [];
  for (const e of r.entities) for (const ev of audio.expandEntity(r, e)) events.push(ev);
  return audio.prepareEvents(r.tempo, events, progress, pinTag === undefined ? (r === remix ? 'remix' : null) : pinTag);
}

// WAV(16bit 左右)を作る
function wavBytes(buf) {
  const pcm = E.toPcm16(buf);
  const out = new Uint8Array(44 + pcm.byteLength);
  out.set(E.wavHeader(buf.length), 0);
  out.set(new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength), 44);
  return out;
}

// 末尾の無音を切る(試聴用)
function trimTail(total) {
  let last = -1;
  for (let i = total.length - 1; i >= 0; i--) {
    if (Math.abs(total.L[i]) > 1e-4 || Math.abs(total.R[i]) > 1e-4) { last = i; break; }
  }
  if (last < 0) return total;
  return E.sliceBuf(total, 0, Math.min(int(last + 0.25 * SR), total.length));
}

function previewParams(atBeat) {
  const bpm = remix ? pyRound(remix.tempo.bpmAt(atBeat), 0) : 120.0;
  let sr = 50, sd = 1.0;
  const changes = remix ? remix.tempo.ordered() : [];
  if (changes.length) {
    let ch = changes[0];
    for (const c of changes) if (c.beat <= atBeat + 1e-9) ch = c;
    sr = ch.swing_ratio; sd = ch.swing_division;
  }
  return [bpm, sr, sd];
}

// 試聴の音({L, R, length})。オブジェクトID か "stored:..."(保存したパターン)
async function previewBuffer(oid, atBeat) {
  const [bpm, sr, sd] = previewParams(atBeat);
  const key = `${oid}|${bpm}|${sr}|${sd}|${audio.normalize ? 1 : 0}`;
  if (previewCache.has(key)) return previewCache.get(key);
  const tmp = new Remix(db);
  tmp.tempo.changes = [TempoChange(0.0, bpm, 0.0, sr, sd)];
  if (oid.startsWith('stored:')) {
    const p = ED.getPattern(db, oid);
    if (!p) return null;
    tmp.track_count = Math.max(p.tracks, 1);
    ED.placeNodes(tmp, db, p.nodes, 0.0);
  } else {
    const obj = db.resolve(oid);
    if (obj === null) return null;
    tmp.add(obj, 0.0);
  }
  const tag = 'preview:' + key;
  let total;
  try {
    await prepareRemix(tmp, null, tag);
    total = audio.render(tmp, 0.0)[0];
  } finally { audio.unpin(tag); }
  const data = trimTail(E.sliceBuf(total, int(audio._pad_sec * SR)));
  if (previewCache.size > 300) previewCache.clear();
  previewCache.set(key, data);
  return data;
}

// 表示中の一覧を裏で先読みする(1つずつ、間を空けて)
let warmQueue = [];
let warming = false;
function requestWarm(ids, atBeat) {
  warmQueue = ids.map(id => [id, atBeat]);
  if (!warming) warmLoop();
}
async function warmLoop() {
  warming = true;
  try {
    while (warmQueue.length) {
      const [id, b] = warmQueue.shift();
      try { await previewBuffer(id, b); } catch (e) { /* 次へ */ }
      await new Promise(r => setTimeout(r, 100));
    }
  } finally { warming = false; }
}

// ---------------------------------------------------------------- プレイヤーに渡す音の出どころ
// {n: 全体のサンプル数, read(a, b) -> {L, R, length}}
async function openSource(url, progress) {
  await ready;
  const u = new URL(url, location.href);
  const q = Object.fromEntries(u.searchParams);
  if (u.pathname.endsWith('/api/preview_obj')) {
    const buf = await previewBuffer(q.id || '', Number(q.beat || 0));
    if (!buf) throw new Error('not found');
    return { n: buf.length, read: (a, b) => E.sliceBuf(buf, a, b) };
  }
  if (u.pathname.endsWith('/api/stream')) {
    const fromBeat = Number(q.from || 0);
    const metro = q.metro === '1';
    // 編集中に読み込みが終わることもあるので、終わった時点の内容で足りない音があればもう一度
    for (let tries = 0; tries < 3; tries++) {
      const v = stateVersion[0];
      await prepareRemix(remix, progress);
      if (v === stateVersion[0]) break;
    }
    const make = () => {
      let ticks = [];
      if (metro) ticks = ED.metronomeTicks(remix.time_signatures || [], fromBeat, remix.endBeat() + 4096);
      return audio.prepareStream(remix, fromBeat, ticks);
    };
    let mx = make();
    let pos = 0;
    return {
      n: mx.n,
      read(a, b) {
        if (a < pos) mx = make();      // 巻き戻したときは作り直す(鳴り終わった音の控えは捨てているため)
        pos = b;
        return mx.window(a, b);
      },
    };
  }
  throw new Error('unknown source');
}

// ---------------------------------------------------------------- 効果音データベース
function customIconFor(gid) { return customIcons[gid] || ''; }
function iconUrl(gid) {
  const gm = db.games[gid];
  if (!gm) return '';
  if (gm._custom) return customIconFor(gid);
  const p = gm._dir + '/icon.png';
  if (!db.files.has(p) || !dbIndex) return '';
  return SX.fileUrls(dbIndex, p.slice(3))[0];
}

async function loader(path) {
  if (path.startsWith('db/')) {
    if (!dbIndex) throw new Error(path);
    return SX.fetchDbFile(dbIndex, path.slice(3));
  }
  const m = path.match(/^custom\/([^/]+)\/(.*)$/);
  if (m) return SX.readCustomFile(m[1], m[2]);
  throw new Error(path);
}

let customSummary = { games: 0, roots: 0 };
async function loadDatabase(branch, status) {
  let idx = null, games = [];
  dbError = '';
  try {
    idx = await SX.loadIndex(branch, status);
    games = await SX.loadGameData(idx, status);
  } catch (e) {
    idx = null;
    dbError = String((e && e.message) || e);
  }
  const roots = [];
  const files = new Set();
  if (idx) {
    roots.push({ prefix: 'db/games', custom: false, games: games });
    for (const p of Object.keys(idx.paths)) if (p.startsWith('games/')) files.add('db/' + p);
  }
  let croots = [];
  try { croots = await SX.customRoots(); } catch (e) { croots = []; }
  croots = croots.filter(r => r.kind !== 'compat').concat(croots.filter(r => r.kind === 'compat'));
  for (const k of Object.keys(customIcons)) { URL.revokeObjectURL(customIcons[k]); delete customIcons[k]; }
  let ncustom = 0;
  for (const r of croots) {
    const gs = await SX.customGameData(r);
    ncustom += gs.length;
    roots.push({ prefix: 'custom/' + r.id, custom: true, games: gs });
    for (const rel of r.files) files.add('custom/' + r.id + '/' + rel);
  }
  customSummary = { games: ncustom, roots: croots.length };
  db.load(roots, idx ? idx.version : -1);
  db.files = files;
  db.missing = !idx;
  dbIndex = idx;
  for (const gid of Object.keys(db.games)) {
    const gm = db.games[gid];
    const jp = jpGameName(gm.name || '');
    if (jp) db.aliases[gid] = jp;
    if (gm._custom && files.has(gm._dir + '/icon.png')) {
      const m = gm._dir.match(/^custom\/([^/]+)\/(.*)$/);
      try {
        const blob = await kv.get('customfile:' + m[1] + '/' + m[2] + '/icon.png');
        if (blob) customIcons[gid] = URL.createObjectURL(blob);
      } catch (e) {}
    }
  }
  buildVariants();
  if (audio) audio.cacheClear();
  previewCache.clear();
  return Object.keys(db.games).length;
}
function currentBranch() { return dbIndex ? dbIndex.branch : savedBranch(); }
function dbGameCount() { return Object.values(db.games).filter(gm => !gm._custom).length; }

// 「最新にする」: 目録を取り直し、そのブランチの効果音を全部ダウンロードしておく(オフラインでも使えるように)
const dbSetup = { state: 'idle', percent: 0, message: '', error: '' };
const dbSet = (state, percent, message, error) => Object.assign(dbSetup, { state, percent: int(percent), message, error: error || '' });
async function downloadDatabase(branch) {
  try {
    dbSet('running', 0, T('準備しています'));
    const idx = await SX.loadIndex(branch, msg => dbSet('running', 1, msg));
    const games = await SX.loadGameData(idx, msg => dbSet('running', 2, msg));
    const list = Object.keys(idx.paths).filter(p => /^games\/.+\.(ogg|wav|mp3|png)$/i.test(p));
    let done = 0, i = 0, failed = 0, last = 0;
    dbSet('running', 3, T('効果音データベースをダウンロードしています'));
    const worker = async () => {
      while (i < list.length) {
        const p = list[i++];
        try {
          if (!(await SX.hasCached(idx, p))) await SX.fetchDbFile(idx, p);
        } catch (e) { failed++; }
        done++;
        const val = 3 + done / list.length * 95;
        if (val - last >= 1) { last = val; dbSet('running', val, T('ダウンロード中 {0}パーセント', int(val))); }
      }
    };
    await Promise.all(Array.from({ length: 8 }, worker));
    if (failed > list.length / 2) throw new Error(T('ダウンロードに失敗しました'));
    saveBranch(branch);
    const n = games.length;
    dbSet('done', 100, T('効果音データベース{0}の用意ができました。第{1}版、{2}ゲームです。このページを読み込み直すと使えます。',
                         T(BRANCH_JA[branch]), idx.version, n));
  } catch (e) {
    dbSet('error', 0, T('ダウンロードに失敗しました'), String((e && e.message) || e));
  }
}

function humanSize(n) {
  if (n >= 1024 ** 3) return pyFixed(n / 1024 ** 3, 1) + 'GB';
  if (n >= 1024 ** 2) return pyFixed(n / 1024 ** 2, 0) + 'MB';
  return pyFixed(n / 1024, 0) + 'KB';
}

// ---------------------------------------------------------------- 自動保存(IndexedDB)
const AUTOSAVE_INTERVAL = 20000;
const autosave = { found: null, saved_version: -1, time: 0 };
const pad2 = n => (n < 10 ? '0' : '') + n;

async function autosaveFound() {
  let meta;
  try { meta = await kv.get('autosave:meta'); } catch (e) { return null; }
  if (!meta || !meta.entities) return null;
  if (!(await kv.get('autosave:file'))) return null;
  const lt = new Date((meta.time || 0) * 1000);
  meta.when = T('{0}月{1}日 {2}時{3}分', lt.getMonth() + 1, lt.getDate(), lt.getHours(), pad2(lt.getMinutes()));
  return meta;
}
async function remixZip(r) {
  return RV.zip.writeZip(await r.buildTree(musicForRhre));
}
async function autosaveWrite() {
  const keep = remix.file_path;
  const version = stateVersion[0];
  const bytes = await remixZip(remix);
  const old = await kv.get('autosave:file');
  if (old) await kv.set('autosave:prev', old);    // 1つ前の控えも残しておく
  await kv.set('autosave:file', bytes);
  autosave.saved_version = version;
  autosave.time = Date.now() / 1000;
  await kv.set('autosave:meta', { time: autosave.time, entities: remix.entities.length, path: keep || '',
                                  name: keep ? splitExt(keep.split('/').pop())[0] : '', music: remix.music_name || '' });
}
async function autosaveClear() {
  for (const k of ['autosave:file', 'autosave:prev', 'autosave:meta']) { try { await kv.del(k); } catch (e) {} }
  autosave.found = null;
  autosave.saved_version = stateVersion[0];
}
let autosaving = false;
async function autosaveTick() {
  if (autosaving || !remix || !remix.entities.length || stateVersion[0] === autosave.saved_version) return;
  autosaving = true;
  try { await autosaveWrite(); } catch (e) { console.warn('自動保存に失敗しました', e); }
  finally { autosaving = false; }
}

// ---------------------------------------------------------------- RHREで開ける音楽にする
// RHRE は mp3・ogg・wav しか読めない。それ以外は WAV にして入れる(Python版は ffmpeg で mp3 にする)
async function musicForRhre(data, name) {
  if (!data || !data.length) return [data, name];
  const [base, ext] = splitExt(name || 'music');
  if (RHRE_MUSIC_EXTS.includes(ext.toLowerCase())) return [data, name];
  try {
    const buf = await audio.loadMusic(remix);
    if (!buf) return [data, name];
    return [wavBytes(buf), base + '.wav'];
  } catch (e) { return [data, name]; }
}

// ---------------------------------------------------------------- 応答
function json(obj, status) {
  return new Response(JSON.stringify(obj), { status: status || 200, headers: { 'Content-Type': 'application/json; charset=utf-8' } });
}
function notFound() { return new Response('not found', { status: 404, headers: { 'Content-Type': 'text/plain' } }); }
function attachment(bytes, ctype, filename, extra) {
  return new Response(bytes, { status: 200, headers: Object.assign({
    'Content-Type': ctype,
    'Content-Disposition': `attachment; filename="remix"; filename*=UTF-8''` + encodeURIComponent(filename) }, extra || {}) });
}
const bodyText = body => new TextDecoder('utf-8').decode(body || new Uint8Array(0));
const qf = (q, k, d) => (q[k] !== undefined ? Number(q[k]) : d);
const qi = (q, k, d) => (q[k] !== undefined ? int(Number(q[k])) : d);
const has = (q, k) => q[k] !== undefined;

const routes = {};
const R = (path, fn) => { routes[path] = fn; };

R('/api/ping', () => ({ ok: true }));

R('/api/games', () => ({
  autosave: autosave.found,
  opened_name: remix.file_path ? splitExt(remix.file_path.split('/').pop())[0] : '',
  name_lang: settings.name_lang || 'ja',
  order_mode: settings.order_mode || 'name',
  show_cues: settings.show_cues !== undefined ? settings.show_cues : true,
  volume_normalize: settings.volume_normalize !== undefined ? settings.volume_normalize : true,
  auto_select: settings.auto_select !== undefined ? settings.auto_select : true,
  sfx_lang: settings.sfx_lang || 'ja',
  games: sortedGames().map(gm => ({
    id: gm.id,
    name: displayGameName(gm),
    series: gm._custom ? T('カスタム') : T(SERIES_JA[gm.series || ''] || ''),
    langs: gameVariants(gm).map(v => ({ id: v.id, label: T(LANG_JA[v.language || ''] !== undefined ? LANG_JA[v.language || ''] : (v.language || '?')) })),
  })).concat([{ id: ED.STORED_GAME_ID, name: T('保存したパターン'), series: T('自分のパターン'), langs: [], stored: true }]),
}));

R('/api/objects', q => {
  if (q.game === ED.STORED_GAME_ID) {
    return { objects: ED.listPatterns(db).map(p => ({ id: p.id, name: p.name !== '名前なし' ? p.name : T('名前なし'),
      kind: T('保存パターン({0})', p.source), dur: p.dur, own: p.own, count: p.count })) };
  }
  const game = db.games[q.game || ''];
  if (!game) return { objects: [] };
  const objs = gameObjects(game, q.cues === '1');
  requestWarm(objs.map(o => o._fullId), qf(q, 'beat', 0));
  return { objects: objs.map(objInfo) };
});

R('/api/place', q => {
  const id = q.id || '';
  if (id.startsWith('stored:')) {
    const p = ED.getPattern(db, id);
    if (!p) return { message: T('保存したパターンが見つかりません'), index: -1 };
    const beat = snapBeat(q.beat || 0);
    pushUndo();
    const prefer = has(q, 'track') ? int(Number(q.track)) : null;
    const added = ED.placeNodes(remix, db, p.nodes, beat, prefer);
    return { message: T('配置。保存パターン{0}、{1}個、拍{2}、トラック{3}から', p.name, added.length, bshow(beat),
                        Math.min(...added.map(e => e.track)) + 1),
             index: remix.entities.indexOf(added[0]), uids: added.map(e => e.uid) };
  }
  const obj = db.resolve(id);
  if (obj === null) return { message: T('パターンが見つかりません'), index: -1 };
  const beat = snapBeat(q.beat || 0);
  const width = defaultDuration(obj);
  let track = findFreeTrack(beat, width);
  if (has(q, 'track')) {
    const want = Math.max(0, Math.min(int(Number(q.track)), remix.track_count - 1));
    if (!remix.entities.some(e => e.track === want && e.beat < beat + width && beat < e.beat + e.width)) track = want;
  }
  pushUndo();
  const e = remix.add(obj, beat, track);
  const idx = remix.entities.indexOf(e);
  if (obj.type === 'subtitleEntity') {
    e.extra = { subtitle: '', subtitleType: obj.subtitleType || 'subtitle' };
    return { message: T('{0}を置きました。拍{1}、トラック{2}。Wキーで文字を入力します', objDisplayName(obj), bshow(beat), track + 1),
             index: idx, uids: [e.uid] };
  }
  return { message: T('配置。{0}、拍{1}、トラック{2}', obj.name !== undefined ? obj.name : '?', bshow(beat), track + 1), index: idx };
});

function entAt(q) {
  const i = qi(q, 'index', -1);
  return (i >= 0 && i < remix.entities.length) ? i : -1;
}

R('/api/nudge', q => {
  const i = entAt(q);
  if (i < 0) return { message: T('その番号はありません'), index: -1 };
  const e = remix.entities[i];
  pushUndo();
  e.beat = Math.max(0.0, snapBeat(e.beat + qf(q, 'dbeat', 0)));
  e.track = Math.max(0, Math.min(e.track + qi(q, 'dtrack', 0), remix.track_count - 1));
  remix.sortEntities();
  remix.dirty = true;
  return { message: T('拍{0}、トラック{1}', bshow(e.beat), e.track + 1), index: remix.entities.indexOf(e) };
});

R('/api/list', () => {
  const trim = remix.music_trim_sec || 0;
  return {
    entities: remix.entities.map((e, i) => entityInfo(i, e)),
    tempos: remix.tempo.ordered().map(t => ({ beat: t.beat, bpm: t.bpm, swing: swingLabel(t), width: t.width })),
    music: (remix.music_name || T('なし')) + T('(開始位置{0}秒 = 拍{1}', fmtG(remix.music_start_sec), fmtG(beatOf(remix.music_start_sec)))
           + (trim > 0 ? T('、無音カット{0}秒', pyFixed(trim, 2)) : '') + ')',
    sfx_volumes: (remix.sfx_volumes || []).slice().sort((a, b) => (a.beat || 0) - (b.beat || 0)),
    music_volumes: remix.music_volumes.slice().sort((a, b) => (a.beat || 0) - (b.beat || 0)),
    swing_ratio: remix.tempo.changes.length ? remix.tempo.changes[0].swing_ratio : 50,
    swing_div: remix.tempo.changes.length ? remix.tempo.changes[0].swing_division : 1.0,
    version: stateVersion[0],
    autosave_ago: autosave.time ? (Date.now() / 1000 - autosave.time) : -1,
    track_count: remix.track_count,
    time_signatures: remix.time_signatures,
    metronome: !!settings.metronome,
    end_beat: remix.endBeat(),
  };
});

R('/api/resize', q => {
  const i = entAt(q);
  const dw = qf(q, 'dwidth', 0);
  if (i < 0) return { message: T('エンティティが選択されていません'), index: -1 };
  const e = remix.entities[i];
  const obj = db.resolve(e.datamodel);
  if (!isStretchable(obj)) return { message: T('このエンティティは伸縮できません'), index: i };
  pushUndo();
  e.width = Math.max(0.125, snapBeat(e.width + dw));
  remix.dirty = true;
  return { message: obj.type === 'equidistant' ? T('間隔{0}拍', bshow(e.width)) : T('長さ{0}拍', bshow(e.width)), index: i };
});

R('/api/entvolume', q => {
  const i = entAt(q);
  const delta = qi(q, 'delta', 0);
  if (i < 0) return { message: T('エンティティが選択されていません'), index: -1 };
  const e = remix.entities[i];
  pushUndo();
  e.volume = Math.max(0, Math.min(200, e.volume + delta));
  remix.dirty = true;
  return { message: T('音量{0}パーセント', e.volume), index: i };
});

R('/api/stopatend', q => {
  const i = entAt(q);
  if (i < 0) return { message: T('エンティティが選択されていません'), index: -1 };
  const e = remix.entities[i];
  pushUndo();
  e.stop_at_end = !e.stop_at_end;
  remix.dirty = true;
  return { message: e.stop_at_end ? T('終わりで音を止めます') : T('終わりで音を止めません(最後まで鳴らす)'), index: i };
});

R('/api/entity_lang', q => {
  const i = entAt(q);
  const dr = qi(q, 'dir', 1) >= 0 ? 1 : -1;
  if (i < 0) return { message: T('エンティティが選択されていません'), index: -1 };
  const e = remix.entities[i];
  const obj = db.resolve(e.datamodel);
  const game = obj ? (db.games[obj._game] || null) : null;
  const vs = game ? gameVariants(game) : [];
  if (obj === null || vs.length < 2) {
    return { message: T('このエンティティに他の言語版はありません。') + (game ? displayGameName(game) : ''), index: i };
  }
  let at = Math.max(0, vs.findIndex(v => v.id === obj._game));
  let target = null;
  for (let k = 0; k < vs.length - 1; k++) {
    at = (((at + dr) % vs.length) + vs.length) % vs.length;
    const cand = sameObjectIn(vs[at], obj);
    if (cand !== null) { target = [vs[at], cand]; break; }
  }
  if (target === null) {
    return { message: T('他の言語版に同じキューがありません。このゲームは言語ごとにキューの名前が違います({0})。' +
                        'Lキーでその言語版の一覧を開いて選び直してください', displayGameName(game)), index: i };
  }
  const [v, cand] = target;
  pushUndo();
  e.datamodel = cand._fullId;
  remix.dirty = true;
  const label = T(LANG_JA[v.language || ''] !== undefined ? LANG_JA[v.language || ''] : (v.language || '?'));
  return { message: T('{0}版にしました。{1}、{2}中。{3} の {4}', label, at + 1, vs.length, displayGameName(v), cand.name || ''), index: i };
});

R('/api/pitch', q => {
  const i = entAt(q);
  const delta = qi(q, 'delta', 0);
  if (i < 0) return { message: T('エンティティが選択されていません'), index: -1 };
  const e = remix.entities[i];
  const obj = db.resolve(e.datamodel);
  if (!canRepitch(obj)) return { message: T('このキューは音程を変更できません'), index: i };
  pushUndo();
  e.semitone = Math.max(-24, Math.min(24, e.semitone + delta));
  remix.dirty = true;
  return { message: T('半音{0}、{1}', (e.semitone >= 0 ? '+' : '') + e.semitone, noteName(obj, e.semitone)), index: i };
});

R('/api/delete', q => {
  const i = entAt(q);
  if (i < 0) return { message: T('その番号はありません') };
  pushUndo();
  const e = remix.entities.splice(i, 1)[0];
  remix.dirty = true;
  const obj = db.resolve(e.datamodel);
  return { message: T('削除。{0}', obj ? (obj.name !== undefined ? obj.name : '?') : T('エンティティ')) };
});

R('/api/move_many', q => {
  const ents = entitiesByUids(q.uids);
  if (!ents.length) return { message: T('エンティティが選択されていません'), uids: [] };
  let dbeat = qf(q, 'dbeat', 0);
  let dtrack = qi(q, 'dtrack', 0);
  dbeat = Math.max(dbeat, -Math.min(...ents.map(e => e.beat)));
  dtrack = Math.max(Math.min(dtrack, remix.track_count - 1 - Math.max(...ents.map(e => e.track))), -Math.min(...ents.map(e => e.track)));
  if (Math.abs(dbeat) < 1e-9 && dtrack === 0) return { message: T('動かせません'), uids: ents.map(e => e.uid) };
  pushUndo();
  for (const e of ents) { e.beat = Math.max(0.0, snapBeat(e.beat + dbeat)); e.track += dtrack; }
  remix.sortEntities();
  remix.dirty = true;
  const first = ents.slice().sort((a, b) => (a.beat - b.beat) || (a.track - b.track))[0];
  return { message: T('{0}個を移動。先頭は拍{1}、トラック{2}', ents.length, bshow(first.beat), first.track + 1), uids: ents.map(e => e.uid) };
});

R('/api/set_width', q => {
  const ents = entitiesByUids(q.uid);
  if (!ents.length) return { message: T('エンティティが選択されていません') };
  const e = ents[0];
  if (!isStretchable(db.resolve(e.datamodel))) return { message: T('このエンティティは伸縮できません') };
  pushUndo();
  e.width = Math.max(snapBeat(qf(q, 'width', e.width)), 1 / 48);
  remix.dirty = true;
  return { message: T('長さ{0}拍', bshow(e.width)) };
});

R('/api/delete_many', q => {
  const ents = entitiesByUids(q.uids);
  if (!ents.length) return { message: T('エンティティが選択されていません') };
  pushUndo();
  const del = new Set(ents);
  remix.entities = remix.entities.filter(e => !del.has(e));
  remix.dirty = true;
  return { message: T('{0}個を削除しました', ents.length) };
});

R('/api/copy', q => {
  const ents = entitiesByUids(q.uids);
  return { data: ED.entitiesToClip(ents), message: ents.length ? T('{0}個をコピーしました', ents.length) : T('エンティティが選択されていません') };
});

R('/api/track_count', q => {
  const n = Math.max(1, Math.min(qi(q, 'n', remix.track_count), 20));
  const used = remix.entities.reduce((m, e) => Math.max(m, e.track), -1) + 1;
  if (n < used) return { message: T('トラック{0}にエンティティがあるので、{0}より減らせません', used), track_count: remix.track_count };
  pushUndo();
  remix.track_count = n;
  remix.dirty = true;
  return { message: T('トラックは{0}本です', n), track_count: n };
});

R('/api/beat_times', q => {
  const start = qf(q, 'from', 0);
  const base = remix.tempo.beatsToSeconds(start);
  const end = Math.max(remix.endBeat(), start) + 64;
  const steps = Math.min(int((end - start) / 0.25) + 1, 40000);
  const secs = [];
  for (let i = 0; i < steps; i++) secs.push(pyRound(remix.tempo.beatsToSeconds(start + i * 0.25) - base, 5));
  return { from: start, step: 0.25, secs: secs };
});

R('/api/entity_text', q => {
  const ents = entitiesByUids(q.uid);
  if (!ents.length) return { message: T('エンティティが選択されていません') };
  const e = ents[0];
  const obj = db.resolve(e.datamodel);
  if (!((obj && obj.type === 'subtitleEntity') || Object.prototype.hasOwnProperty.call(e.extra || {}, 'subtitle'))) {
    return { message: T('文字を入れられるのは字幕のエンティティだけです') };
  }
  pushUndo();
  e.extra = Object.assign({}, e.extra || {});
  e.extra.subtitle = q.text || '';
  if (!Object.prototype.hasOwnProperty.call(e.extra, 'subtitleType')) e.extra.subtitleType = obj ? (obj.subtitleType || 'subtitle') : 'subtitle';
  remix.dirty = true;
  return { message: T('字幕の文字を「{0}」にしました', q.text || '') };
});

R('/api/waveform', () => musicWaveform());

R('/api/metronome', q => {
  const on = (q.on !== undefined ? q.on : '1') === '1';
  settings.metronome = on;
  saveSettings();
  return { message: on ? T('メトロノーム、オン。再生で拍ごとに鳴ります(書き出しには入りません)') : T('メトロノーム、オフ'), metronome: on };
});

R('/api/timesig', q => {
  const beat = Math.max(0.0, snapBeat(q.beat || 0));
  const div = Math.max(1, Math.min(qi(q, 'divisions', 4), 64));
  let unit = qi(q, 'unit', 4);
  if (![2, 4, 8, 16].includes(unit)) unit = 4;
  pushUndo();
  const sigs = remix.time_signatures.filter(x => Math.abs(Number(x.beat || 0) - beat) > 1e-6);
  sigs.push({ beat: beat, divisions: div, beatUnit: unit });
  remix.time_signatures = ED.renumberSignatures(sigs);
  remix.dirty = true;
  return { message: T('拍{0}から{1}/{2}拍子にしました', bshow(beat), div, unit) };
});

R('/api/timesig_delete', q => {
  const beat = qf(q, 'beat', 0);
  const sigs = remix.time_signatures.filter(x => Math.abs(Number(x.beat || 0) - beat) > 1e-6);
  if (sigs.length === remix.time_signatures.length) return { message: T('その拍に拍子はありません') };
  pushUndo();
  remix.time_signatures = ED.renumberSignatures(sigs);
  remix.dirty = true;
  return { message: T('拍{0}の拍子を消しました', bshow(beat)) };
});

R('/api/pattern_delete', async q => {
  const ok = await ED.deletePattern(db, q.id || '');
  return { message: ok ? T('保存したパターンを削除しました') : T('削除できるのはRHRE Accessで保存したパターンだけです') };
});

R('/api/pattern_rename', async q => {
  const ok = await ED.renamePattern(db, q.id || '', q.name || '');
  return { message: ok ? T('名前を変えました') : T('名前を変えられるのはRHRE Accessで保存したパターンだけです') };
});

R('/api/undo', () => {
  if (!undoStack.length) return { message: T('これ以上戻れません') };
  redoStack.push(snapshot());
  restore(undoStack.pop());
  bumpVersion();
  return { message: T('元に戻しました。エンティティ{0}個', remix.entities.length) };
});

R('/api/redo', () => {
  if (!redoStack.length) return { message: T('やり直すものがありません') };
  undoStack.push(snapshot());
  restore(redoStack.pop());
  bumpVersion();
  return { message: T('やり直しました。エンティティ{0}個', remix.entities.length) };
});

R('/api/status', () => {
  const end = remix.endBeat();
  const sec = remix.tempo.beatsToSeconds(end);
  const svs = (remix.sfx_volumes || []).slice().sort((a, b) => (a.beat || 0) - (b.beat || 0));
  const mvs = remix.music_volumes.slice().sort((a, b) => (a.beat || 0) - (b.beat || 0));
  let volMsg = '';
  if (svs.length) volMsg += T('。効果音の音量変更: ') + svs.map(v => T('拍{0}から{1}パーセント', fmtG(v.beat), v.volume)).join(T('、'));
  if (mvs.length) volMsg += T('。音楽の音量変更: ') + mvs.map(v => T('拍{0}から{1}パーセント', fmtG(v.beat), v.volume !== undefined ? v.volume : 100)).join(T('、'));
  const msg = T('エンティティ{0}個。長さ{1}拍、約{2}秒。開始テンポ{3}。音楽は{4}',
                remix.entities.length, fmtG(end), pyFixed(sec, 1), fmtG(remix.tempo.changes[0].bpm), remix.music_name || T('なし')) + volMsg;
  return { message: msg, end: end };
});

R('/api/swing', q => {
  const ratio = Math.max(50, Math.min(99, qi(q, 'ratio', 50)));
  let div = qf(q, 'div', 1.0);
  div = (div === 1.0 || div === 0.5) ? div : 1.0;
  const beat = qf(q, 'beat', 0);
  pushUndo();
  let target = remix.tempo.changes.find(t => Math.abs(t.beat - beat) < 1e-6) || null;
  if (target === null) {
    target = TempoChange(beat, remix.tempo.bpmAt(beat));
    remix.tempo.changes.push(target);
  }
  target.swing_ratio = ratio;
  target.swing_division = div;
  remix.tempo.sort();
  remix.dirty = true;
  const names = { 50: 'なし(ストレート)', 60: '弱いスイング', 67: 'シャッフル(三連)', 72: '強いスイング', 75: '付点' };
  const nm = names[ratio] ? T(names[ratio]) : `${ratio}%`;
  const unit = div >= 1.0 ? T('8分音符') : T('16分音符');
  return { message: T('拍{0}から{1}、{2}単位にしました', fmtG(beat), nm, unit) };
});

R('/api/tempo', q => {
  const bpm = qf(q, 'bpm', 120);
  const beat = qf(q, 'beat', 0);
  const width = Math.max(0.0, qf(q, 'width', 0));
  pushUndo();
  const t = remix.tempo.changes.find(c => Math.abs(c.beat - beat) < 1e-6);
  if (t) { t.bpm = bpm; t.width = width; }
  else remix.tempo.changes.push(TempoChange(beat, bpm, width));
  remix.tempo.sort();
  remix.dirty = true;
  previewCache.clear();
  if (width > 0) return { message: T('拍{0}から{1}拍かけてテンポ{2}に変化させます', fmtG(beat), fmtG(width), fmtG(bpm)) };
  return { message: T('拍{0}からテンポ{1}にしました', fmtG(beat), fmtG(bpm)) };
});

R('/api/tempo_delete', q => {
  const beat = qf(q, 'beat', -1);
  if (remix.tempo.changes.length <= 1) return { message: T('最後のテンポは削除できません') };
  pushUndo();
  remix.tempo.changes = remix.tempo.changes.filter(t => Math.abs(t.beat - beat) > 1e-6);
  remix.tempo.sort();
  remix.dirty = true;
  return { message: T('拍{0}のテンポ変更を削除しました', fmtG(beat)) };
});

R('/api/music_trim', () => {
  if (remix.music_bytes === null) return { message: T('音楽が読み込まれていません') };
  const silence = musicAnalysis.silence || 0.0;
  if (silence < 0.05) return { message: T('先頭の無音はほぼありません') };
  remix.music_trim_sec = silence;
  remix.dirty = true;
  bumpVersion();
  return { message: T('先頭の無音{0}秒をカットしました。開始位置(拍{1})はそのままです', pyFixed(silence, 2), fmtG(beatOf(remix.music_start_sec))) };
});

R('/api/music_untrim', () => {
  remix.music_trim_sec = 0.0;
  remix.dirty = true;
  bumpVersion();
  return { message: T('無音カットを解除しました。音楽ファイルの先頭から鳴ります') };
});

R('/api/music_apply_bpm', () => {
  const bpm = musicAnalysis.bpm;
  if (!bpm) return { message: T('検出されたテンポがありません。先に音楽を読み込んでください') };
  pushUndo();
  remix.tempo.changes[0].bpm = bpm;
  remix.tempo.sort();
  remix.dirty = true;
  return { message: T('開始テンポを{0}にしました', fmtG(bpm)) };
});

R('/api/music_start', q => {
  let unit;
  if (has(q, 'beat')) {
    const b = qf(q, 'beat', 0);
    remix.music_start_sec = remix.tempo.beatsToSeconds(b);
    unit = T('拍{0}(約{1}秒)', fmtG(b), pyFixed(remix.music_start_sec, 2));
  } else {
    remix.music_start_sec = qf(q, 'sec', 0);
    unit = T('{0}秒(拍{1})', fmtG(remix.music_start_sec), fmtG(beatOf(remix.music_start_sec)));
  }
  remix.dirty = true;
  bumpVersion();
  const trim = remix.music_trim_sec || 0.0;
  const extra = trim > 0 ? T('。先頭の無音カット{0}秒はそのままです', pyFixed(trim, 2)) : '';
  return { message: T('音楽開始位置を{0}にしました', unit) + extra };
});

R('/api/volume_delete', q => {
  const beat = qf(q, 'beat', -1);
  pushUndo();
  remix.music_volumes = remix.music_volumes.filter(m => Math.abs((m.beat || 0) - beat) > 1e-6);
  remix.dirty = true;
  return { message: T('拍{0}の音楽音量変更を削除しました', fmtG(beat)) };
});

R('/api/sfxvolume_delete', q => {
  const beat = qf(q, 'beat', -1);
  pushUndo();
  remix.sfx_volumes = (remix.sfx_volumes || []).filter(v => Math.abs((v.beat || 0) - beat) > 1e-6);
  remix.dirty = true;
  return { message: T('拍{0}の効果音音量変更を削除しました', fmtG(beat)) };
});

R('/api/sfxvolume', q => {
  const vol = qi(q, 'vol', 100);
  const beat = qf(q, 'beat', 0);
  pushUndo();
  remix.sfx_volumes = (remix.sfx_volumes || []).filter(v => Math.abs((v.beat || 0) - beat) > 1e-6);
  if (vol !== 100 || beat > 0) remix.sfx_volumes.push({ beat: beat, volume: vol });
  remix.sfx_volumes.sort((a, b) => (a.beat || 0) - (b.beat || 0));
  remix.dirty = true;
  return { message: T('拍{0}から効果音の音量を{1}パーセントにしました', fmtG(beat), vol) };
});

R('/api/sfxvolume_clear', () => {
  pushUndo();
  remix.sfx_volumes = [];
  remix.dirty = true;
  return { message: T('効果音の音量変更をすべて取り消しました') };
});

R('/api/volume', q => {
  const vol = qi(q, 'vol', 100);
  const beat = qf(q, 'beat', 0);
  pushUndo();
  remix.music_volumes = remix.music_volumes.filter(m => Math.abs((m.beat || 0) - beat) > 1e-6);
  remix.music_volumes.push({ beat: beat, width: 0.0, volume: vol });
  remix.dirty = true;
  return { message: T('拍{0}から音楽音量{1}%にしました', fmtG(beat), vol) };
});

R('/api/save', async q => {
  const fn = safeFilename(q.name || '', 'remix', 'rhre3');
  const bytes = await remixZip(remix);
  remix.file_path = fn;
  remix.dirty = false;
  return attachment(bytes, 'application/octet-stream', fn);
});

// 音声の書き出し。先頭に0.5秒の余白を足す(Python版と同じ)
R('/api/export', async q => {
  let fmt = q.format || 'wav';
  let note = '';
  if (fmt === 'mp3' || fmt === 'ogg') {
    note = T('ブラウザ版ではまだ{0}で書き出せないので、WAVで書き出しました', fmt.toUpperCase());
    fmt = 'wav';
  } else fmt = 'wav';
  await prepareRemix(remix);
  const [total, startSec] = audio.render(remix, 0.0);
  const data = E.sliceBuf(total, int(startSec * SR));
  const lead = int(0.5 * SR);
  const L = new Float32Array(lead + data.length), Rr = new Float32Array(lead + data.length);
  L.set(data.L, lead); Rr.set(data.R, lead);
  const fn = safeFilename(q.name || '', 'remix', fmt);
  return attachment(wavBytes({ L: L, R: Rr, length: L.length }), 'audio/wav', fn,
                    note ? { 'X-RV-Message': encodeURIComponent(note) } : {});
});

R('/api/export_video', () => json({ message: T('動画の書き出しは、ブラウザ版ではまだ使えません。Mac版・Windows版・Linux版のRHRE Accessで書き出してください') }, 501));

R('/api/autosave_restore', async () => {
  const found = autosave.found;
  const bytes = await kv.get('autosave:file');
  if (!found || !bytes) return { message: T('前回の続きは見つかりませんでした') };
  const files = await RV.zip.readZip(bytes);
  const missing = remix.loadFiles(files, null);
  warmMusic();
  remix.file_path = found.path || null;
  undoStack.length = 0; redoStack.length = 0;
  bumpVersion();
  autosave.found = null;
  autosave.saved_version = stateVersion[0];
  let m = T('前回の続きを復元しました。エンティティ{0}個', remix.entities.length);
  if (missing.length) m += T('。{0}個は見つからずスキップ', missing.length);
  m += fixedWidthsNote();
  return { message: m };
});

R('/api/autosave_discard', async () => {
  await autosaveClear();
  return { message: T('前回の続きを消しました') };
});

R('/api/volume_norm', q => {
  const on = (q.on !== undefined ? q.on : '1') === '1';
  audio.normalize = on;
  settings.volume_normalize = on;
  saveSettings();
  audio.cacheClear();
  previewCache.clear();
  return { message: on ? T('GBAのゲームの音量を上げます') : T('GBAのゲームの音量を上げません(素材そのまま)') };
});

R('/api/object_langs', q => {
  const obj = db.resolve(q.id || '');
  if (obj === null) return { langs: [], gameName: '', index: 0 };
  const gid = obj._game;
  const game = db.games[gid] || null;
  const vs = game ? gameVariants(game) : [];
  const langs = vs.map(v => {
    const o2 = sameObjectIn(v, obj);
    return { game: v.id, label: LANG_JA[v.language || ''] !== undefined ? LANG_JA[v.language || ''] : (v.language || '?'),
             gameName: displayGameName(v), obj: o2 ? o2._fullId : null, name: o2 ? (o2.name || '') : '',
             dur: o2 ? pyRound(defaultDuration(o2), 3) : 0, kind: o2 ? (KIND_JA[o2.type] || o2.type) : '' };
  });
  const index = Math.max(0, vs.findIndex(v => v.id === gid));
  return { langs: langs, index: index, gameName: game ? displayGameName(game) : '' };
});

R('/api/db_setup', q => {
  let branch = q.branch || currentBranch();
  branch = SX.BRANCHES.includes(branch) ? branch : 'master';
  if (dbSetup.state !== 'running') {
    dbSet('running', 0, T('準備しています'));
    downloadDatabase(branch);
  }
  return { message: T('効果音データベース{0}のダウンロードを始めました。回線によっては10分以上かかります。' +
                      '進み具合は読み上げでお知らせします。', T(BRANCH_JA[branch])) };
});

R('/api/db_info', () => {
  const n = dbGameCount();
  const ready = {};
  for (const b of SX.BRANCHES) ready[b] = true;
  return { branch: currentBranch(), version: db.version, games: n, ready: ready,
           text: T('いま使っている効果音データベース: {0}、第{1}版、{2}ゲーム', T(BRANCH_JA[currentBranch()]), db.version, n) };
});

R('/api/db_switch', async q => {
  const branch = q.branch || 'master';
  if (!SX.BRANCHES.includes(branch)) return { message: T('そのブランチはありません') };
  if (branch === currentBranch() && dbIndex) return { message: T('もう{0}を使っています', T(BRANCH_JA[branch])) };
  // 目録とゲームの一覧を先に取っておく(読み込み直したときにすぐ使えるように)
  let idx, games;
  try {
    idx = await SX.loadIndex(branch);
    games = await SX.loadGameData(idx);
  } catch (e) {
    return { message: T('{0}を取得できませんでした。インターネットにつながっているか確かめてください', T(BRANCH_JA[branch])) };
  }
  saveBranch(branch);
  return { message: T('{0}に切り替えました。第{1}版、{2}ゲームです', T(BRANCH_JA[branch]), idx.version, games.length), reload: true };
});

R('/api/db_progress', () => Object.assign({}, dbSetup));

R('/api/about', async () => {
  const info = await RV.store.files.info();
  const notes = [];
  let dbver;
  if (db.version >= 0) dbver = T('{0}第{1}版', T(BRANCH_JA[currentBranch()]), db.version);
  else dbver = T('版数不明');
  if (db.missing) {
    notes.unshift(T('効果音データベースを読み込めませんでした。インターネットにつながっているか確かめて、' +
                    '下の「効果音データベース」の項目からもう一度読み込んでください。') + (dbError ? '(' + dbError + ')' : ''));
  }
  if (RV.decodeWarning) notes.push(RV.decodeWarning);
  return {
    db_missing: !!db.missing, name: APP_NAME, version: APP_VERSION,
    text: T('{0} バージョン{1}(ブラウザ版)。{2}。効果音データベース{3}、{4}ゲーム。ダウンロードした効果音{5}({6}ファイル)。',
            APP_NAME, APP_VERSION, T(APP_DESC), dbver, sortedGames().length, humanSize(info.bytes), info.files),
    notes: notes, ffmpeg: false,
  };
});

R('/api/cache_info', async () => {
  const info = await RV.store.files.info();
  return { bytes: info.bytes, files: info.files,
           text: T('ダウンロードした効果音 {0}({1}ファイル)', humanSize(info.bytes), info.files) };
});

R('/api/cache_clear', async () => {
  previewCache.clear();
  audio.cacheClear();
  const info = await RV.store.files.clear();
  SX.stats.clear();
  return { message: T('ダウンロードした効果音を{0}分消しました。次に使うときにまたダウンロードします', humanSize(info.bytes)) };
});

R('/api/sfx_lang', q => {
  const lang = q.lang || 'ja';
  settings.sfx_lang = LANG_JA[lang] !== undefined ? lang : 'ja';
  saveSettings();
  buildVariants();
  return { message: T('効果音の言語を{0}版優先にしました。その言語版が無いゲームは日本語版か英語版になります', T(LANG_JA[settings.sfx_lang])) };
});

R('/api/auto_select', q => {
  const on = (q.on !== undefined ? q.on : '1') === '1';
  settings.auto_select = on;
  saveSettings();
  return { message: on ? T('カーソル位置のエンティティを自動選択します') : T('自動選択をやめました。角括弧キーで選択してください') };
});

R('/api/order_mode', q => {
  settings.order_mode = (q.mode || 'name') === 'play' ? 'play' : 'name';
  saveSettings();
  return { message: settings.order_mode === 'play' ? T('ゲームを登場順に並べました') : T('ゲームを名前順に並べました') };
});

R('/api/show_cues', q => {
  settings.show_cues = q.on === '1';
  saveSettings();
  return { message: settings.show_cues ? T('単音キューも表示します') : T('パターンだけを表示します') };
});

R('/api/name_lang', q => {
  settings.name_lang = (q.lang || 'ja') === 'en' ? 'en' : 'ja';
  saveSettings();
  return { message: settings.name_lang === 'en' ? T('ゲーム名を英語表示にしました') : T('ゲーム名を日本語表示にしました') };
});

R('/api/i18n', () => ({ lang: settings.ui_lang || 'ja', table: settings.ui_lang === 'en' ? I18N_EN : {} }));

R('/api/ui_lang', q => {
  const lang = q.lang === 'en' ? 'en' : 'ja';
  settings.ui_lang = lang;
  settings.name_lang = lang;
  saveSettings();
  return { message: lang === 'en' ? T('画面の言語を英語にしました') : T('画面の言語を日本語にしました') };
});

R('/api/new', () => {
  remix = new Remix(db);
  undoStack.length = 0; redoStack.length = 0;
  bumpVersion();
  return { message: T('新規リミックス。テンポ120から始まります') };
});

// ------------------------------------------------ POST
R('POST /api/music', async (q, body) => {
  remix.music_bytes = new Uint8Array(body);
  remix.music_name = q.name || 'music';
  remix.dirty = true;
  bumpVersion();
  let buf = null;
  try { buf = await audio.loadMusic(remix); } catch (e) { buf = null; }
  if (!buf) return { message: T('この音楽ファイルはデコードできませんでした') };
  const silence = detectLeadingSilence(buf);
  const [bpm, conf] = detectBpm(buf, silence);
  musicAnalysis.silence = silence; musicAnalysis.bpm = bpm; musicAnalysis.conf = conf;
  let msg = T('音楽を読み込みました。{0}、{1}秒。', remix.music_name, pyFixed(buf.length / SR, 1));
  msg += silence >= 0.05 ? T('先頭に{0}秒の無音があります。', pyFixed(silence, 2)) : T('先頭の無音はほぼありません。');
  msg += bpm ? T('推定テンポは{0}です。下のボタンで適用できます。', fmtG(bpm)) : T('テンポは検出できませんでした。');
  if (!RHRE_MUSIC_EXTS.includes(splitExt(remix.music_name || '')[1].toLowerCase())) {
    msg += T('この形式はRHREやRHREfreshでは開けないので、保存するときにWAVへ変換して入れます。');
  }
  return { message: msg };
});

R('POST /api/paste', (q, body) => {
  const nodes = ED.clipToNodes(bodyText(body));
  if (!nodes) return { message: T('貼り付けられるパターンがありません'), uids: [] };
  const beat = snapBeat(q.beat || 0);
  pushUndo();
  const added = ED.placeNodes(remix, db, nodes, beat);
  bumpVersion();
  return { message: T('{0}個を貼り付けました。拍{1}から', added.length, bshow(beat)), uids: added.map(e => e.uid) };
});

R('POST /api/pattern_save', async (q, body) => {
  const ents = entitiesByUids(q.uids);
  if (!ents.length) return { message: T('パターンにするエンティティが選択されていません') };
  const name = bodyText(body).trim() || q.name || '';
  const pid = await ED.savePattern(name, ents);
  return { message: T('{0}個を保存パターン「{1}」にしました。ゲーム一覧の最後の「保存したパターン」から置けます', ents.length, name || T('名前なし')), id: pid };
});

R('POST /api/open', async (q, body) => {
  const files = await RV.zip.readZip(body);
  if (!files['remix.json']) throw new Error(T('remix.json がありません'));
  const missing = remix.loadFiles(files, q.name || null);
  remix.file_path = q.name || null;
  warmMusic();
  undoStack.length = 0; redoStack.length = 0;
  bumpVersion();
  let m = T('開きました。エンティティ{0}個', remix.entities.length);
  if (missing.length) m += T('。{0}個は見つからずスキップ', missing.length);
  m += fixedWidthsNote();
  return { message: m };
});

function warmMusic() { audio.loadMusic(remix).catch(() => {}); }

// ---------------------------------------------------------------- 受け付け(Python版の lock と同じく、1つずつ順に処理する)
let chain = Promise.resolve();
function serial(fn) {
  const p = chain.then(fn, fn);
  chain = p.catch(() => {});
  return p;
}

async function handle(url, init) {
  await ready;
  const u = new URL(url, location.href);
  const q = {};
  for (const [k, v] of u.searchParams) if (v !== '') q[k] = v;    // parse_qsl と同じく空の値は捨てる
  const method = ((init && init.method) || 'GET').toUpperCase();
  const path = u.pathname.replace(/^.*(\/api\/)/, '/api/');
  const fn = routes[method === 'POST' ? 'POST ' + path : path];
  if (!fn) return notFound();
  let body = null;
  if (init && init.body !== undefined && init.body !== null) {
    const b = init.body;
    if (typeof b === 'string') body = new TextEncoder().encode(b);
    else if (b instanceof ArrayBuffer) body = new Uint8Array(b);
    else if (ArrayBuffer.isView(b)) body = new Uint8Array(b.buffer, b.byteOffset, b.byteLength);
    else if (b instanceof Blob) body = new Uint8Array(await b.arrayBuffer());
  }
  return serial(async () => {
    try {
      const r = await fn(q, body);
      return r instanceof Response ? r : json(r);
    } catch (ex) {
      console.error(ex);
      return json({ message: T('エラー: ') + String((ex && ex.message) || ex) }, 500);
    }
  });
}

// ---------------------------------------------------------------- フォルダの読み込み(カスタム効果音・保存パターン)
const KEEP_EXT = /\.(json|ogg|wav|mp3|png)$/i;
async function importFolder(fileList) {
  await ready;
  const list = Array.from(fileList || []);
  const relOf = f => f.webkitRelativePath || f.name;
  // 効果音データベース本体(~/.rhre3/sfx)や隠しファイルは読まない
  const usable = list.filter(f => {
    const segs = relOf(f).split('/');
    return !segs.some(s => s.startsWith('.') && s !== segs[0]) && !segs.slice(1).includes('sfx');
  });
  // カスタムのゲーム: data.json があるフォルダ。親フォルダごとにまとめる
  const roots = new Map();     // 親フォルダ -> Set(ゲームのフォルダ名)
  for (const f of usable) {
    const segs = relOf(f).split('/');
    if (segs[segs.length - 1] !== 'data.json' || segs.length < 2) continue;
    if (segs.includes('storedPatterns')) continue;
    const parent = segs.slice(0, -2).join('/');
    const game = segs[segs.length - 2];
    if (!roots.has(parent)) roots.set(parent, new Set());
    roots.get(parent).add(game);
  }
  const existing = await SX.customRoots();
  let nGames = 0;
  for (const [parent, gamesSet] of roots) {
    const id = 'c' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
    const rels = [];
    for (const f of usable) {
      const rel = relOf(f);
      const prefix = parent ? parent + '/' : '';
      if (!rel.startsWith(prefix)) continue;
      const rest = rel.slice(prefix.length);
      const game = rest.split('/')[0];
      if (!gamesSet.has(game) || !KEEP_EXT.test(rest)) continue;
      await kv.set('customfile:' + id + '/' + rest, f);
      rels.push(rest);
    }
    const lastSeg = parent.split('/').pop() || '';
    existing.push({ id: id, kind: lastSeg === 'compat_sounds' ? 'compat' : 'custom', label: parent || (list[0] ? relOf(list[0]).split('/')[0] : ''), files: rels });
    nGames += gamesSet.size;
  }
  if (roots.size) await kv.set('customroots', existing);
  // 保存パターン(storedPatterns の中の .json)
  const pats = [];
  for (const f of usable) {
    const rel = relOf(f);
    const segs = rel.split('/');
    if (!/\.json$/i.test(rel) || segs[segs.length - 2] !== 'storedPatterns') continue;
    try {
      const p = JSON.parse(await f.text());
      if (!p || !p.uuid || !ED.clipToNodes(p.data || '')) continue;
      pats.push({ src: /rhrefresh/i.test(rel) ? 'rhrefresh' : 'rhre3', file: segs[segs.length - 1],
                  uuid: String(p.uuid), name: p.name || '名前なし', data: p.data });
    } catch (e) { /* 読めないものは飛ばす */ }
  }
  if (pats.length) await ED.importPatterns(pats);
  if (!roots.size && !pats.length) return { message: T('このフォルダにはカスタム効果音も保存パターンもありませんでした'), changed: false };
  if (roots.size) await serial(() => loadDatabase(currentBranch()));
  return { message: T('フォルダを読み込みました。カスタムのゲーム{0}個、保存パターン{1}個', nGames, pats.length), changed: true };
}

async function clearFolders() {
  await ready;
  await kv.del('customroots');
  await kv.delPrefix('customfile:');
  await ED.clearImportedPatterns();
  await serial(() => loadDatabase(currentBranch()));
  return { message: T('読み込んだカスタム効果音と保存パターンを消しました') };
}

function folderInfo() {
  return T('読み込んだフォルダ: カスタムのゲーム{0}個、保存パターン{1}個', customSummary.games, ED.importedPatternCount());
}

// ---------------------------------------------------------------- 起動
async function loadJson(name) {
  try {
    const r = await RV.realFetch(name, { cache: 'no-cache' });
    if (!r.ok) return {};
    const d = await r.json();
    const out = {};
    for (const k of Object.keys(d)) if (!k.startsWith('_')) out[k] = d[k];
    return out;
  } catch (e) { return {}; }
}

let resolveReady;
const ready = new Promise(r => { resolveReady = r; });

async function start(status) {
  try { await startInner(status); }
  finally { if (!remix) remix = new Remix(db); if (!audio) audio = new AudioEngine(db, loader, RV.decodeAudio); resolveReady(); }
}
async function startInner(status) {
  const [en, enWeb, names, order] = await Promise.all([
    loadJson('i18n_en.json'), loadJson('i18n_en_web.json'), loadJson('game_names_ja.json'), loadJson('game_order.json')]);
  I18N_EN = Object.assign({}, en, enWeb);
  GAME_NAMES_JA = names;
  GAME_ORDER = order;
  try { await ED.loadPatternStore(); } catch (e) {}
  audio = new AudioEngine(db, loader, RV.decodeAudio);
  audio.normalize = settings.volume_normalize !== undefined ? !!settings.volume_normalize : true;
  E.setDurationDb(db);
  try { await loadDatabase(savedBranch(), status); }
  catch (e) { console.error(e); dbError = String((e && e.message) || e); db.missing = true; }
  remix = new Remix(db);
  try { autosave.found = await autosaveFound(); } catch (e) { autosave.found = null; }
  autosave.saved_version = stateVersion[0];
  setInterval(() => { serial(autosaveTick); }, AUTOSAVE_INTERVAL);
  // 閉じる・隠れるときは、編集中のものを控えておく
  const flush = () => { serial(autosaveTick); };
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') flush(); });
  window.addEventListener('pagehide', flush);
}

RV.server = {
  start, handle, openSource, iconUrl, importFolder, clearFolders, folderInfo, ready,
  get settings() { return settings; },
  get remix() { return remix; }, get db() { return db; }, get audio() { return audio; },
  prepareRemix, previewBuffer, wavBytes,
};
})();
