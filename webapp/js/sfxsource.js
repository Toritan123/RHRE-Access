// 効果音データベースをどこから取るか。
// ふだんは GitHub の RHRE-database(有志が更新している版)から、要るファイルだけを1つずつ取り、
// ブラウザの中(Cache Storage と IndexedDB)に残して次からはそれを使う。任天堂の音はこのサイトには置かない。
// 開発中の確かめ用に、?db=local で手元の静的サーバー(tools/devserver.py)から取ることもできる。
(function () {
'use strict';
const RV = window.RV = window.RV || {};
const kv = () => RV.store.kv;

const REPO = 'RHREfresh/RHRE-database';   // 旧 TheAlternateDoctor/RHRE-database(GitHubが転送する)
const BRANCHES = ['master', 'dev'];
const DAY = 24 * 3600 * 1000;

const params = new URLSearchParams(location.search);
const LOCAL = params.get('db') === 'local';

async function getJson(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(url.replace(/\?.*$/, '') + ' ' + r.status);
  return r.json();
}

// ---------------------------------------------------------------- 目録(どのファイルがあるか)
// {branch, version, commit, paths: {パス: 大きさ}, fetchedAt, source}
async function loadIndex(branch, status) {
  branch = BRANCHES.includes(branch) ? branch : 'master';
  if (LOCAL) {
    const d = await getJson('/__localdb/' + branch + '/index.json', { cache: 'no-store' });
    return { branch, version: d.version, commit: d.commit, paths: d.paths, fetchedAt: Date.now(), source: 'local' };
  }
  const key = 'dbindex:' + branch;
  const cached = await kv().get(key);
  let version = null;
  try {
    const cur = await getJson(`https://raw.githubusercontent.com/${REPO}/${branch}/current.json?t=${Date.now()}`, { cache: 'no-store' });
    version = cur.v;
  } catch (e) {
    if (cached) return cached;      // つながらないときは、前に取った目録で動く
    throw e;
  }
  if (cached && cached.version === version && Date.now() - cached.fetchedAt < DAY) return cached;
  try {
    status && status(RV.T('効果音データベースの目録を取得しています'));
    const br = await getJson(`https://api.github.com/repos/${REPO}/branches/${branch}`);
    const commit = br.commit.sha;
    if (cached && cached.commit === commit) {
      cached.fetchedAt = Date.now(); cached.version = version;
      await kv().set(key, cached);
      return cached;
    }
    const treeSha = br.commit.commit.tree.sha;
    const tree = await getJson(`https://api.github.com/repos/${REPO}/git/trees/${treeSha}?recursive=1`);
    const paths = {};
    for (const t of tree.tree) if (t.type === 'blob') paths[t.path] = t.size || 0;
    const idx = { branch, version, commit, paths, fetchedAt: Date.now(), source: 'github' };
    await kv().set(key, idx);
    return idx;
  } catch (e) {
    // GitHub の回数制限(1時間に60回)などで目録が取れないときは、前のものを使う
    if (cached) return cached;
    // それも無ければ jsDelivr の一覧を使う
    const d = await getJson(`https://data.jsdelivr.com/v1/packages/gh/${REPO}@${branch}?structure=flat`);
    const paths = {};
    for (const f of d.files) paths[f.name.replace(/^\//, '')] = f.size || 0;
    const idx = { branch, version, commit: branch, paths, fetchedAt: Date.now(), source: 'jsdelivr' };
    return idx;
  }
}

function fileUrls(idx, path) {
  if (idx.source === 'local') return ['/__localdb/' + idx.branch + '/' + path.split('/').map(encodeURIComponent).join('/')];
  const p = path.split('/').map(encodeURIComponent).join('/');
  return [`https://raw.githubusercontent.com/${REPO}/${idx.commit}/${p}`,
          `https://cdn.jsdelivr.net/gh/${REPO}@${idx.commit}/${p}`];
}

// ---------------------------------------------------------------- ファイルを取る(取ったものは残す)
const stats = {
  load() { try { return JSON.parse(localStorage.getItem('rhreaccess.sfxstats') || '{"files":0,"bytes":0}'); } catch (e) { return { files: 0, bytes: 0 }; } },
  add(bytes) { const s = stats.load(); s.files += 1; s.bytes += bytes; try { localStorage.setItem('rhreaccess.sfxstats', JSON.stringify(s)); } catch (e) {} },
  clear() { try { localStorage.removeItem('rhreaccess.sfxstats'); } catch (e) {} },
};

async function fetchDbFile(idx, path) {
  const urls = fileUrls(idx, path);
  const cacheKey = urls[0];
  if (idx.source !== 'local') {
    const hit = await RV.store.files.get(cacheKey);
    if (hit) return hit;
  }
  let lastErr = null;
  for (const u of urls) {
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const r = await fetch(u);
        if (!r.ok) throw new Error(path + ' ' + r.status);
        const buf = await r.arrayBuffer();
        if (idx.source !== 'local') {
          await RV.store.files.put(cacheKey, buf);
          stats.add(buf.byteLength);
        }
        return buf;
      } catch (e) { lastErr = e; }
    }
  }
  throw lastErr || new Error(path);
}

async function hasCached(idx, path) {
  try { return !!(await (await caches.open('rhre-access-sfx-v1')).match(fileUrls(idx, path)[0])); } catch (e) { return false; }
}

// 全ゲームの data.json(ゲーム一覧に要る)。まとめて IndexedDB に残す
async function loadGameData(idx, status) {
  const folders = [];
  for (const p of Object.keys(idx.paths)) {
    const m = p.match(/^games\/([^/]+)\/data\.json$/);
    if (m) folders.push(m[1]);
  }
  const bkey = 'dbbundle:' + idx.branch;
  const cached = idx.source === 'local' ? null : await kv().get(bkey);
  if (cached && cached.commit === idx.commit) return cached.games;
  const games = [];
  let done = 0, i = 0, lastSaid = -1;
  const total = folders.length;
  const worker = async () => {
    while (i < folders.length) {
      const f = folders[i++];
      try {
        const buf = await fetchDbFile(idx, 'games/' + f + '/data.json');
        games.push([f, new TextDecoder('utf-8').decode(buf)]);
      } catch (e) { /* 読めないゲームは飛ばす(Python版と同じ) */ }
      done++;
      const pct = Math.floor(done * 100 / total);
      if (status && Math.floor(pct / 10) > lastSaid) {
        lastSaid = Math.floor(pct / 10);
        status(RV.T('効果音データベースを読み込んでいます {0}パーセント', pct));
      }
    }
  };
  await Promise.all(Array.from({ length: 12 }, worker));
  if (idx.source !== 'local') await kv().set(bkey, { commit: idx.commit, games: games });
  return games;
}

// ---------------------------------------------------------------- 利用者が読み込んだフォルダ(カスタム効果音・保存パターン)
// customroots: [{id, kind:'custom'|'compat', label, files:[相対パス]}]
async function customRoots() { return (await kv().get('customroots')) || []; }
async function customGameData(root) {
  const games = [];
  for (const rel of root.files) {
    const m = rel.match(/^([^/]+)\/data\.json$/);
    if (!m) continue;
    const blob = await kv().get('customfile:' + root.id + '/' + rel);
    if (blob) games.push([m[1], await blob.text()]);
  }
  return games;
}
async function readCustomFile(rootId, rel) {
  const blob = await kv().get('customfile:' + rootId + '/' + rel);
  if (!blob) throw new Error(rel);
  return blob.arrayBuffer();
}

RV.sfxsource = { REPO, BRANCHES, LOCAL, loadIndex, fileUrls, fetchDbFile, hasCached, loadGameData,
                 customRoots, customGameData, readCustomFile, stats };
})();
