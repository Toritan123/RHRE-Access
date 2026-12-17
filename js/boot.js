// ブラウザ版の起動。
// - index.html の fetch('/api/...') を、ページの中の server.js に回す(画面の側はPython版のまま使える)
// - 音のデコード(Python版と同じく、元のサンプリング周波数で読んでから直線補間で44100Hzにする)
// - ファイルのダウンロード、ゲームのアイコン、音を鳴らす準備(AudioContext)
(function () {
'use strict';
const RV = window.RV = window.RV || {};
const SR = 44100;

// ---------------------------------------------------------------- /api/... をページの中で受ける
RV.realFetch = window.fetch.bind(window);
window.fetch = function (input, init) {
  const url = typeof input === 'string' ? input : (input instanceof URL ? input.href : (input && input.url) || '');
  if (/^\/api\//.test(url)) return RV.server.handle(url, init);
  return RV.realFetch(input, init);
};

// ---------------------------------------------------------------- 音のデコード
// ファイルの見出しから元のサンプリング周波数を読む(わからなければ 0)
function sniffRate(u8) {
  const n = u8.length;
  const str = (o, s) => { for (let i = 0; i < s.length; i++) if (u8[o + i] !== s.charCodeAt(i)) return false; return true; };
  const le32 = o => (u8[o] | (u8[o + 1] << 8) | (u8[o + 2] << 16) | (u8[o + 3] << 24)) >>> 0;
  if (str(0, 'OggS')) {
    for (let i = 0; i < Math.min(n - 16, 512); i++) {
      if (u8[i] === 1 && str(i + 1, 'vorbis')) return le32(i + 12);
      if (str(i, 'OpusHead')) return 48000;
    }
    return 0;
  }
  if (str(0, 'RIFF') && str(8, 'WAVE')) {
    let o = 12;
    while (o + 8 <= n) {
      const size = le32(o + 4);
      if (str(o, 'fmt ')) return le32(o + 12);
      o += 8 + size + (size & 1);
    }
    return 0;
  }
  if (str(0, 'fLaC')) return (u8[18] << 12) | (u8[19] << 4) | (u8[20] >> 4);
  // MP3: ID3 を飛ばしてフレームの見出しを探す
  let o = 0;
  if (str(0, 'ID3') && n > 10) {
    o = 10 + ((u8[6] & 0x7f) << 21 | (u8[7] & 0x7f) << 14 | (u8[8] & 0x7f) << 7 | (u8[9] & 0x7f));
    if (u8[5] & 0x10) o += 10;
  }
  const RATES = { 3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000] };
  for (let i = o; i < Math.min(n - 4, o + 65536); i++) {
    if (u8[i] !== 0xff || (u8[i + 1] & 0xe0) !== 0xe0) continue;
    const ver = (u8[i + 1] >> 3) & 3, layer = (u8[i + 1] >> 1) & 3;
    const br = u8[i + 2] >> 4, sri = (u8[i + 2] >> 2) & 3;
    if (ver === 1 || layer === 0 || br === 15 || br === 0 || sri === 3) continue;
    return RATES[ver][sri];
  }
  return 0;
}

// Ogg Vorbis の最後のページ: {at, len, granule}。Vorbis でなければ null
function vorbisLastPage(u8) {
  const isPage = o => u8[o] === 0x4f && u8[o + 1] === 0x67 && u8[o + 2] === 0x67 && u8[o + 3] === 0x53;
  if (u8.length < 28 || !isPage(0)) return null;
  const p0 = 27 + u8[26];                                    // 最初のパケットの位置
  if (!(u8[p0] === 1 && u8[p0 + 1] === 0x76 && u8[p0 + 2] === 0x6f)) return null;    // "\x01vo"rbis
  let o = 0, last = null;
  while (o + 27 <= u8.length && isPage(o)) {
    const ns = u8[o + 26];
    let len = 27 + ns;
    for (let i = 0; i < ns; i++) len += u8[o + 27 + i];
    if (o + len > u8.length) break;
    last = { at: o, len: len };
    o += len;
  }
  if (!last) return null;
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  if (dv.getUint32(last.at + 10, true) !== 0) return null;
  last.granule = dv.getUint32(last.at + 6, true);
  return last;
}

// Ogg のページの検査値(CRC32、多項式 0x04c11db7)
const OGG_CRC = (() => {
  const t = new Uint32Array(256);
  for (let i = 0; i < 256; i++) { let r = i << 24; for (let k = 0; k < 8; k++) r = (r & 0x80000000) ? ((r << 1) ^ 0x04c11db7) : (r << 1); t[i] = r >>> 0; }
  return t;
})();
function oggCrc(u8, a, b) {
  let c = 0;
  for (let i = a; i < b; i++) c = ((c << 8) ^ OGG_CRC[((c >>> 24) ^ u8[i]) & 0xff]) >>> 0;
  return c >>> 0;
}
// 最後のページの granule を大きくした写し。ブラウザは granule で終わりを切るが、短い音では
// 本当の終わりより128サンプルほど多く切ってしまう。切らせずにデコードして、あとで自分で切る
function raiseGranule(u8, page, extra) {
  const out = u8.slice();
  const dv = new DataView(out.buffer);
  dv.setUint32(page.at + 6, page.granule + extra, true);
  dv.setUint32(page.at + 22, 0, true);
  dv.setUint32(page.at + 22, oggCrc(out, page.at, page.at + page.len), true);
  return out;
}

async function decodeAt(bytes, rate) {
  const Ctx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
  const ctx = new Ctx(1, 1, rate);
  const copy = bytes.slice().buffer;
  return await new Promise((resolve, reject) => {
    const p = ctx.decodeAudioData(copy, resolve, reject);
    if (p && p.then) p.then(resolve, reject);
  });
}

// ---------------------------------------------------------------- Ogg Vorbis は自前でデコードする
// ブラウザの Ogg Vorbis の読み込みは、ブラウザごとに結果が違う(Safari は音の頭を128サンプル以上削る)。
// Python版(soundfile = libsndfile + libvorbis)と同じ libvorbis を WASM にしたもの(js/vendor)で読む。
// 重いので Web Worker で、いくつか並べて読む。使えなければブラウザの読み込みに戻る
const vorbisPool = [];
let vorbisNext = 0;
function vorbisWorker() {
  const lib = window['ogg-vorbis-decoder'];
  if (!lib || !lib.OggVorbisDecoderWebWorker) return null;
  if (!vorbisPool.length) {
    const n = Math.max(1, Math.min(4, (navigator.hardwareConcurrency || 2) - 1));
    for (let i = 0; i < n; i++) {
      try {
        const dec = new lib.OggVorbisDecoderWebWorker();
        vorbisPool.push({ dec: dec, chain: dec.ready });
      } catch (e) { break; }
    }
    if (!vorbisPool.length) return null;
  }
  return vorbisPool[vorbisNext++ % vorbisPool.length];
}
function decodeVorbis(u8) {
  const w = vorbisWorker();
  if (!w) return Promise.reject(new Error('no vorbis decoder'));
  // 1つの Worker には1つずつ頼む(decodeFile の途中に次を入れない)
  const job = w.chain.then(() => w.dec.decodeFile(u8.slice()));
  w.chain = job.catch(() => {});
  return job.then(d => {
    if (!d || !d.samplesDecoded || !d.channelData || !d.channelData.length) throw new Error('vorbis: no samples');
    const L = d.channelData[0];
    const R = d.channelData.length > 1 ? d.channelData[1] : L;
    return { sampleRate: d.sampleRate, length: d.samplesDecoded, numberOfChannels: d.channelData.length,
             getChannelData: i => (i === 0 ? L : R) };
  });
}

// ArrayBuffer -> {L, R, length}(44100Hz)。デコードできなければ null
RV.decodeAudio = async function (ab, name) {
  const u8 = new Uint8Array(ab);
  const rate = sniffRate(u8);
  // Ogg Vorbis は Python版(libsndfile)と同じく、最後のページの granule の長さにそろえる
  const page = vorbisLastPage(u8);
  const want = page && page.granule > 0 && page.granule < 0x7fffffff ? page.granule : 0;
  let decoded = null;
  if (page) {
    try { decoded = await decodeVorbis(u8); } catch (e) { decoded = null; }
  }
  const tries = [];
  if (!decoded) {
    for (const r of (rate && rate !== SR) ? [rate, SR] : [SR]) {
      if (want) tries.push([raiseGranule(u8, page, 8192), r]);
      tries.push([u8, r]);
    }
  }
  for (const [bytes, r] of tries) {
    try { decoded = await decodeAt(bytes, r); break; } catch (e) { decoded = null; }
  }
  if (!decoded) {
    if (/\.ogg$/i.test(name || '') && !RV.decodeWarning) {
      RV.decodeWarning = RV.T('このブラウザはOgg形式の効果音を再生できないようです。ChromeかFirefox、Edgeで開いてください。');
    }
    return null;
  }
  let L = decoded.getChannelData(0);
  let R = decoded.numberOfChannels > 1 ? decoded.getChannelData(1) : L;
  let len = decoded.length;
  // 長さを granule にそろえる(長さが違うと、44100Hz に直すときの補間の位置もずれる)
  if (want && rate === decoded.sampleRate && want !== len && Math.abs(want - len) <= 16384) {
    const fit = x => { if (want < x.length) return x.subarray(0, want); const o = new Float32Array(want); o.set(x); return o; };
    const mono = L === R;
    L = fit(L); R = mono ? L : fit(R);
    len = want;
  }
  if (decoded.sampleRate !== SR && len > 1) {
    const n = Math.trunc(len * SR / decoded.sampleRate);
    const mono = L === R;
    L = RV.engine.interpLinspace(L, n);
    R = mono ? L : RV.engine.interpLinspace(R, n);
    len = n;
  }
  return { L: L, R: R, length: len };
};

// ---------------------------------------------------------------- 音を鳴らす準備
let ctx = null;
RV.audioCtx = function () {
  if (!ctx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    try { ctx = new Ctx({ sampleRate: SR, latencyHint: 'interactive' }); } catch (e) { ctx = new Ctx(); }
  }
  return ctx;
};
// ブラウザは、利用者が何か操作するまで音を出させない。最初のキー操作やクリックで鳴らせるようにする
const unlock = () => { const c = RV.audioCtx(); if (c.state !== 'running') c.resume().catch(() => {}); };
['keydown', 'pointerdown', 'touchend'].forEach(t => window.addEventListener(t, unlock, { capture: true }));

// ---------------------------------------------------------------- ダウンロード
// /api/save などの結果をファイルとして保存させる。{ok, name, message}
RV.download = async function (url) {
  const r = await fetch(url);
  if (!r.ok) {
    let msg = RV.T('エラーが発生しました');
    try { msg = (await r.json()).message || msg; } catch (e) {}
    return { ok: false, message: msg };
  }
  const blob = await r.blob();
  const cd = r.headers.get('Content-Disposition') || '';
  const m = cd.match(/filename\*=UTF-8''([^;]+)/);
  const name = m ? decodeURIComponent(m[1]) : 'download';
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.hidden = true;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 60000);
  const note = r.headers.get('X-RV-Message');
  return { ok: true, name: name, message: note ? decodeURIComponent(note) : '' };
};

RV.iconUrl = gameId => RV.server.iconUrl(gameId);

// ---------------------------------------------------------------- 起動
const status = msg => { const el = document.getElementById('startupNotice'); if (el) el.textContent = msg; };
RV.server.start(status).then(() => status(''), e => { console.error(e); status(String(e)); });
})();
