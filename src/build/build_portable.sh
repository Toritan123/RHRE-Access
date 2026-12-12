#!/bin/bash
# Windows・Linux 用の配布 zip を作る(release/RemixVoice-<版>-Windows-Linux.zip)
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$(dirname "$HERE")"
ROOT="$(dirname "$SRC")"
VER="$(sed -n 's/^APP_VERSION *= *"\(.*\)"/\1/p' "$SRC/server.py")"
STAGE="$(mktemp -d)/RemixVoice"
mkdir -p "$STAGE/app"
cp "$SRC/server.py" "$SRC/remixvoice.py" "$SRC/editing.py" "$SRC/start_remixvoice.py" \
   "$SRC/game_names_ja.json" "$SRC/game_order.json" "$SRC/i18n_en.json" "$STAGE/app/"
cp -R "$SRC/web" "$STAGE/app/web"
cp "$HERE/portable/RemixVoice.bat" "$HERE/portable/remixvoice.sh" "$STAGE/"
cp "$SRC/RemixVoiceの使い方.txt" "$STAGE/"
find "$STAGE" -name "__pycache__" -prune -exec rm -rf {} + -o -name ".DS_Store" -delete
mkdir -p "$ROOT/release"
OUT="$ROOT/release/RemixVoice-$VER-Windows-Linux.zip"
rm -f "$OUT"
# Windows のエクスプローラーで日本語のファイル名が化けないよう、UTF-8の印付きで詰める(Pythonのzipfile)
python3 - "$(dirname "$STAGE")" "$OUT" <<'PY'
import os, sys, zipfile
base, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for root, dirs, files in os.walk(os.path.join(base, "RemixVoice")):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(root, name)
            arc = os.path.relpath(full, base)
            info = zipfile.ZipInfo.from_file(full, arc)
            with open(full, "rb") as f:
                z.writestr(info, f.read(), zipfile.ZIP_DEFLATED)
PY
rm -rf "$(dirname "$STAGE")"
echo "$OUT"
