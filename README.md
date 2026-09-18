# RemixVoice

**リズム天国のリミックスを、キーボードと読み上げだけで作るエディタ**
(A screen-reader-first remix editor for Rhythm Heaven, for blind and low-vision users — see English below)

RemixVoiceは、目の見えない人がひとりでリズム天国のカスタムリミックスを作れるように作られたmacOSアプリです。
編集画面はブラウザで開き、VoiceOverがそのまま読み上げます。操作はすべてキーボードで、マウスは使いません。

- **VoiceOverの声と速さで読み上げ**:画面はふつうのHTMLなので、普段お使いのVoiceOverの設定がそのまま使えます
- **RHREと互換**:RHRE(Rhythm Heaven Remix Editor)と同じ効果音データベースとファイル形式(`.rhre3`)。RHREfresh の `.rhref` も開けます
- **音の鳴り方をRHREに合わせて再現**:テンポ追従、ループ、スイング、ピッチベンダー、「終わりで止める」、ランダムキュー、RHREfreshの音程ランダム化など
- **パターン単位で選んで、選んだ瞬間に試聴**
- **7言語の効果音**(日本語・英語・ドイツ語・スペイン語・フランス語・イタリア語・韓国語)をゲームごとに切り替え
- **音楽ファイルの読み込み**、先頭の無音カット、テンポ検出
- **書き出し**:YouTube用の動画(MP4)も
- **自動保存**:20秒ごとに控えを取り、次の起動で「前回の続き」から戻せます
- **見える画面**:目の見える人向けに、RHREのようなタイムライン(アイコン付きのゲーム一覧、ドラッグでの配置・移動・長さ変更、範囲選択、右クリックメニュー、音楽の波形)。VoiceOverからは隠してあるので、読み上げの操作は変わりません
- **メトロノーム**、**拍子**、**タップでテンポを測る**、**再生速度**
- **複数選択・コピー・貼り付け**(RHRE/RHREfreshとの間でも)と**カスタムパターン**(RHREfreshの保存パターンもそのまま使えます)
- **字幕**などRHREの特殊エンティティ。RemixVoiceが鳴らさないもの(画像、プレイアロングなど)も、開いて保存すれば残ります
- **書き出し**:WAV・MP3・OGG

## 入手と入れかた

[Releases](../../releases) から `RemixVoice-<版>.zip` をダウンロードして展開し、`インストール.command` を開いてください。
くわしくは同梱の「はじめにお読みください.txt」をご覧ください。

- macOS 11以降
- Python 3(無ければ起動時に案内します)
- 効果音はアプリに含まれていません。初回起動時に、画面のボタンから有志のデータベースを取ってきます(約250MB)
- ffmpeg は任意(あると、テンポに合わせて伸縮する音の高さを保てます)

## 効果音について

RemixVoiceは任天堂の画像・音声を一切同梱していません。効果音は、有志が管理している
[TheAlternateDoctor/RHRE-database](https://github.com/TheAlternateDoctor/RHRE-database)
から、使う人が自分で取得します(RHREと同じ方式です)。

## ソースから動かす・組み立てる

```
src/server.py        画面(ローカルのWebサーバー)とキー操作
src/remixvoice.py    効果音データベースの読み込みと、音を鳴らすエンジン
src/build/           アプリの組み立て材料(bash src/build/build_app.sh で RemixVoice.app を作ります)
```

## 謝辞

- [RHRE](https://github.com/chrislo27/RhythmHeavenRemixEditor)(chrislo27氏)— ファイル形式と音の仕様の元
- [RHREfresh](https://github.com/TheAlternateDoctor/RhythmHeavenRemixEditorAdvance)・[RHRE-database](https://github.com/TheAlternateDoctor/RHRE-database)(TheAlternateDoctor氏ほか)— 更新が続く効果音データベース

リズム天国は任天堂の著作物です。RemixVoiceは任天堂とは関係のない、ファンによる非公式のツールです。

## ライセンス

GNU General Public License v3.0([LICENSE](LICENSE))

---

## English

RemixVoice is an unofficial, screen-reader-first editor for making Rhythm Heaven custom remixes,
built so that blind users can work entirely with the keyboard and VoiceOver on macOS.
It is compatible with RHRE's sound database and `.rhre3` files (and opens RHREfresh `.rhref` files),
and reproduces RHRE's playback rules (tempo-following cues, loops, swing, pitch benders, random cues, etc.).

It also has a visual timeline for sighted users (icons, drag and drop, box selection, waveform), so blind and sighted
people can work on the same remix. Metronome, time signatures, tap tempo, copy/paste (compatible with RHREfresh),
custom (stored) patterns, subtitles, and WAV/MP3/OGG export are supported.

**Note: the user interface is currently Japanese only.**

No Nintendo assets are included; the community sound database is downloaded by the user on first launch.
Licensed under GPL-3.0.
