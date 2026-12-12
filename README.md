# RemixVoice

リズム天国のリミックスを作るアプリです。キーボードとスクリーンリーダー(VoiceOver、NVDAなど)だけで操作できます。
macOS・Windows・Linux で動きます。
RHREと同じファイル(.rhre3)を読み書きでき、RHREfreshの .rhref も開けます。

## 入れかた

**Mac**

1. [Releases](../../releases) から `RemixVoice-<版>.zip` をダウンロードして開きます。
2. 中の「インストール.command」を開くと、RemixVoice がアプリケーションフォルダに入ります。

macOS 11以降と Python 3 が必要です(Python が無いときは起動時に案内します)。

**Windows・Linux**

1. [Releases](../../releases) から `RemixVoice-<版>-Windows-Linux.zip` をダウンロードして、好きな場所に展開します。
2. Windows は「RemixVoice.bat」、Linux は「remixvoice.sh」を開きます。

Python 3.8以降が必要です。Windows は [python.org](https://www.python.org/downloads/) から入れてください。
Linux は `python3` と `python3-venv` をパッケージマネージャーで入れてください。
初回だけ、必要な部品(numpy など)を取ってくるので1〜3分かかります。

ffmpeg があると、テンポに合わせて伸び縮みする音の高さが保たれ、動画も書き出せます
(Mac は `brew install ffmpeg`、Windows は `winget install ffmpeg`、Linux はパッケージマネージャーで)。

効果音はアプリに入っていません。初回起動時に、有志が更新している
[RHRE-database](https://github.com/TheAlternateDoctor/RHRE-database) をダウンロードします(約250MB)。
RHREやRHREfreshのデータベースがすでにあれば、それを使います。カスタム効果音やパターンもそのまま使えます。

## 使いかた

起動するとブラウザで編集画面が開きます。編集エリアで H キーを押すと、キー操作を読み上げます。
画面と読み上げは日本語と英語を切り替えられます(アプリの設定の「言語 / Language」)。
詳しくはアプリに入っている「RemixVoiceの使い方.txt」を見てください。

## ソースから組み立てる

```
bash src/build/build_app.sh        # Mac のアプリ
bash src/build/build_portable.sh   # Windows・Linux 用の zip
```
ソースのまま動かすときは `python3 src/start_remixvoice.py` です。

## ライセンス

GPL-3.0([LICENSE](LICENSE))

リズム天国は任天堂の著作物です。RemixVoiceは任天堂とは関係のない非公式のツールで、任天堂の音声や画像は含みません。
ファイル形式と音の仕様は [RHRE](https://github.com/chrislo27/RhythmHeavenRemixEditor) と
[RHREfresh](https://github.com/RHREfresh/RhythmHeavenRemixEditorRefresh) にならっています。

---

RemixVoice is an editor for Rhythm Heaven custom remixes that works with the keyboard and a screen reader alone.
It runs on macOS (app), Windows (`RemixVoice.bat`) and Linux (`remixvoice.sh`); Windows and Linux need Python 3.8 or later.
It reads and writes RHRE `.rhre3` files and opens RHREfresh `.rhref` files.
The interface and speech are in English or Japanese (Settings → 言語 / Language; it follows your system language at first).
Press H in the editing area to hear the keys.
No Nintendo assets are included; the community sound database is downloaded on first launch. GPL-3.0.
