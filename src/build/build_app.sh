#!/bin/bash
# RHRE Access.app を組み立てる。src/ の中身を入れ替えたら、これを実行してください。
#   使い方:  bash src/build/build_app.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"      # src/build
SRC="$(dirname "$HERE")"                    # src
DIST="$(dirname "$SRC")"                    # RHRE Access-dist
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

osacompile -s -o "$WORK/RHRE Access.app" "$HERE/main.applescript" >/dev/null   # -s: 開いたままにする(stay-open)
APP="$WORK/RHRE Access.app"
mkdir -p "$APP/Contents/Resources/app"
cp "$SRC/server.py" "$SRC/engine.py" "$SRC/editing.py" "$SRC/game_names_ja.json" "$SRC/game_order.json" "$SRC/i18n_en.json" \
   "$SRC/RHRE Accessの使い方.txt" "$APP/Contents/Resources/app/"
cp -R "$SRC/web" "$APP/Contents/Resources/app/web"
cp "$HERE/launcher.sh" "$APP/Contents/Resources/launcher.sh"
chmod +x "$APP/Contents/Resources/launcher.sh"
cp "$HERE/app.icns" "$APP/Contents/Resources/droplet.icns"

PL="$APP/Contents/Info.plist"
PB=/usr/libexec/PlistBuddy
setk() { $PB -c "Add :$1 string $2" "$PL" 2>/dev/null || $PB -c "Set :$1 $2" "$PL"; }
$PB -c "Set :CFBundleName 'RHRE Access'" "$PL"
setk CFBundleDisplayName "'RHRE Access'"
setk CFBundleIdentifier io.github.toritan123.rhre-access
setk CFBundleShortVersionString "$(grep -o 'APP_VERSION = "[^"]*"' "$SRC/server.py" | cut -d'"' -f2)"
setk CFBundleVersion "$(grep -o 'APP_VERSION = "[^"]*"' "$SRC/server.py" | cut -d'"' -f2)"
setk LSMinimumSystemVersion 11.0
setk NSHumanReadableCopyright "'RHRE Access — GNU GPL v3'"
setk NSAppleEventsUsageDescription "'RHRE Accessが編集画面をブラウザで開くために使います。'"
for k in NSDownloadsFolderUsageDescription NSDocumentsFolderUsageDescription \
         NSDesktopFolderUsageDescription NSRemovableVolumesUsageDescription; do
  setk "$k" "'RHRE Accessがリミックスファイルや音楽ファイルを読み書きするために使います。'"
done
# osacompile の雛形に入っている、関係のない権限の説明を消す
for k in NSContactsUsageDescription NSRemindersUsageDescription NSPhotoLibraryUsageDescription \
         NSCameraUsageDescription NSHomeKitUsageDescription NSSystemAdministrationUsageDescription \
         NSMicrophoneUsageDescription NSCalendarsUsageDescription NSAppleMusicUsageDescription \
         NSMotionUsageDescription NSSpeechRecognitionUsageDescription NSSiriUsageDescription \
         NSLocationUsageDescription NSFileProviderPresenceUsageDescription \
         NSFileProviderDomainUsageDescription NSVideoSubscriberAccountUsageDescription \
         NSBluetoothAlwaysUsageDescription; do
  $PB -c "Delete :$k" "$PL" 2>/dev/null || true
done
# .rhre3(RHRE本家)と .rhref(RHREfresh)を開けるアプリとして登録する
$PB -c "Delete :CFBundleDocumentTypes" "$PL" 2>/dev/null || true
$PB -c "Add :CFBundleDocumentTypes array" "$PL"
$PB -c "Add :CFBundleDocumentTypes:0 dict" "$PL"
$PB -c "Add :CFBundleDocumentTypes:0:CFBundleTypeName string 'RHRE リミックス'" "$PL"
$PB -c "Add :CFBundleDocumentTypes:0:CFBundleTypeRole string Editor" "$PL"
$PB -c "Add :CFBundleDocumentTypes:0:LSHandlerRank string Alternate" "$PL"
$PB -c "Add :CFBundleDocumentTypes:0:CFBundleTypeExtensions array" "$PL"
$PB -c "Add :CFBundleDocumentTypes:0:CFBundleTypeExtensions:0 string rhre3" "$PL"
$PB -c "Add :CFBundleDocumentTypes:0:CFBundleTypeExtensions:1 string rhref" "$PL"

find "$APP" \( -name "__pycache__" -o -name "*.pid" -o -name ".DS_Store" \) -exec rm -rf {} + 2>/dev/null || true
codesign --force --sign - "$APP" >/dev/null 2>&1
codesign --verify "$APP"

rm -rf "$DIST/RHRE Access.app"
cp -R "$APP" "$DIST/RHRE Access.app"
echo "組み立てました: $DIST/RHRE Access.app"
