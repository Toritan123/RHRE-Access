#!/bin/bash
# RHRE Access 起動スクリプト(アプリ本体から呼ばれます)
# $1 に .rhre3 のパスが入っていれば、そのファイルを開いた状態で起動します。
export PATH="/opt/homebrew/bin:/usr/local/bin:/opt/local/bin:$PATH"

HERE="$(cd "$(dirname "$0")" && pwd)"
APPDIR="$HERE/app"
SUPPORT="$HOME/Library/Application Support/RHRE Access"
VENV="$SUPPORT/venv"
PIDFILE="$SUPPORT/server.pid"     # サーバー自身が書きます
URLFILE="$SUPPORT/url.txt"            # サーバー自身が書きます
LOCKDIR="$SUPPORT/launching.lock"
LOG="$SUPPORT/log.txt"
OPENFILE="$1"

# 以前の名前(RemixVoice)のデータがあれば、新しい名前の場所へ移す(設定・自動保存・パターン・部品)。
# 以前の RemixVoice がまだ動いているときは移さずに、閉じてもらう。
OLD="$HOME/Library/Application Support/RemixVoice"
OLD_RUNNING=""
if [ -d "$OLD" ] && [ ! -e "$SUPPORT" ]; then
  if [ -s "$OLD/url.txt" ] && /usr/bin/curl -s -o /dev/null --max-time 3 "$(cat "$OLD/url.txt")"; then
    OLD_RUNNING=1
  else
    mv "$OLD" "$SUPPORT" && rm -f "$SUPPORT/url.txt" "$SUPPORT/remixvoice.pid"
    OLDC="$HOME/Library/Caches/RemixVoice"; NEWC="$HOME/Library/Caches/RHRE Access"
    [ -d "$OLDC" ] && [ ! -e "$NEWC" ] && mv "$OLDC" "$NEWC"
  fi
fi
[ -n "$OLD_RUNNING" ] || mkdir -p "$SUPPORT"

# 案内の言語: RHRE Accessで選んだ言語、まだなら Mac の言語
UILANG="$(/usr/bin/sed -n 's/.*"ui_lang": *"\([a-z]*\)".*/\1/p' "$SUPPORT/settings.json" 2>/dev/null)"
if [ -z "$UILANG" ]; then
  /usr/bin/defaults read -g AppleLanguages 2>/dev/null | /usr/bin/sed -n 2p | /usr/bin/grep -q '"\{0,1\}ja' && UILANG=ja || UILANG=en
fi
# $1=日本語  $2=英語
msg() { [ "$UILANG" = "ja" ] && printf '%s' "$1" || printf '%s' "$2"; }

# $1=本文  $2=自動で閉じるまでの秒数(省略なら押されるまで待つ)
say_dialog() {
  [ "$RHRE_ACCESS_QUIET" = "1" ] && { echo "[dialog] $1"; return 0; }
  local giveup=""
  [ -n "$2" ] && [ "$2" != "0" ] && giveup=" giving up after $2"
  /usr/bin/osascript -e "display dialog \"$1\" buttons {\"OK\"} default button 1 with title \"RHRE Access\" with icon note$giveup" >/dev/null 2>&1 || true
}

if [ -n "$OLD_RUNNING" ]; then
  say_dialog "$(msg "RemixVoice は RHRE Access という名前になりました。\n\n前の RemixVoice がまだ開いています。その画面(ブラウザのタブ)を閉じて、1分半ほど待ってから、もう一度 RHRE Access を開いてください。設定やパターンはそのまま引き継ぎます。" "RemixVoice is now called RHRE Access.\n\nThe old RemixVoice is still open. Close its browser tab, wait about a minute and a half, then open RHRE Access again. Your settings and patterns carry over.")"
  exit 0
fi

server_alive() {   # 動いていれば0を返し、URLを標準出力に出す
  [ -s "$PIDFILE" ] && [ -s "$URLFILE" ] || return 1
  local pid url
  pid="$(cat "$PIDFILE")"; url="$(cat "$URLFILE")"
  kill -0 "$pid" 2>/dev/null || return 1
  /usr/bin/curl -s -o /dev/null --max-time 3 "$url" || return 1
  echo "$url"
}

open_url() { [ "$RHRE_ACCESS_QUIET" = "1" ] && echo "URL: $1" || /usr/bin/open "$1"; }

# ---------- すでに動いていれば、それを表に出すだけ
if URL="$(server_alive)"; then
  open_url "$URL"
  [ -n "$OPENFILE" ] && say_dialog "$(msg "RHRE Accessはすでに開いています。$(basename "$OPENFILE") を開くには、編集中のリミックスを保存してから、画面の「開く」で選んでください。" "RHRE Access is already open. To open $(basename "$OPENFILE"), save the remix you are editing, then choose the file with Open on the page.")" 0
  exit 0
fi

# ---------- 起動処理は一度にひとつだけ(二重起動でサーバーが増えるのを防ぐ)
# 5分以上前のロックは、前回の異常終了の置き忘れとみなして外す
if [ -d "$LOCKDIR" ] && [ -z "$(find "$LOCKDIR" -maxdepth 0 -mmin -5 2>/dev/null)" ]; then
  rmdir "$LOCKDIR" 2>/dev/null
fi
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  # ほかの起動処理が進行中。立ち上がるのを待って、その画面を開く
  for i in $(seq 1 180); do
    if URL="$(server_alive)"; then open_url "$URL"; exit 0; fi
    sleep 1
  done
  rmdir "$LOCKDIR" 2>/dev/null
  say_dialog "$(msg "起動に時間がかかりすぎました。もう一度開いてみてください。\n\n記録: $LOG" "RHRE Access took too long to start. Please open it again.\n\nLog: $LOG")"
  exit 1
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null' EXIT

# ロック待ちの間に誰かが立ち上げ終えているかもしれないので、もう一度確認する
if URL="$(server_alive)"; then
  open_url "$URL"
  exit 0
fi

# ---------- Pythonを用意する
PY="$VENV/bin/python3"
if [ ! -x "$PY" ]; then
  BASEPY="$(command -v python3 || true)"
  if [ -z "$BASEPY" ]; then
    say_dialog "$(msg "RHRE Accessを動かすにはPython 3が必要です。\n\nターミナルを開いて次を実行し、画面の指示に従ってください。\n\n    xcode-select --install\n\nそのあとRHRE Accessをもう一度開いてください。" "RHRE Access needs Python 3.\n\nOpen Terminal, run the following and follow the instructions.\n\n    xcode-select --install\n\nThen open RHRE Access again.")"
    exit 1
  fi
  say_dialog "$(msg "はじめまして。RHRE Accessの初回準備をします。\n\n必要な部品をインターネットから取ってきます。1分から3分ほどかかります。\n終わったらもう一度お知らせしますので、そのままお待ちください。" "Welcome. RHRE Access is getting ready for the first time.\n\nIt downloads the parts it needs. This takes 1 to 3 minutes.\nYou will be told when it is done.")" 20
  {
    echo "=== 初回セットアップ $(date) ==="
    "$BASEPY" -m venv "$VENV" && "$PY" -m pip install --upgrade pip && \
    "$PY" -m pip install numpy soundfile Pillow
  } >> "$LOG" 2>&1
  if [ ! -x "$PY" ] || ! "$PY" -c "import numpy, soundfile" >/dev/null 2>&1; then
    say_dialog "$(msg "準備に失敗しました。インターネットにつながっているか確かめて、もう一度開いてみてください。\n\n詳しい記録:\n$LOG" "Setup failed. Check your internet connection and open RHRE Access again.\n\nLog:\n$LOG")"
    exit 1
  fi
  say_dialog "$(msg "準備ができました。RHRE Accessを開きます。\n\n次回からはすぐに起動します。" "Ready. RHRE Access is opening.\n\nFrom now on it starts right away.")" 15
fi

"$PY" -c "import numpy, soundfile, PIL" >/dev/null 2>&1 || \
  "$PY" -m pip install --quiet numpy soundfile Pillow >> "$LOG" 2>&1

# ---------- サーバーを起動(サーバー自身がPIDとURLを書きます)
cd "$APPDIR"
export RHRE_ACCESS_APP=1
export PYTHONUNBUFFERED=1
# アプリの中に __pycache__ を書かない(書くとアプリの署名が壊れる)
export PYTHONDONTWRITEBYTECODE=1
[ -n "$OPENFILE" ] && export RHRE_ACCESS_OPEN="$OPENFILE"
echo "=== 起動 $(date) ${OPENFILE:+開くファイル: $OPENFILE}" >> "$LOG"
"$PY" -c '
import sys, subprocess
log = open(sys.argv[1], "a")
subprocess.Popen(sys.argv[2:], stdout=log, stderr=log, start_new_session=True)
' "$LOG" "$PY" server.py --no-browser

for i in $(seq 1 180); do
  if URL="$(server_alive)"; then open_url "$URL"; exit 0; fi
  sleep 0.5
done
say_dialog "$(msg "起動に時間がかかりすぎました。もう一度開いてみてください。\n\n記録: $LOG" "RHRE Access took too long to start. Please open it again.\n\nLog: $LOG")"
exit 1
