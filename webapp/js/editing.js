// キーボードと見える画面の両方で使う編集機能(src/editing.py を写したもの)。
// - 複数のエンティティのコピーと貼り付け(RHREと同じ形式なので、RHREfreshとの間でも貼り付けられる)
// - カスタムパターン(保存したパターン)。ブラウザ版では IndexedDB に置く。
//   RHREfresh・RHRE3 の保存パターンは、フォルダを読み込むと一緒に使える
// - 拍子(RHREと同じ数え方)とメトロノームの拍
(function () {
'use strict';
const RV = window.RV = window.RV || {};
const E = () => RV.engine;
const int = Math.trunc;

const KNOWN_ENTITY_KEYS = new Set(['type', 'beat', 'track', 'width', 'height', 'datamodel', 'semitone', 'volume', 'stopAtEnd']);
const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
const get = (o, k, d) => (o && has(o, k)) ? o[k] : d;
const isObj = x => x !== null && typeof x === 'object' && !Array.isArray(x);

// ---------------------------------------------------------------- エンティティ ⇔ RHREの形式
function entityToNode(e, beatBase, trackBase) {
  beatBase = beatBase || 0.0; trackBase = trackBase || 0;
  const node = Object.assign({}, e.extra || {});
  Object.assign(node, { type: 'model', beat: E().pyRound(e.beat - beatBase, 6), track: e.track - trackBase,
                        width: e.width, height: e.height, datamodel: e.datamodel });
  if (e.semitone) node.semitone = e.semitone;
  if (e.volume !== 100) node.volume = e.volume;
  if (e.stop_at_end) node.stopAtEnd = true;
  return node;
}

function nodeToEntity(db, node, beat, track) {
  const obj = db.resolve(get(node, 'datamodel', ''));
  const dm = obj ? obj._fullId : get(node, 'datamodel', '');
  let width = get(node, 'width', null);
  if (width === null || width === undefined) width = obj ? E().defaultDuration(obj) : 1.0;
  const extra = {};
  for (const k of Object.keys(node)) if (!KNOWN_ENTITY_KEYS.has(k)) extra[k] = node[k];
  return E().RemixEntity(dm, beat, track, Number(width), int(Number(get(node, 'height', 1) || 1)),
                         int(Number(get(node, 'semitone', 0) || 0)), int(Number(get(node, 'volume', 100) || 100)),
                         !!get(node, 'stopAtEnd', false), extra);
}

// RHREのコピーと同じ形: 先頭の拍と一番上のトラックを0にしたエンティティのJSON配列
function entitiesToClip(entities) {
  if (!entities.length) return '[]';
  const b0 = Math.min(...entities.map(e => e.beat));
  const t0 = Math.min(...entities.map(e => e.track));
  const sorted = entities.slice().sort((a, b) => (a.beat - b.beat) || (a.track - b.track));
  return JSON.stringify(sorted.map(e => entityToNode(e, b0, t0)));
}

// 貼り付けられた文字列をエンティティの一覧に。RHREのパターンでなければ null
function clipToNodes(text) {
  let data;
  try { data = JSON.parse(text); } catch (e) { return null; }
  if (!Array.isArray(data) || !data.length) return null;
  const nodes = data.filter(n => isObj(n) && n.datamodel && get(n, 'type', 'model') === 'model');
  return nodes.length ? nodes : null;
}

// パターン全体の長さ(拍)とトラック数
function nodesSpan(db, nodes) {
  let end = 0.0, tracks = 1;
  for (const n of nodes) {
    end = Math.max(end, Number(get(n, 'beat', 0)) + Number(get(n, 'width', 1) || 1));
    tracks = Math.max(tracks, int(Number(get(n, 'track', 0))) + 1);
  }
  return [end, tracks];
}

// カーソルの拍にパターンを置く。重ならない一番上のトラックを探す(無理なら一番上)。
// preferTrack があり、そこから置けるならそのトラックから置く
function placeNodes(remix, db, nodes, beat, preferTrack) {
  const tracks = nodesSpan(db, nodes)[1];
  const fits = t0 => {
    if (t0 + tracks > remix.track_count) return false;
    for (const n of nodes) {
      const nb = beat + Number(get(n, 'beat', 0));
      const nw = Number(get(n, 'width', 1) || 1);
      const nt = t0 + int(Number(get(n, 'track', 0)));
      for (const e of remix.entities) if (e.track === nt && e.beat < nb + nw && nb < e.beat + e.width) return false;
    }
    return true;
  };
  let base;
  if (preferTrack !== null && preferTrack !== undefined && preferTrack >= 0 && preferTrack < remix.track_count && fits(preferTrack)) {
    base = preferTrack;
  } else {
    base = 0;
    for (let t = 0; t < remix.track_count; t++) if (fits(t)) { base = t; break; }
  }
  const added = [];
  for (const n of nodes) {
    const t = Math.min(base + int(Number(get(n, 'track', 0))), remix.track_count - 1);
    const e = nodeToEntity(db, n, E().pyRound(beat + Number(get(n, 'beat', 0)), 6), t);
    remix.entities.push(e);
    added.push(e);
  }
  remix.sortEntities();
  remix.dirty = true;
  return added;
}

// ---------------------------------------------------------------- カスタムパターン
// IndexedDB の 'patterns:own' に RHRE Access で保存したもの、'patterns:imported' に読み込んだフォルダのもの
const STORED_GAME_ID = '__stored__';
const SOURCE_ORDER = ['own', 'rhrefresh', 'rhre3'];
const SOURCE_LABEL = { own: 'RHRE Access', rhrefresh: 'RHREfresh', rhre3: 'RHRE' };
const pstore = { own: [], imported: [] };    // own: [{file, uuid, name, data}]、imported: [{src, file, uuid, name, data}]

async function loadPatternStore() {
  pstore.own = (await RV.store.kv.get('patterns:own')) || [];
  pstore.imported = (await RV.store.kv.get('patterns:imported')) || [];
}
function saveOwn() { return RV.store.kv.set('patterns:own', pstore.own); }
function saveImported() { return RV.store.kv.set('patterns:imported', pstore.imported); }
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

// 保存したパターンの一覧。同じuuidはRHRE Access→RHREfresh→RHREの順に先のものを使う
function listPatterns(db) {
  const seen = new Set();
  const out = [];
  for (const src of SOURCE_ORDER) {
    const items = (src === 'own' ? pstore.own : pstore.imported.filter(p => p.src === src))
      .slice().sort((a, b) => cmp(a.file, b.file));
    for (const p of items) {
      const nodes = clipToNodes(p.data || '');
      if (!nodes || seen.has(p.uuid)) continue;
      seen.add(p.uuid);
      const [end, tracks] = nodesSpan(db, nodes);
      out.push({ id: `stored:${src}:${p.uuid}`, name: p.name || '名前なし', source: SOURCE_LABEL[src],
                 own: src === 'own', nodes: nodes, dur: E().pyRound(end, 3), count: nodes.length, tracks: tracks });
    }
  }
  out.sort((a, b) => (Number(!a.own) - Number(!b.own)) || cmp(a.name.toLowerCase(), b.name.toLowerCase()));
  return out;
}
function getPattern(db, pid) { return listPatterns(db).find(p => p.id === pid) || null; }
const cut40 = s => Array.from(s || '名前なし').slice(0, 40).join('');

async function savePattern(name, entities) {
  const uid = (crypto.randomUUID ? crypto.randomUUID()
    : 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => { const r = Math.random() * 16 | 0; return (c === 'x' ? r : (r & 3 | 8)).toString(16); }));
  pstore.own.push({ file: uid + '.json', uuid: uid, name: cut40(name), data: entitiesToClip(entities) });
  await saveOwn();
  return `stored:own:${uid}`;
}
async function deletePattern(db, pid) {
  const p = getPattern(db, pid);
  if (!p || !p.own) return false;
  const uuid = pid.split(':').slice(2).join(':');
  pstore.own = pstore.own.filter(x => x.uuid !== uuid);
  await saveOwn();
  return true;
}
async function renamePattern(db, pid, name) {
  const p = getPattern(db, pid);
  if (!p || !p.own) return false;
  const uuid = pid.split(':').slice(2).join(':');
  for (const x of pstore.own) if (x.uuid === uuid) x.name = cut40(name);
  await saveOwn();
  return true;
}
// フォルダから読み込んだ保存パターンを足す(同じ置き場所・同じuuidのものは置き換える)
async function importPatterns(list) {
  for (const p of list) {
    pstore.imported = pstore.imported.filter(x => !(x.src === p.src && x.uuid === p.uuid));
    pstore.imported.push(p);
  }
  await saveImported();
}
async function clearImportedPatterns() { pstore.imported = []; await saveImported(); }
function importedPatternCount() { return pstore.imported.length; }

// ---------------------------------------------------------------- 拍子
function sortedSignatures(sigs) {
  return (sigs || []).filter(isObj).slice().sort((a, b) => Number(get(a, 'beat', 0)) - Number(get(b, 'beat', 0)));
}
// RHREと同じ「何小節目から始まるか」を付け直す
function renumberSignatures(sigs) {
  const out = [];
  for (let s of sortedSignatures(sigs)) {
    s = Object.assign({}, s);
    s.divisions = Math.max(1, int(Number(get(s, 'divisions', 4))));
    s.beatUnit = int(Number(get(s, 'beatUnit', 4))) || 4;
    if (!out.length) s.measure = 1;
    else {
      const [measure, part] = measureAt(out, Number(s.beat));
      s.measure = measure + (part === 0 ? 0 : 1);
    }
    out.push(s);
  }
  return out;
}
// [小節番号, 小節の中の何拍目(0から)]。拍子が無いところは [-1, -1]
function measureAt(sigs, beat) {
  let cur = null;
  for (const s of sortedSignatures(sigs)) if (Number(get(s, 'beat', 0)) <= beat + 1e-9) cur = s;
  if (cur === null || beat < 0) return [-1, -1];
  const frac = 4.0 / (int(Number(get(cur, 'beatUnit', 4))) || 4);
  const per = Math.max(1, int(Number(get(cur, 'divisions', 4))));
  const diff = beat - Number(get(cur, 'beat', 0));
  const pymod = (a, b) => ((a % b) + b) % b;
  return [int(diff / (frac * per) + 1e-9) + int(Number(get(cur, 'measure', 1))), pymod(int(diff / frac + 1e-9), per)];
}

// [[拍, 小節の頭か]]。RHREと同じく、拍子があればその音符単位ごと、無ければ1拍ごと
function metronomeTicks(sigs, startBeat, endBeat) {
  const ticks = [];
  sigs = sortedSignatures(sigs);
  let b = Math.ceil(startBeat - 1e-9);
  if (sigs.length) {
    const bounds = sigs.map(s => Number(s.beat)).concat([endBeat]);
    if (startBeat < bounds[0]) {
      for (let x = Math.ceil(startBeat - 1e-9); x < Math.ceil(Math.min(bounds[0], endBeat) - 1e-9); x++) ticks.push([x, false]);
    }
    sigs.forEach((s, i) => {
      const frac = 4.0 / (int(Number(get(s, 'beatUnit', 4))) || 4);
      const segStart = bounds[i], segEnd = bounds[i + 1];
      let k = Math.max(0, Math.ceil((startBeat - segStart) / frac - 1e-9));
      while (segStart + k * frac < Math.min(segEnd, endBeat) - 1e-9) {
        const beat = segStart + k * frac;
        const part = measureAt(sigs, beat)[1];
        ticks.push([beat, part === 0]);
        k += 1;
      }
    });
  } else {
    while (b < endBeat) { ticks.push([b, false]); b += 1; }
  }
  return ticks;
}

RV.editing = {
  STORED_GAME_ID, entityToNode, nodeToEntity, entitiesToClip, clipToNodes, nodesSpan, placeNodes,
  loadPatternStore, listPatterns, getPattern, savePattern, deletePattern, renamePattern,
  importPatterns, clearImportedPatterns, importedPatternCount,
  sortedSignatures, renumberSignatures, measureAt, metronomeTicks,
};
})();
