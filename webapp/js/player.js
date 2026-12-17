// <rv-player>: <audio> の代わりに Web Audio で鳴らすプレイヤー。
// index.html と visual.js が <audio> に使っていた src・play()・pause()・paused・currentTime・
// playbackRate・duration と、play / pause / ended のイベントをそのまま使える。
// 音は server.js の openSource から少しずつ(最初は0.25秒、あとは0.5秒ずつ)作って、先へ先へと並べて鳴らす。
// controls 属性があるときは、VoiceOverで操作できる「再生」ボタンと「再生位置」のスライダーを出す。
(function () {
'use strict';
const RV = window.RV = window.RV || {};
const SR = 44100;
const LOOKAHEAD = 1.5;     // これだけ先まで音を並べておく(秒)
const T = (s, ...a) => (RV.T ? RV.T(s, ...a) : s);
const mmss = sec => {
  sec = Math.max(0, Math.floor(sec || 0));
  return Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0');
};

class RvPlayer extends HTMLElement {
  constructor() {
    super();
    this._src = '';
    this._paused = true;
    this._pos = 0;            // 止まっているときの位置(秒)
    this._rate = 1;
    this._source = null;      // {n, read}
    this._sourceUrl = '';
    this._token = 0;
    this._nodes = [];
    this._timer = null;
    this._ui = null;
    this.preservesPitch = false;
  }

  connectedCallback() {
    if (this._ui || !this.hasAttribute('controls')) return;
    if (!this.hasAttribute('role')) this.setAttribute('role', 'group');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'rvp-play';
    btn.textContent = '再生';
    btn.onclick = () => { if (this.paused) this.play().catch(() => {}); else this.pause(); };
    const range = document.createElement('input');
    range.type = 'range';
    range.className = 'rvp-pos';
    range.min = '0'; range.max = '0'; range.step = '1'; range.value = '0';
    range.setAttribute('aria-label', '再生位置');
    range.addEventListener('input', () => { this.currentTime = parseFloat(range.value) || 0; });
    const time = document.createElement('span');
    time.className = 'rvp-time';
    time.setAttribute('aria-hidden', 'true');
    const st = document.createElement('span');
    st.className = 'rvp-status';
    st.setAttribute('role', 'status');
    st.setAttribute('aria-live', 'polite');
    this.append(btn, ' ', range, ' ', time, ' ', st);
    this._ui = { btn, range, time, st };
    this._updateUi(true);
  }

  // ------------------------------------------------ <audio> と同じ顔
  get src() { return this._src; }
  set src(v) {
    this._stopNodes();
    this._token++;
    this._src = String(v || '');
    this._source = null; this._sourceUrl = '';
    this._paused = true;
    this._pos = 0;
    this._updateUi(true);
  }
  get paused() { return this._paused; }
  get ended() { return !!this._source && this._pos >= this.duration && this._paused; }
  get duration() { return this._source ? this._source.n / SR : NaN; }
  get playbackRate() { return this._rate; }
  set playbackRate(v) {
    v = Number(v) || 1;
    if (v === this._rate) return;
    const playing = this._started();
    const at = this.currentTime;
    this._rate = v;
    if (playing) { this._stopNodes(); this._startAt(at); }
  }
  get currentTime() {
    if (this._started()) {
      const c = RV.audioCtx();
      const t = this._pos0 + Math.max(0, c.currentTime - this._ctxT0) * this._rate;
      return Math.min(t, this.duration || t);
    }
    return this._pos;
  }
  set currentTime(v) {
    v = Math.max(0, Number(v) || 0);
    if (this._started()) { this._stopNodes(); this._startAt(v); }
    else this._pos = v;
    this._updateUi(true);
  }

  async play() {
    if (!this._src) throw new Error('no source');
    if (!this._paused) return;
    this._paused = false;
    this.dispatchEvent(new Event('play'));
    this._updateUi(true);
    const token = ++this._token;
    const c = RV.audioCtx();
    if (c.state !== 'running') { try { await c.resume(); } catch (e) {} }
    try {
      if (!this._source || this._sourceUrl !== this._src) {
        const url = this._src;
        const src = await RV.server.openSource(url, (done, total) => this._progress(done, total, token));
        if (token !== this._token) return;
        this._source = src; this._sourceUrl = url;
        this._say('');
      }
    } catch (e) {
      if (token === this._token) { this._paused = true; this._updateUi(true); this.dispatchEvent(new Event('pause')); }
      throw e;
    }
    if (token !== this._token) return;
    if (this._pos >= this.duration) this._pos = 0;
    this._startAt(this._pos);
  }

  pause() {
    if (this._paused) { this._token++; return; }
    this._pos = this.currentTime;
    this._stopNodes();
    this._token++;
    this._paused = true;
    this._updateUi(true);
    this.dispatchEvent(new Event('pause'));
  }

  // ------------------------------------------------ 中身
  _started() { return !this._paused && this._timer !== null; }

  _progress(done, total, token) {
    if (token !== this._token || !this._ui || total < 4) return;
    const now = performance.now();
    if (done < total && this._lastSaid && now - this._lastSaid < 2000) return;
    this._lastSaid = now;
    this._say(done < total ? T('効果音を読み込んでいます。{0}個中{1}個', total, done) : '');
  }
  _say(text) { if (this._ui && this._ui.st.textContent !== text) this._ui.st.textContent = text; }

  _startAt(pos) {
    const c = RV.audioCtx();
    this._pos0 = pos;
    this._ctxT0 = c.currentTime + 0.06;
    this._next = Math.round(pos * SR);
    this._when = this._ctxT0;
    this._first = true;
    if (!this._gain) { this._gain = c.createGain(); this._gain.connect(c.destination); }
    this._timer = setInterval(() => this._pump(), 100);
    this._pump();
  }

  _pump() {
    const c = RV.audioCtx();
    const src = this._source;
    if (!src) return;
    while (this._next < src.n && this._when < c.currentTime + LOOKAHEAD) {
      const len = Math.min(this._first ? SR / 4 : SR / 2, src.n - this._next);
      this._first = false;
      let buf;
      try { buf = src.read(this._next, this._next + len); } catch (e) { console.error(e); this.pause(); return; }
      const ab = c.createBuffer(2, len, SR);
      ab.copyToChannel(buf.L instanceof Float32Array ? buf.L : Float32Array.from(buf.L), 0);
      ab.copyToChannel(buf.R instanceof Float32Array ? buf.R : Float32Array.from(buf.R), 1);
      const node = c.createBufferSource();
      node.buffer = ab;
      node.playbackRate.value = this._rate;
      node.connect(this._gain);
      const when = Math.max(this._when, c.currentTime);
      node.start(when);
      this._nodes.push(node);
      node.onended = () => { const i = this._nodes.indexOf(node); if (i >= 0) this._nodes.splice(i, 1); };
      this._when = when + len / SR / this._rate;
      this._next += len;
    }
    if (this._next >= src.n && c.currentTime >= this._when) { this._finish(); return; }
    this._updateUi(false);
  }

  _finish() {
    this._stopNodes();
    this._pos = this.duration;
    this._paused = true;
    this._updateUi(true);
    this.dispatchEvent(new Event('pause'));
    this.dispatchEvent(new Event('ended'));
  }

  _stopNodes() {
    if (this._timer !== null) { clearInterval(this._timer); this._timer = null; }
    for (const n of this._nodes) { try { n.onended = null; n.stop(); n.disconnect(); } catch (e) {} }
    this._nodes = [];
  }

  _updateUi(force) {
    const ui = this._ui;
    if (!ui) return;
    const now = performance.now();
    if (!force && this._uiAt && now - this._uiAt < 500) return;
    this._uiAt = now;
    const label = this._paused ? T('再生') : T('一時停止');
    if (ui.btn.textContent !== label) ui.btn.textContent = label;
    const dur = this.duration;
    const cur = this.currentTime;
    ui.range.max = String(isFinite(dur) ? Math.ceil(dur) : 0);
    // 読み上げがうるさくならないよう、スライダーを操作しているあいだは動かさない
    if (document.activeElement !== ui.range || this._paused) ui.range.value = String(Math.floor(cur));
    const text = mmss(cur) + ' / ' + (isFinite(dur) ? mmss(dur) : '0:00');
    ui.range.setAttribute('aria-valuetext', text);
    if (ui.time.textContent !== text) ui.time.textContent = text;
  }
}

customElements.define('rv-player', RvPlayer);
})();
