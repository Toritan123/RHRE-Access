# 同梱しているもの

- `ogg-vorbis-decoder.min.js`: [@wasm-audio-decoders/ogg-vorbis](https://github.com/eshaz/wasm-audio-decoders) 0.1.20 の
  `dist/ogg-vorbis-decoder.min.js`(npm から取ったまま。書き換えていません)。
  - wasm-audio-decoders: MIT License, Copyright 2021-2025 Ethan Halsall
  - 中に含まれるもの:
    - libvorbis / libogg: BSD 3-Clause License, Copyright Xiph.Org Foundation
    - codec-parser 2.5.0: LGPL-3.0-or-later(全文は `LICENSE-codec-parser.txt`)。
      ソースは https://github.com/eshaz/codec-parser 。このファイルを差し替えれば別の版を使えます。

ブラウザによって Ogg Vorbis の読み込み結果が違う(Safari は音の頭を削る)ので、
Python 版(soundfile = libsndfile + libvorbis)と同じ libvorbis でデコードするために使っています。
