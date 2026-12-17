# RHRE Access ブラウザ版(webapp/)

Python のサーバーを使わずに、ブラウザだけで動く RHRE Access です。
静的なファイルだけなので、GitHub Pages などにそのまま置けます。
使う人は URL を開くだけです。

## 仕組み

- `js/server.js` は `src/server.py` を JavaScript に移したものです。
  `js/boot.js` が `window.fetch` を横取りし、`/api/...` をページの中で処理します。
  そのため `index.html` と `web/visual.js` は Mac 版とほぼ同じです。
  読み上げる文と設定の名前は Python 版と同じです。
- `js/engine.js` は `src/engine.py` の移植です(配置、テンポ、ミックス、WSOLA の伸縮)。
  `js/editing.js` は `src/editing.py` の移植です。
- 音は Web Audio で鳴らします。`<rv-player>`(`js/player.js`)が `<audio>` の代わりです。
- 効果音データベースはこのサイトには置きません。
  RHREfresh/RHRE-database から、要る音を1つずつ取ってきます
  (GitHub の raw か jsDelivr。どちらも CORS で取れます)。
  取った音はブラウザの Cache Storage に残ります。
  設定の「すべての効果音をダウンロードする」で全部を先に取っておけます。
- 設定は localStorage、自動保存と保存パターンとカスタム効果音は IndexedDB に入れます。
- カスタム効果音と保存パターンは、ユーザーが選んだフォルダから読み込みます
  (`.rhre3` か `.rhrefresh` のフォルダ。中の `customSounds`、`storedPatterns`、RemixVoice の `compat_sounds` を使います)。
  `sfx` フォルダ(データベース)と隠しファイルは読み込みません。

## 手元で動かす

```bash
python3 webapp/tools/devserver.py 8790
```

ブラウザで http://localhost:8790/ を開きます。ポート 8765 は Mac 版が使うので、開発サーバーでは使えません。

- `http://localhost:8790/?db=local` にすると、効果音を GitHub からではなく
  `~/.rhre3/sfx/<ブランチ>` から読みます(読むだけ。書き換えません)。オフラインで試すときと、Python 版と比べるときに使います。
- `--scratch フォルダ` を付けると、`/__scratch/<名前>` で比較用のファイルを読み書きできます。

## 公開するとき

`webapp/` の中身をそのまま置けば動きます(ビルドは要りません)。`tools/` は置かなくてかまいません。

## Python 版との違い(確かめたこと)

同じ `.rhre3` を Python 版(`/api/export` と同じ手順)とブラウザ版で WAV に書き出し、波形を数値で比べました。
効果音データベースは master 第147版、伸縮は「速さを変える」方式です。

| リミックス | 長さ | 一致したサンプル | 最大の差 |
|---|---|---|---|
| リミックス9(効果音のみ、約94秒) | 一致 | 100% | 0(完全に同じ) |
| 夢と希望(効果音のみ、約181秒) | 一致 | 100% | 0 |
| remix-13(効果音のみ、約19分、1318個) | 一致 | 100% | 0 |
| リミックス9(MP3 の音楽あり) | 一致 | 99.77% | 下を参照 |

差が出るところと理由:

- **MP3 の音楽**: Chrome の `decodeAudioData` は MP3 を ±1.0 で切ります。Python(libsndfile)は 1.0 を超える山も残します。
  そのため、大きい音楽と効果音が重なる所だけ少し違います(全体で −56 dB)。
  直すなら WebCodecs の `AudioDecoder` で f32 のままデコードします。
- **音程を保った伸縮**: ブラウザ版は engine の WSOLA を使います。Python 版は ffmpeg の `atempo` です。
  方式が違うので、テンポが違う音(全体の約1%)の波形は一致しません(長さと位置は一致します)。
  `atempo` に寄せるなら ffmpeg.wasm(約 30 MB)が要るので、いまは WSOLA のままにしています。
- **Ogg Vorbis の読み込み**: ブラウザの読み込みはブラウザごとに結果が違います。
  Safari は音の頭を 128 サンプル以上削り、Chrome は短い音の最後を削ります。
  そこで効果音(Ogg Vorbis)は、Python 版と同じ libvorbis を WASM にしたもの(`js/vendor/`)で読んでいます。
  使えないときだけブラウザの読み込みに戻ります。確認用のページは `tools/check.html` です
  (`--scratch` 付きの devserver で開くと、結果を `safari_result.json` として受け取れます)。

## まだのもの・提案

- **MP3 / OGG で書き出す**: いまは WAV で書き出して、そのことを読み上げます。
  - MP3: lamejs(JavaScript、約 150 KB、LGPL)で足りる。3分の曲で数秒。
  - OGG: WebCodecs の `AudioEncoder`(Opus)と自前の Ogg 包み。Chrome と Edge だけ。Safari は未対応。
- **動画**: いまは「Mac・Windows・Linux 版で書き出してください」と読み上げます。
  WebCodecs の `VideoEncoder`(H.264)、`AudioEncoder`(AAC)、mp4-muxer の組み合わせで作れます。
  OffscreenCanvas に `web/visual.js` の画面を描くことになります。Chrome と Edge では動きます。Safari は AAC の書き出しが未対応の版があります。
- **Safari**: 効果音は自前のデコーダーで読むので、Safari でも Python 版と同じ音になります(Safari 27.0.1 で効果音30個が完全に一致。Safari 自身の読み込みでは頭が 117〜1082 サンプル欠けていた)。
  MP3 などの音楽ファイルは、まだブラウザの読み込みを使います。
