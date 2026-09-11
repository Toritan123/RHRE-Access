#!/bin/bash
# RemixVoice をアプリケーションフォルダに入れて、すぐ開けるようにします。
cd "$(dirname "$0")"
APP="RemixVoice.app"
DEST="/Applications"

echo "RemixVoice インストーラ"
echo "======================="
echo

if [ ! -d "$APP" ]; then
  echo "エラー: $APP がこのフォルダに見つかりません。"
  echo "このファイルは RemixVoice.app と同じフォルダに置いて実行してください。"
  echo; echo "何かキーを押すと閉じます。"; read -r -n 1 -s; exit 1
fi

if [ ! -w "$DEST" ]; then
  DEST="$HOME/Applications"
  mkdir -p "$DEST"
  echo "アプリケーションフォルダに書き込めないので、$DEST に入れます。"
fi

if [ -d "$DEST/$APP" ]; then
  echo "すでに入っている RemixVoice を新しいものに置き換えます。"
  rm -rf "$DEST/$APP"
fi

echo "コピーしています..."
cp -R "$APP" "$DEST/"

echo "セキュリティの印を外しています..."
xattr -dr com.apple.quarantine "$DEST/$APP" 2>/dev/null || true

echo "使い方の説明をコピーしています..."
cp -f "RemixVoiceの使い方.txt" "はじめにお読みください.txt" "$DEST/" 2>/dev/null || true

echo
echo "できました。$DEST に RemixVoice が入りました。"
echo "Launchpad や Spotlight から「RemixVoice」で開けます。"
echo "リミックスファイル(.rhre3)を右クリックして「このアプリケーションで開く」でも開けます。"
echo
echo "何かキーを押すと閉じます。"
read -r -n 1 -s
