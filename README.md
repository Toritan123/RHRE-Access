# RemixVoice

リズム天国のリミックスを作るmacOSアプリです。キーボードとVoiceOverだけで操作できます。
RHREと同じファイル(.rhre3)を読み書きでき、RHREfreshの .rhref も開けます。

## 入れかた

1. [Releases](../../releases) から zip をダウンロードして開きます。
2. 中の「インストール.command」を開くと、RemixVoice がアプリケーションフォルダに入ります。

macOS 11以降と Python 3 が必要です(Python が無いときは起動時に案内します)。
ffmpeg があると、テンポに合わせて伸び縮みする音の高さが保たれ、動画も書き出せます(`brew install ffmpeg`)。

効果音はアプリに入っていません。初回起動時に、有志が更新している
[RHRE-database](https://github.com/TheAlternateDoctor/RHRE-database) をダウンロードします(約250MB)。
RHREやRHREfreshのデータベースがすでにあれば、それを使います。

## 使いかた

起動するとブラウザで編集画面が開きます。編集エリアで H キーを押すと、キー操作を読み上げます。
画面と読み上げは日本語と英語を切り替えられます(アプリの設定の「言語 / Language」)。
詳しくはアプリに入っている「RemixVoiceの使い方.txt」を見てください。

## ソースから組み立てる

```
bash src/build/build_app.sh
```

## ライセンス

GPL-3.0([LICENSE](LICENSE))

リズム天国は任天堂の著作物です。RemixVoiceは任天堂とは関係のない非公式のツールで、任天堂の音声や画像は含みません。
ファイル形式と音の仕様は [RHRE](https://github.com/chrislo27/RhythmHeavenRemixEditor) と
[RHREfresh](https://github.com/RHREfresh/RhythmHeavenRemixEditorRefresh) にならっています。

---

RemixVoice is a macOS editor for Rhythm Heaven custom remixes that works with the keyboard and VoiceOver alone.
It reads and writes RHRE `.rhre3` files and opens RHREfresh `.rhref` files.
The interface and speech are in English or Japanese (Settings → 言語 / Language; it follows your Mac's language at first).
Press H in the editing area to hear the keys.
No Nintendo assets are included; the community sound database is downloaded on first launch. GPL-3.0.
