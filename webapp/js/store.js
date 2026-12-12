// ブラウザの中にしまう場所。
// - IndexedDB(rhre-access): 設定以外の控え(自動保存、保存したパターン、読み込んだカスタム効果音、データベースの目録)
// - Cache Storage(rhre-access-sfx): ダウンロードした効果音(消えても取り直せる)
(function () {
'use strict';
const RV = window.RV = window.RV || {};

const DB_NAME = 'rhre-access';
let dbp = null;
function open() {
  if (dbp) return dbp;
  dbp = new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      const d = req.result;
      if (!d.objectStoreNames.contains('kv')) d.createObjectStore('kv');
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  return dbp;
}
async function tx(mode, fn) {
  const d = await open();
  return new Promise((resolve, reject) => {
    const t = d.transaction('kv', mode);
    const s = t.objectStore('kv');
    let result;
    Promise.resolve(fn(s)).then(r => { result = r; });
    t.oncomplete = () => resolve(result);
    t.onerror = () => reject(t.error);
    t.onabort = () => reject(t.error);
  });
}
function req2p(r) { return new Promise((res, rej) => { r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); }); }

const kv = {
  async get(key) { const d = await open(); return req2p(d.transaction('kv').objectStore('kv').get(key)); },
  set(key, value) { return tx('readwrite', s => { s.put(value, key); }); },
  del(key) { return tx('readwrite', s => { s.delete(key); }); },
  async keys(prefix) {
    const d = await open();
    const range = prefix ? IDBKeyRange.bound(prefix, prefix + '￿') : undefined;
    return req2p(d.transaction('kv').objectStore('kv').getAllKeys(range));
  },
  async delPrefix(prefix) {
    const d = await open();
    return new Promise((resolve, reject) => {
      const t = d.transaction('kv', 'readwrite');
      t.objectStore('kv').delete(IDBKeyRange.bound(prefix, prefix + '￿'));
      t.oncomplete = () => resolve();
      t.onerror = () => reject(t.error);
    });
  },
};

// 効果音の置き場所(Cache Storage)。キーは中身が変わらないURL(コミットのハッシュ入り)
const SFX_CACHE = 'rhre-access-sfx-v1';
const files = {
  async get(url) {
    try {
      const c = await caches.open(SFX_CACHE);
      const r = await c.match(url);
      return r ? r.arrayBuffer() : null;
    } catch (e) { return null; }
  },
  async put(url, buffer, type) {
    try {
      const c = await caches.open(SFX_CACHE);
      await c.put(url, new Response(buffer, { headers: { 'Content-Type': type || 'application/octet-stream',
                                                         'Content-Length': String(buffer.byteLength) } }));
    } catch (e) { /* 容量不足など。次はまたダウンロードする */ }
  },
  async info() {
    try {
      const c = await caches.open(SFX_CACHE);
      const ks = await c.keys();
      let bytes = 0;
      for (const k of ks) {
        const r = await c.match(k);
        bytes += parseInt(r.headers.get('Content-Length') || '0', 10) || 0;
      }
      return { files: ks.length, bytes: bytes };
    } catch (e) { return { files: 0, bytes: 0 }; }
  },
  async count() {
    try { return (await (await caches.open(SFX_CACHE)).keys()).length; } catch (e) { return 0; }
  },
  async clear() {
    const info = await files.info();
    try { await caches.delete(SFX_CACHE); } catch (e) {}
    return info;
  },
};

RV.store = { kv, files };
})();
