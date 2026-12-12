#!/bin/bash
# RHRE Access をアプリケーションフォルダに入れて、すぐ開けるようにします。
cd "$(dirname "$0")"
APP="RHRE Access.app"
DEST="/Applications"

echo "RHRE Access インストーラ"
echo "======================="
echo

if [ ! -d "$APP" ]; then
  echo "エラー: $APP がこのフォルダに見つかりません。"
  echo "このファイルは RHRE Access.app と同じフォルダに置いて実行してください。"
  echo; echo "何かキーを押すと閉じます。"; read -r -n 1 -s; exit 1
fi

if [ ! -w "$DEST" ]; then
  DEST="$HOME/Applications"
  mkdir -p "$DEST"
  echo "アプリケーションフォルダに書き込めないので、$DEST に入れます。"
fi

if [ -d "$DEST/$APP" ]; then
  echo "すでに入っている RHRE Access を新しいものに置き換えます。"
  rm -rf "$DEST/$APP"
fi

# 以前の名前(RemixVoice)のアプリは、動いていなければ片付ける
OLDAPP="$DEST/RemixVoice.app"
if [ -d "$OLDAPP" ]; then
  if pgrep -f "RemixVoice.app/Contents" >/dev/null 2>&1; then
    echo "前の名前の RemixVoice が動いているので、残しておきます。閉じてから、このファイルをもう一度開くと片付けます。"
  else
    echo "前の名前の RemixVoice を片付けます(設定やパターンは RHRE Access が引き継ぎます)。"
    rm -rf "$OLDAPP"
  fi
fi

echo "コピーしています..."
cp -R "$APP" "$DEST/"

echo "セキュリティの印を外しています..."
xattr -dr com.apple.quarantine "$DEST/$APP" 2>/dev/null || true

echo
echo "できました。$DEST に RHRE Access が入りました。"
echo "Launchpad や Spotlight から「RHRE Access」で開けます。"
echo "リミックスファイル(.rhre3)を右クリックして「このアプリケーションで開く」でも開けます。"
echo
echo "何かキーを押すと閉じます。"
read -r -n 1 -s
