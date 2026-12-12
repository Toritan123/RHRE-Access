# RHRE Access

リズム天国のリミックスを、キーボードとスクリーンリーダー(VoiceOver、NVDAなど)だけで作れるエディタです。
RHRE と同じファイル(.rhre3)を読み書きでき、RHREfresh の .rhref も開けます。
macOS・Windows・Linux で動きます。

RHRE Access は [RHRE](https://github.com/chrislo27/RhythmHeavenRemixEditor) とは別に作った非公式のツールです。
RHRE の作者とも任天堂とも関係ありません。

## 入れかた

[Releases](../../releases) から、お使いのパソコン用の zip をダウンロードして展開します。

- **Mac**(`RHRE-Access-<版>-Mac.zip`): 「インストール.command」を開くと、アプリケーションフォルダに入ります。macOS 11以降と Python 3 が必要です(無いときは起動時に案内します)。
- **Windows**(`RHRE-Access-<版>-Windows.zip`): 「RHRE Access.bat」を開きます。[Python](https://www.python.org/downloads/) 3.8以降が必要です。
- **Linux**(`RHRE-Access-<版>-Linux.zip`): 「rhre-access.sh」を開きます。`python3` と `python3-venv` が必要です。

初回だけ、必要な部品(numpy など)を取ってくるので1〜3分かかります。
ffmpeg があると、テンポに合わせて伸び縮みする音の高さが保たれ、動画も書き出せます
(Mac は `brew install ffmpeg`、Windows は `winget install ffmpeg`、Linux はパッケージマネージャーで)。

効果音は入っていません。初回起動時に、有志が更新している
[RHRE-database](https://github.com/TheAlternateDoctor/RHRE-database) をダウンロードします(約250MB)。
RHRE や RHREfresh のデータベースがすでにあれば、それを使います。カスタム効果音や保存したパターンもそのまま使えます。

## 使いかた

起動するとブラウザで編集画面が開きます。編集エリアで H キーを押すと、キー操作を読み上げます。
画面と読み上げは日本語と英語を切り替えられます(アプリの設定の「言語 / Language」)。
詳しくは zip に入っている「RHRE Accessの使い方.txt」を見てください。

## ソースから組み立てる

```
bash src/build/build_release.sh    # release/ に Mac・Windows・Linux の zip を作る
```
ソースのまま動かすときは `python3 src/start.py` です。

## ライセンス

GPL-3.0([LICENSE](LICENSE))

リズム天国は任天堂の著作物です。RHRE Access は任天堂の音声や画像を含みません。
ファイル形式と音の仕様は [RHRE](https://github.com/chrislo27/RhythmHeavenRemixEditor) と
[RHREfresh](https://github.com/RHREfresh/RhythmHeavenRemixEditorRefresh) にならっています。

---

RHRE Access is an editor for Rhythm Heaven custom remixes that works with the keyboard and a screen reader alone.
It reads and writes RHRE `.rhre3` files and opens RHREfresh `.rhref` files.
It is an unofficial tool, not affiliated with RHRE's author or with Nintendo.

Download the zip for your system from [Releases](../../releases):
on a Mac run `インストール.command` (installs the app); on Windows open `RHRE Access.bat`;
on Linux run `rhre-access.sh`. Windows and Linux need Python 3.8 or later.

The interface and speech are in English or Japanese (Settings → 言語 / Language; it follows your system language at first).
Press H in the editing area to hear the keys.
No Nintendo assets are included; the community sound database is downloaded on first launch. GPL-3.0.
