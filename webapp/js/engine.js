// RHRE Access ブラウザ版: 効果音データベース・リミックスのモデル・音を作るエンジン。
// src/engine.py を忠実に写したもの(RHREと同じ鳴り方を保つため、計算の順番や丸め方もそろえている)。
// 音のデータは左右別の Float32Array({L, R})で持つ。モノラルの音は L と R が同じ配列を指す。
(function () {
'use strict';
const RV = window.RV = window.RV || {};

const SAMPLE_RATE = 44100;
const SR = SAMPLE_RATE;
const fround = Math.fround;

const SERIES_JA = {
  tengoku: 'リズム天国', ds: 'リズム天国ゴールド', fever: 'みんなのリズム天国',
  megamix: 'リズム天国 ザ・ベスト+', groove: 'リズム天国ミラクルスターズ',
  side: 'サイドゲーム', other: 'その他',
};

// Python の dict.get(k, d) と同じ(キーが無いときだけ既定値)
function g(o, k, d) { return (o && o[k] !== undefined) ? o[k] : d; }
function normalize(s) { return String(s || '').normalize('NFKC').toLowerCase(); }
// Python の int()(0に向けて切り捨て)
const int = Math.trunc;

// ---------------------------------------------------------------- Python と同じ乱数(MT19937)
// ランダムキューの抽選を Python 版と同じにするため、random.Random(uid).choice を写す
class PyRandom {
  constructor(seed) {
    this.mt = new Uint32Array(624);
    this.mti = 625;
    let n = BigInt(Math.abs(Math.trunc(Number(seed) || 0)));
    const key = [];
    while (n > 0n) { key.push(Number(n & 0xffffffffn)); n >>= 32n; }
    if (!key.length) key.push(0);
    this._initByArray(key);
  }
  _initGenrand(s) {
    const mt = this.mt;
    mt[0] = s >>> 0;
    for (let i = 1; i < 624; i++) {
      const p = mt[i - 1] ^ (mt[i - 1] >>> 30);
      mt[i] = (Math.imul(1812433253, p) + i) >>> 0;
    }
    this.mti = 624;
  }
  _initByArray(key) {
    const mt = this.mt;
    this._initGenrand(19650218);
    let i = 1, j = 0;
    const len = key.length;
    for (let k = Math.max(624, len); k; k--) {
      const p = mt[i - 1] ^ (mt[i - 1] >>> 30);
      mt[i] = ((mt[i] ^ Math.imul(p, 1664525)) + key[j] + j) >>> 0;
      i++; j++;
      if (i >= 624) { mt[0] = mt[623]; i = 1; }
      if (j >= len) j = 0;
    }
    for (let k = 623; k; k--) {
      const p = mt[i - 1] ^ (mt[i - 1] >>> 30);
      mt[i] = ((mt[i] ^ Math.imul(p, 1566083941)) - i) >>> 0;
      i++;
      if (i >= 624) { mt[0] = mt[623]; i = 1; }
    }
    mt[0] = 0x80000000;
  }
  uint32() {
    const mt = this.mt;
    if (this.mti >= 624) {
      let kk = 0, y;
      for (; kk < 624 - 397; kk++) {
        y = (mt[kk] & 0x80000000) | (mt[kk + 1] & 0x7fffffff);
        mt[kk] = mt[kk + 397] ^ (y >>> 1) ^ ((y & 1) ? 0x9908b0df : 0);
      }
      for (; kk < 623; kk++) {
        y = (mt[kk] & 0x80000000) | (mt[kk + 1] & 0x7fffffff);
        mt[kk] = mt[kk + (397 - 624)] ^ (y >>> 1) ^ ((y & 1) ? 0x9908b0df : 0);
      }
      y = (mt[623] & 0x80000000) | (mt[0] & 0x7fffffff);
      mt[623] = mt[396] ^ (y >>> 1) ^ ((y & 1) ? 0x9908b0df : 0);
      this.mti = 0;
    }
    let y = mt[this.mti++];
    y ^= (y >>> 11);
    y ^= (y << 7) & 0x9d2c5680;
    y ^= (y << 15) & 0xefc60000;
    y ^= (y >>> 18);
    return y >>> 0;
  }
  getrandbits(k) { return k <= 0 ? 0 : (this.uint32() >>> (32 - k)); }
  randbelow(n) {
    const k = 32 - Math.clz32(n);
    let r = this.getrandbits(k);
    while (r >= n) r = this.getrandbits(k);
    return r;
  }
  choice(seq) { return seq[this.randbelow(seq.length)]; }
}

// zlib.crc32
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
    t[n] = c >>> 0;
  }
  return t;
})();
function crc32(bytes, crc) {
  let c = (crc === undefined ? 0 : crc) ^ 0xffffffff;
  for (let i = 0; i < bytes.length; i++) c = CRC_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

// Python の f"{x:.Nf}"(ちょうど半分のときは偶数に丸める)
function pyFixed(x, n) {
  let s = x.toFixed(n);
  // toFixed は半分ちょうどを切り上げる。2進数でちょうど半分のときだけ偶数丸めに直す
  const scaled = x * Math.pow(10, n);
  const fl = Math.floor(scaled);
  if (scaled - fl === 0.5 && Number.isFinite(scaled) && Math.abs(scaled) < 2 ** 52) {
    const even = (fl % 2 === 0) ? fl : fl + 1;
    s = (even / Math.pow(10, n)).toFixed(n);
  }
  return s;
}
// Python の f"{x:g}"
function fmtG(x) {
  x = Number(x);
  if (!isFinite(x)) return String(x);
  if (x === 0) return (Object.is(x, -0) ? '-0' : '0');
  const p = Number(x.toPrecision(6));
  const e2 = Math.floor(Math.log10(Math.abs(p)));
  if (e2 < -4 || e2 >= 6) {
    let [m, e] = p.toExponential(5).split('e');
    m = m.replace(/\.?0+$/, '');
    const en = parseInt(e, 10);
    return m + 'e' + (en < 0 ? '-' : '+') + String(Math.abs(en)).padStart(2, '0');
  }
  let s = p.toFixed(Math.max(0, 5 - e2));
  if (s.indexOf('.') >= 0) s = s.replace(/\.?0+$/, '');
  return s;
}
// Python の round(x, n)(偶数丸め)
function pyRound(x, n) {
  const m = Math.pow(10, n || 0);
  const s = x * m;
  const r = Math.round(s);
  if (Math.abs(s % 1) === 0.5) return (2 * Math.round(s / 2)) / m;
  return r / m;
}

// ---------------------------------------------------------------- SFXデータベース
// files: このデータベースが持つファイルの一覧(パス -> 読み出し元)。音を探すときに使う
class SfxDatabase {
  constructor() {
    this.games = {};
    this.objects = {};
    this.deprecated = {};
    this.aliases = {};
    this.objDir = {};
    this.version = -1;
    this.missing = false;
    this.files = new Set();     // 'db/games/xxx/yyy.ogg'、'custom/<root>/<game>/yyy.ogg' など
  }

  // roots: [{prefix, custom, games: [[folderName, dataJsonText], ...]}] を読む順に
  load(roots, version) {
    this.games = {}; this.objects = {}; this.deprecated = {}; this.aliases = {}; this.objDir = {};
    this.version = (version === undefined || version === null) ? -1 : version;
    durationDb = this;
    let count = 0;
    for (const root of roots) {
      const custom = !!root.custom;
      const list = root.games.slice().sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
      for (const [gid, text0] of list) {
        const gdir = root.prefix + '/' + gid;
        let data;
        try {
          const text = text0.replace(/^\s*\/\/.*$/gm, '');
          data = JSON.parse(text);
        } catch (e) { continue; }
        if (!data || typeof data !== 'object' || data.id === undefined) continue;
        const realId = data.id;
        if (custom && (this.games[realId] || {})._custom) continue;
        const objects = [];
        for (const obj0 of (data.objects || [])) {
          const oid = String(obj0.id).split('*').join(data.id);
          let known = this.objects[oid];
          if (known === undefined) {
            const obj = Object.assign({}, obj0);
            obj._fullId = oid;
            obj._game = data.id;
            if (custom) {
              obj._custom = true;
              this.objDir[oid] = gdir;
            }
            this.objects[oid] = obj;
            for (const dep of (obj.deprecatedIDs || [])) {
              if (custom) { if (!(dep in this.deprecated)) this.deprecated[dep] = oid; }
              else this.deprecated[dep] = oid;
            }
            known = obj;
          }
          objects.push(known);
        }
        let key = realId;
        while (key in this.games) key = 'custom-' + key;
        data.id = key;
        data._realId = realId;
        data._dir = gdir;
        data._custom = custom;
        data.objects = objects;
        this.games[key] = data;
        count++;
      }
    }
    return count;
  }

  resolve(oid) {
    if (Object.prototype.hasOwnProperty.call(this.objects, oid)) return this.objects[oid];
    if (Object.prototype.hasOwnProperty.call(this.deprecated, oid)) return this.objects[this.deprecated[oid]] || null;
    return null;
  }

  soundPath(cueId) {
    const i = cueId.indexOf('/');
    const game = i < 0 ? cueId : cueId.slice(0, i);
    const name = i < 0 ? '' : cueId.slice(i + 1);
    const gdir = this.objDir[cueId] || (this.games[game] || {})._dir || ('db/games/' + game);
    const base = gdir + '/' + name;
    for (const ext of ['.ogg', '.wav', '.mp3']) if (this.files.has(base + ext)) return base + ext;
    return null;
  }

  search(query, limit) {
    limit = limit || 30;
    const words = normalize(query).split(/\s+/).filter(Boolean);
    const results = [];
    for (const game of Object.values(this.games)) {
      const gname = normalize(game.name || '') + ' ' + normalize(game.group || '') + ' ' + normalize(this.aliases[game.id] || '');
      const lang = game.language || '';
      const pref = lang === 'ja' ? 0 : (game.groupDefault ? 1 : ((lang === '' || lang === 'en') ? 2 : 3));
      for (const obj of game.objects) {
        if (obj.type === 'musicDistortEntity') continue;
        const text = gname + ' ' + normalize(obj.name || '');
        if (words.every(w => text.includes(w))) results.push([pref, obj]);
      }
    }
    results.sort((a, b) => a[0] - b[0]);
    return results.slice(0, limit).map(x => x[1]);
  }
}

// ---------------------------------------------------------------- テンポマップ
function TempoChange(beat, bpm, width, swingRatio, swingDivision) {
  return { beat: beat, bpm: bpm, width: width || 0.0,
           swing_ratio: swingRatio === undefined ? 50 : swingRatio,
           swing_division: swingDivision === undefined ? 1.0 : swingDivision };
}

class TempoMap {
  constructor() { this.changes = [TempoChange(0.0, 120.0)]; }
  static _inOrder(ch) { for (let i = 0; i < ch.length - 1; i++) if (!(ch[i].beat <= ch[i + 1].beat)) return false; return true; }
  sort() {
    const ch = this.changes;
    if (!ch.length) this.changes = [TempoChange(0.0, 120.0)];
    else if (!TempoMap._inOrder(ch)) this.changes = ch.slice().sort((a, b) => a.beat - b.beat);
  }
  ordered() {
    const ch = this.changes;
    if (!ch.length) return [TempoChange(0.0, 120.0)];
    if (!TempoMap._inOrder(ch)) return ch.slice().sort((a, b) => a.beat - b.beat);
    return ch;
  }
  clone() { const t = new TempoMap(); t.changes = this.changes.map(c => Object.assign({}, c)); return t; }

  static _swingToLinear(beatRel, ratio, period) {
    if (period <= 0 || beatRel <= 0) return beatRel;
    const base = int(beatRel / period + 1e-9);
    const alpha = (beatRel - base * period) / period;
    let lin;
    if (alpha <= 0.5) lin = 2 * ratio * alpha;
    else lin = 2 * (alpha - 0.5) * (1 - ratio) + ratio;
    return (base + lin) * period;
  }
  _applySwing(beat) {
    const changes = this.ordered();
    let ch = changes[0];
    for (const c of changes) { if (c.beat <= beat + 1e-9) ch = c; else break; }
    if (ch.swing_ratio <= 50) return beat;
    const ratio = Math.min(Math.max(ch.swing_ratio / 100.0, 0.5001), 0.9999);
    const period = ch.swing_division > 0 ? ch.swing_division : 1.0;
    return ch.beat + TempoMap._swingToLinear(beat - ch.beat, ratio, period);
  }
  beatsToSeconds(beat) { return this._linearBeatsToSeconds(this._applySwing(beat)); }
  static _rampSeconds(beatWidth, startBpm, endBpm) { return ((2 * beatWidth) / (startBpm + endBpm)) * 60.0; }
  _linearBeatsToSeconds(beat) {
    const changes = this.ordered();
    let sec;
    let prev = changes[0];
    let prevBpm = prev.bpm;
    if (beat <= prev.beat) return beat * 60.0 / prev.bpm;
    sec = prev.beat * 60.0 / prev.bpm;
    let pos = prev.beat;
    const rest = changes.slice(1).concat([null]);
    for (const ch of rest) {
      const segEnd = (ch === null || beat <= ch.beat) ? beat : ch.beat;
      const rampEnd = prev.beat + Math.max(prev.width, 0.0);
      if (prev.width > 0 && pos < rampEnd) {
        const rEnd = Math.min(segEnd, rampEnd);
        if (rEnd > pos) {
          const frac = (rEnd - prev.beat) / prev.width;
          const bpmAtR = prevBpm + (prev.bpm - prevBpm) * Math.min(Math.max(frac, 0.0), 1.0);
          const bpmAtPos = prevBpm + (prev.bpm - prevBpm) * Math.min(Math.max((pos - prev.beat) / prev.width, 0.0), 1.0);
          sec += TempoMap._rampSeconds(rEnd - pos, bpmAtPos, bpmAtR);
          pos = rEnd;
        }
      }
      if (segEnd > pos) {
        sec += (segEnd - pos) * 60.0 / prev.bpm;
        pos = segEnd;
      }
      if (ch === null || beat <= ch.beat) return sec;
      prevBpm = prev.bpm;
      prev = ch;
      pos = ch.beat;
    }
    return sec;
  }
  bpmAt(beat) {
    const changes = this.ordered();
    let prevBpm = changes[0].bpm;
    let cur = changes[0];
    for (const ch of changes) {
      if (ch.beat <= beat + 1e-9) {
        prevBpm = (ch !== cur) ? cur.bpm : prevBpm;
        cur = ch;
      } else break;
    }
    if (cur.width > 0 && cur.beat <= beat && beat < cur.beat + cur.width) {
      const frac = (beat - cur.beat) / cur.width;
      return prevBpm + (cur.bpm - prevBpm) * Math.min(Math.max(frac, 0.0), 1.0);
    }
    return cur.bpm;
  }
}

// ---------------------------------------------------------------- リミックスモデル
let uidCounter = 0;
function nextUid() { uidCounter += 1; return uidCounter; }

function RemixEntity(datamodel, beat, track, width, height, semitone, volume, stopAtEnd, extra) {
  return { datamodel: datamodel, beat: beat, track: track, width: width,
           height: height === undefined ? 1 : height,
           semitone: semitone || 0, volume: volume === undefined ? 100 : volume,
           stop_at_end: !!stopAtEnd, extra: extra || {}, uid: nextUid() };
}

const RHRE_MUSIC_EXTS = ['.mp3', '.ogg', '.wav'];
const KNOWN_TREE_KEYS = new Set(['version', 'databaseVersion', 'playbackStart', 'musicStartSec', 'trackCount',
  'isAutosave', 'midiInstruments', 'musicData', 'entities', 'trackers',
  'timeSignatures', 'remixVoiceSfxVolumes', 'remixVoiceMusicStart', 'remixVoiceMusicTrim']);
const KNOWN_ENTITY_KEYS = new Set(['type', 'beat', 'track', 'width', 'height', 'datamodel', 'semitone', 'volume', 'stopAtEnd']);

// os.path.splitext と同じ(先頭のドットは拡張子とみなさない)
function splitExt(name) {
  const base = String(name || '');
  const slash = base.lastIndexOf('/');
  const file = base.slice(slash + 1);
  const dot = file.lastIndexOf('.');
  if (dot <= 0 || /^\.+$/.test(file.slice(0, dot + 1))) return [base, ''];
  return [base.slice(0, slash + 1 + dot), file.slice(dot)];
}

class Remix {
  constructor(db) {
    this.db = db;
    this.entities = [];
    this.tempo = new TempoMap();
    this.music_volumes = [];
    this.sfx_volumes = [];
    this.playback_start = 0.0;
    this.music_start_sec = 0.0;
    this.music_trim_sec = 0.0;
    this.track_count = 5;
    this.music_bytes = null;    // Uint8Array
    this.music_name = null;
    this.file_path = null;
    this.dirty = false;
    this.time_signatures = [];
    this.extra_tree = {};
    this.extra_files = {};
    this.fixed_widths = 0;
  }
  add(obj, beat, track, width) {
    if (width === undefined || width === null) width = defaultDuration(obj);
    const e = RemixEntity(obj._fullId, beat, track || 0, width);
    this.entities.push(e);
    this.sortEntities();
    this.dirty = true;
    return e;
  }
  sortEntities() { this.entities.sort((a, b) => (a.beat - b.beat) || (a.track - b.track)); }
  entitySpan(e) {
    const obj = this.db.resolve(e.datamodel);
    if (obj && obj.type === 'equidistant') {
      const cues = obj.cues || [];
      let adv = 0;
      cues.forEach((p, i) => { if (i > 0 && g(p, 'track', 0) === 0) adv++; });
      return e.width * (adv + 1);
    }
    return e.width;
  }
  endBeat() {
    let m = 0.0, any = false;
    for (const e of this.entities) { const v = e.beat + this.entitySpan(e); m = any ? Math.max(m, v) : v; any = true; }
    return any ? m : 0.0;
  }

  // .rhre3 の中身(remix.json の木と、zipに入れるファイル)を作る。musicConv は (bytes, name) -> [bytes, name]
  async buildTree(musicConv) {
    let musicBytes = this.music_bytes, musicName = this.music_name;
    if (musicBytes !== null && musicConv) {
      const key = musicBytes.length + '|' + musicName;
      if (this._rhreMusicKey !== key) {
        this._rhreMusicKey = key;
        this._rhreMusic = await musicConv(musicBytes, musicName);
      }
      [musicBytes, musicName] = this._rhreMusic;
    }
    const tempoChanges = this.tempo.ordered();
    const tree = {
      version: 'v3.20.6',
      databaseVersion: this.db.version,
      playbackStart: this.playback_start,
      musicStartSec: this.music_start_sec - this.music_trim_sec,
      trackCount: this.track_count,
      isAutosave: false,
      midiInstruments: 0,
      musicData: Object.assign({ present: this.music_bytes !== null },
        this.music_bytes !== null ? { filename: musicName, extension: splitExt(musicName)[1].replace(/^\./, '') } : {}),
      textures: g(this.extra_tree, 'textures', []),
      entities: this.entities.map(e => {
        const n = Object.assign({}, e.extra || {}, {
          type: 'model', beat: e.beat, track: e.track, width: e.width, height: e.height, datamodel: e.datamodel });
        if (e.semitone) n.semitone = e.semitone;
        if (e.volume !== 100) n.volume = e.volume;
        if (e.stop_at_end) n.stopAtEnd = true;
        return n;
      }),
      trackers: {
        tempos: { trackers: tempoChanges.map((t, i) => ({
          beat: t.beat, seconds: this.tempo.beatsToSeconds(t.beat), bpm: t.bpm, width: t.width,
          swingRatio: t.swing_ratio, swingDivision: t.swing_division, isImmutable: i === 0 })) },
        musicVolumes: { trackers: this.music_volumes },
      },
      remixVoiceSfxVolumes: this.sfx_volumes,
      remixVoiceMusicStart: this.music_start_sec,
      remixVoiceMusicTrim: this.music_trim_sec,
      timeSignatures: this.time_signatures,
    };
    for (const k of Object.keys(this.extra_tree)) if (!(k in tree)) tree[k] = this.extra_tree[k];
    const files = [['remix.json', new TextEncoder().encode(JSON.stringify(tree))]];
    if (musicBytes !== null) files.push(['music.bin', musicBytes]);
    for (const name of Object.keys(this.extra_files)) files.push([name, this.extra_files[name]]);
    return files;
  }

  // zip の中身({名前: Uint8Array})から読む。見つからなかった datamodel の一覧を返す
  loadFiles(files, path) {
    const tree = JSON.parse(new TextDecoder('utf-8').decode(files['remix.json']));
    this.music_bytes = files['music.bin'] !== undefined ? files['music.bin'] : null;
    this.extra_files = {};
    for (const n of Object.keys(files)) if (n !== 'remix.json' && n !== 'music.bin') this.extra_files[n] = files[n];
    this.extra_tree = {};
    for (const k of Object.keys(tree)) if (!KNOWN_TREE_KEYS.has(k)) this.extra_tree[k] = tree[k];
    this.time_signatures = (g(tree, 'timeSignatures', []) || []).slice();
    this.playback_start = g(tree, 'playbackStart', 0.0);
    this.music_start_sec = g(tree, 'musicStartSec', 0.0);
    this.music_trim_sec = 0.0;
    if ('remixVoiceMusicStart' in tree) {
      this.music_start_sec = g(tree, 'remixVoiceMusicStart', 0.0);
      this.music_trim_sec = g(tree, 'remixVoiceMusicTrim', 0.0);
    }
    this.track_count = g(tree, 'trackCount', 5);
    const music = g(tree, 'musicData', {});
    this.music_name = music.present ? g(music, 'filename', null) : null;
    this.entities = [];
    const missing = [];
    for (const node of g(tree, 'entities', [])) {
      if (node.type !== 'model') continue;
      const dm = g(node, 'datamodel', '');
      const obj = this.db.resolve(dm);
      if (obj === null) missing.push(dm);
      const extra = {};
      for (const k of Object.keys(node)) if (!KNOWN_ENTITY_KEYS.has(k)) extra[k] = node[k];
      this.entities.push(RemixEntity(
        obj ? obj._fullId : dm, g(node, 'beat', 0.0), g(node, 'track', 0),
        g(node, 'width', obj ? defaultDuration(obj) : 1.0), g(node, 'height', 1),
        g(node, 'semitone', 0), g(node, 'volume', 100), !!g(node, 'stopAtEnd', false), extra));
    }
    this.sortEntities();
    this.fixed_widths = 0;
    for (const e of this.entities) {
      const obj = this.db.resolve(e.datamodel);
      if (obj === null || (obj.type !== 'pattern' && obj.type !== 'randomCue') || obj.stretchable) continue;
      const natural = defaultDuration(obj);
      if (Math.abs(e.width - natural) > 1e-6) { e.width = natural; this.fixed_widths += 1; }
    }
    const loaded = (((g(tree, 'trackers', {}) || {}).tempos || {}).trackers || []).map(t =>
      TempoChange(g(t, 'beat', 0.0), g(t, 'bpm', 120.0), g(t, 'width', 0.0), g(t, 'swingRatio', 50), g(t, 'swingDivision', 1.0)));
    this.tempo.changes = loaded.length ? loaded : [TempoChange(0.0, 120.0)];
    this.tempo.sort();
    this.music_volumes = (((g(tree, 'trackers', {}) || {}).musicVolumes || {}).trackers) || [];
    this.sfx_volumes = g(tree, 'remixVoiceSfxVolumes', []) || [];
    this.file_path = path;
    this.dirty = false;
    return missing;
  }
}

// 長さの計算でパターンの中の参照先を引くための、いま使っている効果音データベース
let durationDb = null;

function pointerDuration(owner, pointer, depth) {
  const d = pointer.duration || 0;
  if (d > 0) return d;
  const db = durationDb;
  const target = db !== null ? db.resolve(String(pointer.id).split('*').join(g(owner, '_game', ''))) : null;
  if (target === null || depth > 8) return 1.0;
  return defaultDuration(target, depth + 1);
}

function defaultDuration(obj, depth) {
  depth = depth || 0;
  const t = obj.type;
  if (t === 'cue') return g(obj, 'duration', 1.0);
  if (t === 'pattern') {
    let m = null;
    for (const c of obj.cues) { const v = g(c, 'beat', 0.0) + pointerDuration(obj, c, depth); m = m === null ? v : Math.max(m, v); }
    return m === null ? 1.0 : m;
  }
  if (t === 'keepTheBeat') return g(obj, 'defaultDuration', 2.0);
  if (t === 'randomCue') {
    let m = null;
    for (const c of obj.cues) { const v = pointerDuration(obj, c, depth); m = m === null ? v : Math.max(m, v); }
    return m === null ? 1.0 : m;
  }
  if (t === 'equidistant') return g(obj, 'distance', 1.0);
  return 1.0;
}

// ---------------------------------------------------------------- 音の小道具
// np.interp(np.linspace(0, len-1, n), arange(len), x) と同じ結果を出す
function interpLinspace(src, n) {
  const len = src.length;
  const out = new Float32Array(n);
  if (n <= 0) return out;
  if (len === 1) { out.fill(src[0]); return out; }
  const stop = len - 1;
  const step = n > 1 ? stop / (n - 1) : 0;
  for (let i = 0; i < n; i++) {
    const x = (i === n - 1 && n > 1) ? stop : i * step;
    let j = Math.floor(x);
    if (j >= stop) { out[i] = src[stop]; continue; }
    if (j < 0) j = 0;
    const slope = src[j + 1] - src[j];
    out[i] = slope * (x - j) + src[j];
  }
  return out;
}
// np.interp(pos, arange(len), x)(pos は Float64Array で、0〜len-1 に収まっている)
function interpAt(src, pos) {
  const len = src.length;
  const out = new Float32Array(pos.length);
  const last = len - 1;
  for (let i = 0; i < pos.length; i++) {
    const x = pos[i];
    if (x <= 0) { out[i] = src[0]; continue; }
    if (x >= last) { out[i] = src[last]; continue; }
    const j = Math.floor(x);
    out[i] = (src[j + 1] - src[j]) * (x - j) + src[j];
  }
  return out;
}
function stereoMap(buf, fn) {
  const L = fn(buf.L);
  const R = buf.R === buf.L ? L : fn(buf.R);
  return { L: L, R: R, length: L.length };
}
function sliceBuf(buf, a, b) {
  a = Math.max(0, a); b = Math.min(buf.length, b === undefined ? buf.length : b);
  if (b < a) b = a;
  if (a === 0 && b === buf.length) return buf;
  return stereoMap(buf, x => x.subarray(a, b));
}
function concatBuf(parts, n) {
  const mk = key => {
    const out = new Float32Array(n);
    let o = 0;
    for (const p of parts) {
      const src = p[key];
      const m = Math.min(src.length, n - o);
      if (m <= 0) break;
      out.set(m === src.length ? src : src.subarray(0, m), o);
      o += m;
    }
    return out;
  };
  const mono = parts.every(p => p.L === p.R);
  const L = mk('L');
  return { L: L, R: mono ? L : mk('R'), length: n };
}
// factor倍の速さにする(ピッチも変わる簡易方式)。AudioEngine.resample と同じ
function resample(buf, factor) {
  if (Math.abs(factor - 1.0) < 1e-6 || buf.length === 0) return buf;
  const n = Math.max(int(buf.length / factor), 1);
  return stereoMap(buf, x => interpLinspace(x, n));
}

// ピッチを保ったまま速さを変える(WSOLA)。stretch>1 で速く(短く)なる。
// ffmpeg の atempo と同じ考え方(窓をずらして、いちばんよく似た位置でつなぐ)
function timeStretch(buf, stretch) {
  const n = buf.length;
  const outLen = Math.max(1, Math.round(n / stretch));
  const W = 2048, HS = W / 2, DELTA = 512;
  const win = new Float32Array(W);
  for (let i = 0; i < W; i++) win[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / W);
  const mono = new Float32Array(n + W * 2 + DELTA * 2);
  const off = W + DELTA;   // 前後に余白をつけて、はみ出しを気にしなくてよいようにする
  for (let i = 0; i < n; i++) mono[off + i] = (buf.L[i] + buf.R[i]) * 0.5;
  const outL = new Float32Array(outLen + W);
  const outR = buf.L === buf.R ? null : new Float32Array(outLen + W);
  const norm = new Float32Array(outLen + W);
  const at = (arr, i) => (i >= 0 && i < n ? arr[i] : 0);
  let prevPos = 0;   // 前の窓を取った入力の位置
  for (let k = 0; k * HS < outLen; k++) {
    const nominal = Math.round(k * HS * stretch);
    let best = nominal;
    if (k > 0) {
      const target = prevPos + HS;   // 前の窓の自然な続き
      let bestScore = -Infinity;
      const lo = nominal - DELTA, hi = nominal + DELTA;
      for (let d = lo; d <= hi; d += 2) {
        let s = 0;
        for (let i = 0; i < W; i += 8) s += mono[off + d + i] * mono[off + target + i];
        if (s > bestScore) { bestScore = s; best = d; }
      }
      // まわりを1刻みで詰める
      for (let d = best - 1; d <= best + 1; d++) {
        let s = 0;
        for (let i = 0; i < W; i += 4) s += mono[off + d + i] * mono[off + target + i];
        if (s > bestScore) { bestScore = s; best = d; }
      }
    }
    const o = k * HS;
    for (let i = 0; i < W; i++) {
      const w = win[i];
      outL[o + i] += at(buf.L, best + i) * w;
      if (outR) outR[o + i] += at(buf.R, best + i) * w;
      norm[o + i] += w;
    }
    prevPos = best;
  }
  for (let i = 0; i < outLen; i++) {
    const w = norm[i] > 1e-3 ? norm[i] : 1;
    outL[i] /= w;
    if (outR) outR[i] /= w;
  }
  const L = outL.subarray(0, outLen);
  return { L: L, R: outR ? outR.subarray(0, outLen) : L, length: outLen };
}

// メトロノームの音(editing._click と同じ)
function makeClick(freq, length, gain) {
  length = length || 0.035; gain = gain === undefined ? 0.5 : gain;
  const n = int(length * SR);
  const w = new Float32Array(n);
  for (let i = 0; i < n; i++) { const t = i / SR; w[i] = Math.sin(2 * Math.PI * freq * t) * Math.exp(-t * 90) * gain; }
  return { L: w, R: w, length: n };
}
const CLICK_NORMAL = makeClick(1100);
const CLICK_ACCENT = makeClick(1650, 0.035, 0.6);

// ---------------------------------------------------------------- オーディオエンジン
const TAIL_SEC = 90.0;

class AudioEngine {
  // loader: async (path) -> ArrayBuffer、decoder: async (ArrayBuffer, name) -> {L, R, length}(44100Hz)
  constructor(db, loader, decoder) {
    this.db = db;
    this.loader = loader;
    this.decoder = decoder;
    this.raw = new Map();        // path -> 素のデコード結果(44100Hz)。伸縮した版を作るときに使う(別枠で古いものから捨てる)
    this.rawBytes = 0;
    this.rawLimit = 128 * 1024 * 1024;
    this.pins = new Map();       // 名札 -> いま鳴らす・書き出すリミックスに要る音のキー(キャッシュから捨てない)
    this.cache = new Map();      // `${path}|${stretch}|${boost}` -> 音
    this.cacheBytes = 0;
    this.cacheLimit = 384 * 1024 * 1024;
    this.pending = new Map();
    this.normalize = true;
    this.gba_boost = 1.6;
    this.timeStretching = true;  // ピッチを保ったまま伸縮する(Python版で ffmpeg があるときと同じ)
    this._pad_sec = 0.0;
    this._pitch_benders = [];
    this._cur_uid = 0;
    this.musicKey = null; this.musicArr = null;
  }

  _gameIdFromPath(path) {
    const parts = path.split('/');
    return parts.length >= 2 ? parts[parts.length - 2] : '';
  }

  _boostFor(path) {
    if (!this.normalize) return false;
    const gm = this.db.games[this._gameIdFromPath(path)];
    return !!(gm && gm.series === 'tengoku');
  }

  // 必要な音をネットワーク(または保存済み)から取ってデコードしておく
  async ensure(path, stretch) {
    stretch = pyRound(stretch, 4);
    const key = path + '|' + stretch + '|' + (this._boostFor(path) ? 1 : 0);
    if (this.cache.has(key)) return;
    if (this.pending.has(key)) return this.pending.get(key);
    const p = (async () => {
      let raw = this.raw.get(path);
      if (!raw) {
        const bytes = await this.loader(path);
        raw = await this.decoder(bytes, path);
        if (!raw) return;
        this._putRaw(path, raw);
      }
      let buf = raw;
      if (Math.abs(stretch - 1.0) > 1e-4) buf = timeStretch(raw, stretch);
      if (this._boostFor(path)) buf = this._boost(buf);
      this._put(key, buf);
    })().finally(() => this.pending.delete(key));
    this.pending.set(key, p);
    return p;
  }

  _boost(raw) {
    let peak = 0;
    const scan = a => { for (let i = 0; i < a.length; i++) { const v = Math.abs(a[i]); if (v > peak) peak = v; } };
    scan(raw.L); if (raw.R !== raw.L) scan(raw.R);
    if (peak > 1e-6) {
      const gain = Math.min(this.gba_boost, 0.97 / peak);
      // numpy と同じく、倍率を float32 にしてから掛ける
      const gf = fround(gain);
      if (gain > 1.001) return stereoMap(raw, a => { const o = new Float32Array(a.length); for (let i = 0; i < a.length; i++) o[i] = a[i] * gf; return o; });
    }
    return raw;
  }

  _putRaw(path, raw) {
    const size = b => b.length * (b.L === b.R ? 4 : 8);
    this.raw.set(path, raw);
    this.rawBytes += size(raw);
    while (this.rawBytes > this.rawLimit && this.raw.size > 1) {
      const old = this.raw.keys().next().value;
      this.rawBytes -= size(this.raw.get(old));
      this.raw.delete(old);
    }
  }

  // 上限を超えたら古いものから捨てる。ただし、いまのリミックスに要る音(pinned)は残す
  // (ブラウザ版は先に全部の音を用意してから鳴らすので、途中で捨てると音が抜ける)
  _put(key, buf) {
    if (this.cache.has(key)) return;
    const size = b => b.length * (b.L === b.R ? 4 : 8);
    this.cache.set(key, buf);
    this.cacheBytes += size(buf);
    if (this.cacheBytes <= this.cacheLimit) return;
    for (const old of [...this.cache.keys()]) {
      if (this.cacheBytes <= this.cacheLimit) break;
      if (old === key || this._pinned(old)) continue;
      this.cacheBytes -= size(this.cache.get(old));
      this.cache.delete(old);
    }
  }
  _pinned(key) { for (const set of this.pins.values()) if (set.has(key)) return true; return false; }
  unpin(tag) { this.pins.delete(tag); }
  _key(path, stretch) { return path + '|' + pyRound(stretch, 4) + '|' + (this._boostFor(path) ? 1 : 0); }

  // デコード済みの音(無ければ null)
  decoded(path, stretch) {
    stretch = pyRound(stretch, 4);
    const key = path + '|' + stretch + '|' + (this._boostFor(path) ? 1 : 0);
    const b = this.cache.get(key);
    if (b) { this.cache.delete(key); this.cache.set(key, b); }   // 最近使ったものを後ろへ
    return b || null;
  }

  cacheClear() {
    this.cache.clear(); this.raw.clear(); this.cacheBytes = 0; this.rawBytes = 0;
  }

  // 音楽(効果音のキャッシュとは別に1つだけ覚えておく)
  async loadMusic(remix) {
    if (remix.music_bytes === null) return null;
    const key = remix.music_bytes.length + '|' + remix.music_name;
    if (this.musicKey === key && this.musicArr) return this.musicArr;
    if (this.musicPending && this.musicPending.key === key) return this.musicPending.p;
    const p = (async () => {
      const ab = remix.music_bytes.buffer.slice(remix.music_bytes.byteOffset, remix.music_bytes.byteOffset + remix.music_bytes.byteLength);
      const arr = await this.decoder(ab, remix.music_name || 'music');
      this.musicKey = key; this.musicArr = arr;
      return arr;
    })().finally(() => { this.musicPending = null; });
    this.musicPending = { key: key, p: p };
    return p;
  }
  musicAudio(remix) {
    if (remix.music_bytes === null) return null;
    const key = remix.music_bytes.length + '|' + remix.music_name;
    return this.musicKey === key ? this.musicArr : null;
  }

  // ------------------------------------------------ 展開
  expandObj(obj, beat, width, vol, semitone, out, depth, rng, entSemitone, stopAtEnd, entEndBeat) {
    if (obj === null || obj === undefined || depth > 6) return;
    if (!rng) rng = new PyRandom(0);
    const self = this;
    function pointer(p, baseBeat, scale, forceDur) {
      scale = scale === undefined ? 1.0 : scale;
      const cid = String(p.id).split('*').join(obj._game);
      const child = self.db.resolve(cid);
      if (child === null) return;
      const dur = (forceDur !== undefined && forceDur !== null) ? forceDur : (p.duration || defaultDuration(child)) * scale;
      self.expandObj(child, baseBeat + g(p, 'beat', 0.0) * scale, dur, vol * (g(p, 'volume', 100) / 100.0),
                     semitone + g(p, 'semitone', 0), out, depth + 1, rng, entSemitone, stopAtEnd, entEndBeat);
    }
    const t = obj.type;
    if (t === 'cue') {
      const totalSemitone = semitone + (obj.repitchable ? entSemitone : 0);
      const cut = stopAtEnd ? entEndBeat : null;
      out.push([obj, beat, width, vol, totalSemitone, cut, this._randomCents(obj, beat)]);
    } else if (t === 'pattern') {
      const base = defaultDuration(obj);
      const scale = (obj.stretchable && base > 0) ? width / base : 1.0;
      for (const p of obj.cues) pointer(p, beat, scale);
    } else if (t === 'keepTheBeat') {
      const cues = obj.cues;
      if (cues && cues.length) {
        const pdur = p => {
          const child = self.db.resolve(String(p.id).split('*').join(obj._game));
          return p.duration || (child ? defaultDuration(child) : 1.0);
        };
        let last = cues[0];
        for (const p of cues) if (g(p, 'beat', 0.0) > g(last, 'beat', 0.0)) last = p;
        const span = g(last, 'beat', 0.0) + pdur(last);
        const seq = Math.max(g(obj, 'defaultDuration', 2.0), span);
        let index = 0;
        for (;;) {
          const cycle = Math.floor(index / cues.length);
          const p = cues[index % cues.length];
          const rel = g(p, 'beat', 0.0) + cycle * seq;
          if (rel >= width - 1e-9) break;
          pointer(p, beat + cycle * seq);
          index += 1;
        }
      }
    } else if (t === 'randomCue') {
      pointer(rng.choice(obj.cues), beat, 1.0, width);
    } else if (t === 'equidistant') {
      const step = obj.stretchable ? width : g(obj, 'distance', width);
      let rel = 0.0;
      obj.cues.forEach((p, i) => {
        if (g(p, 'track', 0) === 0 && i > 0) rel += step;
        const p2 = Object.assign({}, p, { beat: 0.0 });
        pointer(p2, beat + rel, 1.0, step);
      });
    }
  }

  collectPitchBenders(remix) {
    const out = [];
    for (const e of remix.entities) {
      const obj = this.db.resolve(e.datamodel);
      if (obj !== null && obj.type === 'pitchBenderEntity') out.push([e.beat, e.beat + e.width, e.semitone]);
    }
    out.sort((a, b) => (a[0] - b[0]) || (a[1] - b[1]) || (a[2] - b[2]));
    return out;
  }

  _randomCents(obj, beat) {
    let lo = int(obj.randomPitchLowCents || 0);
    let hi = int(obj.randomPitchHighCents || 0);
    if (lo === 0 && hi === 0) return 0;
    if (lo > hi) { const t = lo; lo = hi; hi = t; }
    const key = new TextEncoder().encode(`${this._cur_uid}|${pyFixed(beat, 4)}|${obj._fullId || ''}`);
    return lo + crc32(key) % (hi - lo + 1);
  }

  expandEntity(remix, e) {
    const obj = this.db.resolve(e.datamodel);
    const out = [];
    if (obj === null) return out;
    this._cur_uid = e.uid || 0;
    this.expandObj(obj, e.beat, e.width, e.volume / 100.0, 0, out, 0, new PyRandom(e.uid || 0),
                   e.semitone, !!e.stop_at_end, e.beat + e.width);
    return out;
  }

  static sfxGainAt(remix, beat) {
    let gain = 1.0;
    const vs = (remix.sfx_volumes || []).slice().sort((a, b) => g(a, 'beat', 0) - g(b, 'beat', 0));
    for (const v of vs) {
      if (g(v, 'beat', 0) <= beat + 1e-9) gain = g(v, 'volume', 100) / 100.0;
      else break;
    }
    return gain;
  }

  // 1つのキューに要る音(パスと伸縮率)。_renderCue と同じ判断で選ぶ
  _needs(tempo, obj, beat, durBeats, depth, out) {
    const path = this.db.soundPath(obj._fullId);
    if (path === null) return;
    let stretch = 1.0;
    const baseBpm = obj.baseBpm;
    if (baseBpm) {
      const ratio = tempo.bpmAt(beat) / baseBpm;
      if (!(obj.useTimeStretching === false || !this.timeStretching)) stretch = ratio;
    }
    out.set(path + '|' + pyRound(stretch, 4), [path, stretch]);
    if (depth === 0) {
      if (obj.introSound) {
        const io = this.db.resolve(String(obj.introSound).split('*').join(obj._game));
        if (io !== null) this._needs(tempo, io, beat, defaultDuration(io), depth + 1, out);
      }
      if (obj.endingSound) {
        const eo = this.db.resolve(String(obj.endingSound).split('*').join(obj._game));
        if (eo !== null) this._needs(tempo, eo, beat + durBeats, defaultDuration(eo), depth + 1, out);
      }
    }
  }

  // events の音をすべて用意する。progress(読み込んだ数, 全部の数)
  // pinTag を渡すと、用意した音をその名札で残しておく(unpin で外す)
  async prepareEvents(tempo, events, progress, pinTag) {
    const need = new Map();
    for (const ev of events) this._needs(tempo, ev[0], ev[1], ev[2], 0, need);
    if (pinTag) this.pins.set(pinTag, new Set([...need.values()].map(([p, st]) => this._key(p, st))));
    const list = [...need.values()].filter(([p, s]) => !this.decoded(p, s));
    let done = 0;
    const total = list.length;
    let i = 0;
    const errors = [];
    const worker = async () => {
      while (i < list.length) {
        const [p, s] = list[i++];
        try { await this.ensure(p, s); } catch (e) { errors.push([p, e]); }
        done++;
        if (progress) progress(done, total);
      }
    };
    await Promise.all(Array.from({ length: Math.min(8, list.length) }, worker));
    return errors;
  }

  // 1つのキューの音を作る(RHRE CueEntity の再生仕様に準拠。_render_cue と同じ)。
  // 書き込む先には触らず、[{pos, buf, vol}](pos はミックス先の先頭からのサンプル位置)を返す
  _renderCue(pieces, tempo, obj, beat, durBeats, vol, semitone, depth, cutBeat, cents, offset, pad, benders) {
    depth = depth || 0; cents = cents || 0; offset = offset || 0;
    const cueId = obj._fullId;
    const path = this.db.soundPath(cueId);
    if (path === null) return;
    const startSec = tempo.beatsToSeconds(beat) - g(obj, 'earliness', 0.0);
    const durSec = tempo.beatsToSeconds(beat + durBeats) - tempo.beatsToSeconds(beat);
    const isFillbots = /^fillbots(.+)?\/water/.test(cueId);

    let stretch = 1.0, rateBpm = 1.0;
    const baseBpm = obj.baseBpm;
    if (baseBpm) {
      const ratio = tempo.bpmAt(beat) / baseBpm;
      if (obj.useTimeStretching === false || !this.timeStretching) rateBpm = ratio;
      else stretch = ratio;
    }
    let buf = this.decoded(path, stretch);
    if (buf === null || buf.length === 0) return;

    let rate = (semitone ? Math.pow(2, semitone / 12.0) : 1.0) * rateBpm;
    if (cents) rate *= Math.pow(2, cents / 1200.0);
    const need = int(durSec * SR);

    let bend = null;
    benders = benders !== undefined && benders !== null ? benders : this._pitch_benders;
    if (obj.pitchBending && benders && benders.length) {
      for (const [b0, b1, semi] of benders) {
        if (semi && b0 < beat + durBeats && beat < b1) { bend = [b0, b1, semi]; break; }
      }
    }

    if (isFillbots && need > 0) {
      const spb = 60.0 / tempo.bpmAt(beat);
      const c0 = durBeats <= 3 ? (-0.2 * durBeats + 1.2) : (-0.025 * durBeats + 0.675);
      const pos = new Float64Array(need);
      let acc = 0; const last = buf.length - 1;
      for (let i = 0; i < need; i++) {
        const tb = (i / SR) / spb;
        acc += (0.6 / durBeats) * tb + c0;
        pos[i] = Math.min(Math.max(acc, 0), last);
      }
      buf = stereoMap(buf, x => interpAt(x, pos));
    } else if (bend !== null && need > 0) {
      const [b0, b1, bendSemi] = bend;
      const s0 = tempo.beatsToSeconds(b0), s1 = tempo.beatsToSeconds(b1);
      const ramp = 0.05;
      const pos = new Float64Array(need);
      let acc = 0; const last = buf.length - 1;
      for (let i = 0; i < need; i++) {
        const ts = i / SR + startSec;
        const amt = Math.min(Math.max((ts - s0) / ramp, 0.0), 1.0) * Math.min(Math.max((s1 - ts) / ramp, 0.0), 1.0);
        const semis = semitone + bendSemi * amt;
        acc += Math.pow(2.0, semis / 12.0) * rateBpm;
        pos[i] = Math.min(Math.max(acc, 0), last);
      }
      buf = stereoMap(buf, x => interpAt(x, pos));
    } else {
      if (obj.loops && need > 0) {
        const needSrc = int(need * rate) + 8;
        const loopEndSec = Number(obj.loopEnd || 0.0) || 0.0;
        let loopEnd;
        if (loopEndSec <= 0) loopEnd = buf.length;
        else if (loopEndSec > 600) loopEnd = 0;
        else loopEnd = Math.min(int(loopEndSec * SR / Math.max(stretch, 1e-6)), buf.length);
        if (loopEnd > 0) {
          let loopStart = int(g(obj, 'loopStart', 0.0) * SR / Math.max(stretch, 1e-6));
          loopStart = Math.max(0, Math.min(loopStart, loopEnd - 1));
          const head = sliceBuf(buf, 0, loopEnd);
          if (head.length >= needSrc) buf = sliceBuf(head, 0, needSrc);
          else {
            let region = sliceBuf(buf, loopStart, loopEnd);
            if (region.length < 1) region = sliceBuf(buf, Math.max(0, loopEnd - 1), loopEnd);
            const reps = Math.floor((needSrc - head.length) / Math.max(region.length, 1)) + 1;
            const parts = [head];
            for (let r = 0; r < reps; r++) parts.push(region);
            buf = concatBuf(parts, Math.min(needSrc, head.length + region.length * reps));
          }
        } else {
          buf = sliceBuf(buf, 0, needSrc);
        }
      }
      if (rate !== 1.0) buf = resample(buf, rate);
      if (need > 0 && (obj.loops || baseBpm)) buf = sliceBuf(buf, 0, need);
    }

    if (cutBeat !== null && cutBeat !== undefined) {
      let cutLen = int((tempo.beatsToSeconds(cutBeat) - startSec) * SR);
      if (cutLen < buf.length) {
        cutLen = Math.max(cutLen, 1);
        const fade = Math.min(int(0.008 * SR), cutLen);
        const cutOne = x => {
          const o = x.slice(0, cutLen);
          if (fade > 1) {
            // np.linspace(1.0, 0.0, fade) を float32 にしたものを掛ける
            const step = -1.0 / (fade - 1);
            for (let i = 0; i < fade; i++) {
              const lv = fround(i === fade - 1 ? 0.0 : 1.0 + i * step);
              o[cutLen - fade + i] = o[cutLen - fade + i] * lv;
            }
          }
          return o;
        };
        buf = stereoMap(buf, cutOne);
      }
    }

    pad = (pad === undefined || pad === null) ? this._pad_sec : pad;
    const pos = int((startSec + pad) * SR) - offset;
    pieces.push({ pos: pos, buf: buf, vol: vol });

    if (depth === 0) {
      const intro = obj.introSound;
      if (intro) {
        const iobj = this.db.resolve(String(intro).split('*').join(obj._game));
        if (iobj !== null) this._renderCue(pieces, tempo, iobj, beat, defaultDuration(iobj), vol, semitone, depth + 1, cutBeat, 0, offset, pad, benders);
      }
      const ending = obj.endingSound;
      if (ending) {
        const eobj = this.db.resolve(String(ending).split('*').join(obj._game));
        if (eobj !== null) this._renderCue(pieces, tempo, eobj, beat + durBeats, defaultDuration(eobj), vol, semitone, depth + 1, null, 0, offset, pad, benders);
      }
    }
  }

  // ------------------------------------------------ ミキサー
  // render と再生(少しずつ作る)の両方で使う。mode が 'render' なら AudioEngine.render と、
  // 'stream' なら prepare_stream / stream_window と同じ位置計算をする
  _events(remix) {
    const events = [];
    for (const e of remix.entities) for (const ev of this.expandEntity(remix, e)) events.push(ev);
    return events;
  }

  // AudioEngine.render(remix) の準備。music は読み込み済みであること
  makeRenderMixer(remix) {
    const tempo = remix.tempo;
    this._pitch_benders = this.collectPitchBenders(remix);
    const events = this._events(remix);
    let endBeat = remix.endBeat();
    for (const ev of events) endBeat = Math.max(endBeat, ev[1] + ev[2]);
    let endSec = tempo.beatsToSeconds(endBeat) + 3.0;
    const music = this.musicAudio(remix);
    const trim = Math.max(remix.music_trim_sec || 0.0, 0.0);
    if (remix.music_bytes !== null && music !== null) {
      endSec = Math.max(endSec, music.length / SR - trim + remix.music_start_sec + 1.0);
    }
    let padSec = 0.0;
    for (const ev of events) {
      const s = tempo.beatsToSeconds(ev[1]) - g(ev[0], 'earliness', 0.0);
      if (s < 0) padSec = Math.max(padSec, -s);
    }
    if (music !== null && remix.music_start_sec < 0) padSec = Math.max(padSec, -remix.music_start_sec);
    this._pad_sec = padSec;
    const total = int((endSec + padSec) * SR) + SR;
    const evs = events.map(ev => {
      const vol = ev[3] * AudioEngine.sfxGainAt(remix, ev[1]);
      return { ev: [ev[0], ev[1], ev[2], vol, ev[4], ev[5], ev[6]] };
    });
    return new Mixer(this, { mode: 'render', tempo: tempo, events: evs, benders: this._pitch_benders, pad: padSec,
                             music: music, musicStart: remix.music_start_sec, trim: trim,
                             musicVolumes: remix.music_volumes.slice().sort((a, b) => g(a, 'beat', 0) - g(b, 'beat', 0)),
                             total: total, ticks: [] });
  }

  // AudioEngine.render と同じ: [{L, R, length}, 開始秒]
  render(remix, fromBeat) {
    const mx = this.makeRenderMixer(remix);
    const out = mx.window(0, mx.total);
    return [out, remix.tempo.beatsToSeconds(fromBeat || 0) + mx.pad];
  }

  // prepare_stream と同じ(編集中に中身が変わっても困らないよう、使うものはここで写し取る)
  prepareStream(remix, fromBeat, ticks) {
    const tempo = remix.tempo.clone();
    const benders = this.collectPitchBenders(remix);
    const events = [];
    for (const e of remix.entities) {
      for (const ev of this.expandEntity(remix, e)) {
        events.push([ev[0], ev[1], ev[2], ev[3] * AudioEngine.sfxGainAt(remix, ev[1]), ev[4], ev[5], ev[6]]);
      }
    }
    let endBeat = remix.endBeat();
    for (const ev of events) endBeat = Math.max(endBeat, ev[1] + ev[2]);
    let endSec = tempo.beatsToSeconds(endBeat) + 3.0;
    const music = this.musicAudio(remix);
    const trim = Math.max(remix.music_trim_sec || 0.0, 0.0);
    if (music !== null) endSec = Math.max(endSec, music.length / SR - trim + remix.music_start_sec + 1.0);
    const startSec = tempo.beatsToSeconds(fromBeat);
    const timed = events.map(ev => ({
      t0: tempo.beatsToSeconds(ev[1]) - g(ev[0], 'earliness', 0.0),
      t1: tempo.beatsToSeconds(ev[1] + ev[2]), ev: ev }));
    timed.sort((a, b) => a.t0 - b.t0);
    return new Mixer(this, { mode: 'stream', tempo: tempo, benders: benders, events: timed, startSec: startSec,
                             n: Math.max(int((endSec - startSec) * SR), Math.floor(SR / 10)),
                             music: music, musicStart: remix.music_start_sec, trim: trim,
                             musicVolumes: JSON.parse(JSON.stringify(remix.music_volumes)).sort((a, b) => g(a, 'beat', 0) - g(b, 'beat', 0)),
                             ticks: (ticks || []).map(([b, acc]) => [tempo.beatsToSeconds(b), acc]), pad: 0.0 });
  }
}

const NO_PIECES = [];

// いくつかの窓に分けてミックスする。キューの音は1回だけ作って、鳴り終わるまで覚えておく
class Mixer {
  constructor(engine, st) {
    this.engine = engine;
    Object.assign(this, st);
    this.pieceCache = new Map();
    this.offsetBase = st.mode === 'stream' ? int(st.startSec * SR) : 0;
  }

  // 準備したもののうち、a〜b サンプル目を作る。stream ならカーソルから、render なら全体の先頭から
  window(a, b) {
    const n = b - a;
    const L = new Float32Array(n), R = new Float32Array(n);
    const out = { L: L, R: R, length: n };
    const offset = this.offsetBase + a;
    const tempo = this.tempo;
    // 音楽
    const m = this.music;
    if (m !== null && m !== undefined) {
      if (this.mode === 'stream') {
        const w0Sec = offset / SR;
        const m0 = offset - int(this.musicStart * SR) + int(this.trim * SR);
        const src0 = Math.max(m0, 0), dst0 = Math.max(-m0, 0);
        const cnt = Math.min(n - dst0, m.length - src0);
        if (cnt > 0) {
          let gain = null;
          if (this.musicVolumes.length) {
            gain = new Float32Array(cnt).fill(1);
            for (const mv of this.musicVolumes) {
              const s = int((tempo.beatsToSeconds(g(mv, 'beat', 0)) - w0Sec) * SR) - dst0;
              if (s < cnt) gain.fill(g(mv, 'volume', 100) / 100.0, Math.max(s, 0));
            }
          }
          addMusic(out, dst0, m, src0, cnt, gain);
        }
      } else {
        // render: 先頭の無音カット → pos0 から置く。音量チェンジは pos0 から数えた位置
        const trimS = this.trim > 0 ? int(this.trim * SR) : 0;
        let pos0 = int((this.musicStart + this.pad) * SR);
        let skip = 0;
        if (pos0 < 0) { skip = -pos0; pos0 = 0; }
        const segLen = Math.max(0, Math.min(m.length - trimS - skip, this.total - pos0));
        // この窓 [offset, offset+n) と [pos0, pos0+segLen) の重なり
        const o0 = Math.max(offset, pos0), o1 = Math.min(offset + n, pos0 + segLen);
        if (o1 > o0) {
          const cnt = o1 - o0;
          const segStart = o0 - pos0;    // seg の中の位置
          let gain = null;
          if (this.musicVolumes.length) {
            gain = new Float32Array(cnt).fill(1);
            for (const mv of this.musicVolumes) {
              const s = int((tempo.beatsToSeconds(g(mv, 'beat', 0)) + this.pad) * SR) - pos0;   // seg の中の位置
              const gv = g(mv, 'volume', 100) / 100.0;
              if (s < segLen) gain.fill(gv, Math.max(Math.max(s, 0) - segStart, 0));
            }
          }
          addMusic(out, o0 - offset, m, trimS + skip + segStart, cnt, gain);
        }
      }
    }
    // 効果音
    const w0Sec = offset / SR, w1Sec = w0Sec + n / SR;
    const evs = this.events;
    for (let i = 0; i < evs.length; i++) {
      const item = evs[i];
      if (this.mode === 'stream') {
        if (item.t0 >= w1Sec) break;
        if (Math.max(item.t1, item.t0 + TAIL_SEC) < w0Sec) { this.pieceCache.set(i, NO_PIECES); continue; }
      }
      let pieces = this.pieceCache.get(i);
      if (!pieces) {
        pieces = [];
        const [obj, beat, dur, vol, semi, cut, cents] = item.ev;
        this.engine._renderCue(pieces, tempo, obj, beat, dur, vol, semi, 0, cut, cents, 0,
                               this.mode === 'stream' ? 0.0 : this.pad, this.benders);
        this.pieceCache.set(i, pieces);
      }
      let alive = false;
      for (const pc of pieces) {
        const start = pc.pos - offset;
        if (start + pc.buf.length > n) alive = true;
        addPiece(out, start, pc.buf, pc.vol, this.mode === 'render' ? this.total - offset : n);
      }
      if (!alive) this.pieceCache.set(i, NO_PIECES);   // 鳴り終わった。もう作らない
    }
    // メトロノーム
    if (this.ticks && this.ticks.length) {
      for (const [t, accent] of this.ticks) {
        const pos = int(t * SR) - offset;
        const click = accent ? CLICK_ACCENT : CLICK_NORMAL;
        if (pos + click.length <= 0 || pos >= n) continue;
        const c0 = Math.max(-pos, 0), c1 = Math.min(click.length, n - pos);
        for (let c = c0; c < c1; c++) { L[pos + c] += click.L[c]; R[pos + c] += click.R[c]; }
      }
    }
    return out;
  }
}

function addMusic(out, dst, m, src, cnt, gain) {
  const { L, R } = out;
  const mL = m.L, mR = m.R;
  if (gain) {
    for (let i = 0; i < cnt; i++) {
      L[dst + i] = L[dst + i] + fround(mL[src + i] * gain[i]);
      R[dst + i] = R[dst + i] + fround(mR[src + i] * gain[i]);
    }
  } else {
    for (let i = 0; i < cnt; i++) { L[dst + i] += mL[src + i]; R[dst + i] += mR[src + i]; }
  }
}

// buf * vol を out の start から足す(limit より後ろは足さない)
function addPiece(out, start, buf, vol, limit) {
  const n = Math.min(out.length, limit);
  let i0 = 0;
  if (start < 0) i0 = -start;
  const i1 = Math.min(buf.length, n - start);
  if (i1 <= i0) return;
  const { L, R } = out;
  const bL = buf.L, bR = buf.R;
  const v = fround(vol);   // numpy と同じく、音量を float32 にしてから掛ける
  for (let i = i0; i < i1; i++) {
    L[start + i] = L[start + i] + fround(bL[i] * v);
    R[start + i] = R[start + i] + fround(bR[i] * v);
  }
}

// ---------------------------------------------------------------- 音楽の分析
function detectLeadingSilence(buf, thresholdRatio) {
  thresholdRatio = thresholdRatio || 0.02;
  if (!buf || buf.length === 0) return 0.0;
  const len = buf.length;
  let peak = 0;
  const mono = new Float32Array(len);
  for (let i = 0; i < len; i++) { const v = Math.max(Math.abs(buf.L[i]), Math.abs(buf.R[i])); mono[i] = v; if (v > peak) peak = v; }
  if (peak <= 0) return 0.0;
  const thresh = Math.max(peak * thresholdRatio, 1e-4);
  const win = int(SR * 0.01);
  const nf = Math.floor(len / win);
  for (let f = 0; f < nf; f++) {
    let m = 0;
    for (let i = f * win; i < (f + 1) * win; i++) if (mono[i] > m) m = mono[i];
    if (m > thresh) return (f * win) / SR;
  }
  return 0.0;
}

function detectBpm(buf, startSec, maxLenSec) {
  startSec = startSec || 0.0; maxLenSec = maxLenSec || 60.0;
  if (!buf || buf.length === 0) return [null, 0.0];
  const s = int(startSec * SR);
  const e = Math.min(buf.length, s + int(maxLenSec * SR));
  const segLen = Math.max(0, e - s);
  if (segLen < SR * 5) return [null, 0.0];
  const hop = 512;
  const nfr = Math.floor(segLen / hop);
  const energy = new Float64Array(nfr);
  for (let f = 0; f < nfr; f++) {
    let acc = 0;
    for (let i = 0; i < hop; i++) {
      const k = s + f * hop + i;
      const v = fround((buf.L[k] + buf.R[k]) / 2);
      acc += v * v;
    }
    energy[f] = Math.sqrt(acc / hop);
  }
  const flux = new Float64Array(Math.max(nfr - 1, 0));
  for (let i = 0; i < flux.length; i++) flux[i] = Math.max(energy[i + 1] - energy[i], 0.0);
  let mean = 0; for (const v of flux) mean += v; mean /= flux.length || 1;
  let sd = 0; for (const v of flux) sd += (v - mean) * (v - mean); sd = Math.sqrt(sd / (flux.length || 1));
  if (sd < 1e-9) return [null, 0.0];
  for (let i = 0; i < flux.length; i++) flux[i] = (flux[i] - mean) / sd;
  const envRate = SR / hop;
  // 自己相関(必要な遅れだけ計算する)
  const acCache = new Map();
  const ac = j => {
    if (acCache.has(j)) return acCache.get(j);
    let sum = 0;
    for (let i = 0; i + j < flux.length; i++) sum += flux[i] * flux[i + j];
    acCache.set(j, sum);
    return sum;
  };
  const ac0 = ac(0) + 1e-9;
  const acLen = flux.length;
  let bestBpm = null, bestScore = 0.0;
  for (let bpm10 = 600; bpm10 <= 2000; bpm10++) {
    const bpm = bpm10 / 10.0;
    const lag = envRate * 60.0 / bpm;
    const i = Math.round(lag);
    if (i < 2 || i >= acLen - 1) continue;
    let score = ac(i) / ac0;
    for (const mult of [2, 4]) {
      const j = Math.round(lag * mult);
      if (j < acLen) score += (ac(j) / ac0) * 0.5;
    }
    const pref = Math.exp(-0.5 * Math.pow(Math.log2(bpm / 125.0) / 0.6, 2));
    score *= 0.7 + 0.3 * pref;
    if (score > bestScore) { bestScore = score; bestBpm = bpm; }
  }
  if (bestBpm === null) return [null, 0.0];
  if (Math.abs(bestBpm - Math.round(bestBpm)) < 0.15) bestBpm = Math.round(bestBpm);
  return [bestBpm, Math.min(Math.max(bestScore / 2.0, 0.0), 1.0)];
}

// 16bit のWAV(左右)にする。chunks は [{L, R, length}]
function wavHeader(nSamples) {
  const data = nSamples * 4;
  const b = new ArrayBuffer(44);
  const v = new DataView(b);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, 'RIFF'); v.setUint32(4, 36 + data, true); w(8, 'WAVE'); w(12, 'fmt ');
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 2, true);
  v.setUint32(24, SR, true); v.setUint32(28, SR * 4, true); v.setUint16(32, 4, true); v.setUint16(34, 16, true);
  w(36, 'data'); v.setUint32(40, data, true);
  return new Uint8Array(b);
}
function toPcm16(buf) {
  const n = buf.length;
  const out = new Int16Array(n * 2);
  const L = buf.L, R = buf.R;
  for (let i = 0; i < n; i++) {
    let l = L[i], r = R[i];
    l = l > 1 ? 1 : (l < -1 ? -1 : l);
    r = r > 1 ? 1 : (r < -1 ? -1 : r);
    out[2 * i] = Math.trunc(fround(l * 32767));
    out[2 * i + 1] = Math.trunc(fround(r * 32767));
  }
  return out;
}

RV.engine = {
  SAMPLE_RATE, SERIES_JA, SfxDatabase, TempoMap, TempoChange, Remix, RemixEntity, AudioEngine, Mixer,
  defaultDuration, normalize, detectLeadingSilence, detectBpm, PyRandom, crc32, fmtG, pyRound, pyFixed,
  wavHeader, toPcm16, RHRE_MUSIC_EXTS, splitExt, KNOWN_ENTITY_KEYS, timeStretch, resample, sliceBuf, interpLinspace,
  CLICK_NORMAL, CLICK_ACCENT, g,
  setDurationDb(db) { durationDb = db; },
  get uidCounter() { return uidCounter; },
  _setUidCounter(n) { uidCounter = n; },     // 確かめ用(Python版と同じ番号から振る)
};
})();
