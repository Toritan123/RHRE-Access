#!/bin/bash
# 配布用の zip を3つ作る(release/ の中)
#   RHRE-Access-<版>-Mac.zip      アプリとインストーラ
#   RHRE-Access-<版>-Windows.zip  RHRE Access.bat と app フォルダ
#   RHRE-Access-<版>-Linux.zip    rhre-access.sh と app フォルダ
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$(dirname "$HERE")"
ROOT="$(dirname "$SRC")"
VER="$(sed -n 's/^APP_VERSION *= *"\(.*\)"/\1/p' "$SRC/server.py")"
OUTDIR="$ROOT/release"
mkdir -p "$OUTDIR"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# Windows のエクスプローラーで日本語やスペースの入ったファイル名が化けないよう、
# UTF-8の印付きで詰める(Pythonのzipfile)。実行できる印(Linuxの .sh)も残す。
pack() {   # $1=詰めるフォルダ $2=出力先
  rm -f "$2"
  python3 - "$1" "$2" <<'PY'
import os, sys, zipfile
top, out = sys.argv[1], sys.argv[2]
base = os.path.dirname(top)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for root, dirs, files in os.walk(top):
        dirs.sort()
        for name in sorted(files):
            if name == ".DS_Store":
                continue
            full = os.path.join(root, name)
            info = zipfile.ZipInfo.from_file(full, os.path.relpath(full, base))
            with open(full, "rb") as f:
                z.writestr(info, f.read(), zipfile.ZIP_DEFLATED)
PY
  echo "$2"
}

app_files() {   # $1=入れ先の app フォルダ
  mkdir -p "$1"
  cp "$SRC/server.py" "$SRC/engine.py" "$SRC/editing.py" "$SRC/start.py" \
     "$SRC/game_names_ja.json" "$SRC/game_order.json" "$SRC/i18n_en.json" "$1/"
  cp -R "$SRC/web" "$1/web"
  find "$1" -name "__pycache__" -prune -exec rm -rf {} +
}

# Mac
bash "$HERE/build_app.sh" >/dev/null
M="$WORK/mac/RHRE Access"
mkdir -p "$M"
cp -R "$ROOT/RHRE Access.app" "$M/"
cp "$ROOT/インストール.command" "$M/"
pack "$M" "$OUTDIR/RHRE-Access-$VER-Mac.zip"

# Windows
W="$WORK/win/RHRE Access"
app_files "$W/app"
cp "$HERE/portable/RHRE Access.bat" "$SRC/RHRE Accessの使い方.txt" "$W/"
pack "$W" "$OUTDIR/RHRE-Access-$VER-Windows.zip"

# Linux
L="$WORK/linux/RHRE Access"
app_files "$L/app"
cp "$HERE/portable/rhre-access.sh" "$SRC/RHRE Accessの使い方.txt" "$L/"
chmod +x "$L/rhre-access.sh"
pack "$L" "$OUTDIR/RHRE-Access-$VER-Linux.zip"
