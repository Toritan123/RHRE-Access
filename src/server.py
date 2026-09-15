#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RemixVoice GUI v2 - RHREに近い操作感のキーボード編集画面
- 矢印キーでパターン選択(フォーカスしただけで自動試聴)
- パターン(複数音のまとまり)を優先表示
- 読み上げはVoiceOver自身が行うので、VoiceOverの速度設定がそのまま反映されます
起動後 http://127.0.0.1:8765 が自動で開きます。
"""

import atexit
import copy
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import wave
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from remixvoice import (HAS_FFMPEG, RHRE_MUSIC_EXTS, SfxDatabase, Remix, AudioEngine, TempoChange,
                        default_duration, normalize, detect_leading_silence, detect_bpm,
                        SAMPLE_RATE, SERIES_JA)

PORT = 8765

db = SfxDatabase()
audio = None
remix = None
lock = threading.Lock()
undo_stack = []
redo_stack = []
preview_cache = {}
preview_lock = threading.Lock()
# ミックス結果のキャッシュ(編集のたびに1回だけ計算し、再生位置の変更では再計算しない)
state_version = [0]
render_cache = {"version": -1, "total": None}
music_analysis = {"silence": 0.0, "bpm": None, "conf": 0.0}


# アプリ(.app)として起動したときは、画面を閉じたらサーバーも自動で終わる。
# 起動しっぱなしのプロセスが溜まってMacが熱くなるのを構造的に防ぐため。
APP_MODE = os.environ.get("REMIXVOICE_APP") == "1"
# アプリとして動くときの状態ファイル。ランチャーはこれを見て
# 「もう動いているか」「どのURLか」を判断する(ログを読み取るより確実)
SUPPORT_DIR = os.path.expanduser("~/Library/Application Support/RemixVoice")
URL_FILE = os.path.join(SUPPORT_DIR, "url.txt")
PID_FILE = os.path.join(SUPPORT_DIR, "remixvoice.pid")


def write_state(url):
    os.makedirs(SUPPORT_DIR, exist_ok=True)
    with open(PID_FILE, "w") as f:
        f.write(str(os.getpid()))
    with open(URL_FILE, "w") as f:
        f.write(url)


def clear_state():
    """自分が書いた状態ファイルだけ消す(別の起動中インスタンスのものは消さない)"""
    try:
        with open(PID_FILE) as f:
            if f.read().strip() != str(os.getpid()):
                return
    except OSError:
        return
    for f in (PID_FILE, URL_FILE):
        try:
            os.remove(f)
        except OSError:
            pass
# ---------------------------------------------------------------- 自動保存
# 電源が急に切れても作業が消えないように、編集があったときだけ控えを取る。
# 次の起動で「前回の続きがあります」と知らせて、そこから戻せるようにする。
AUTOSAVE_DIR = os.path.join(SUPPORT_DIR, "autosave")
_AS_TAG = "" if APP_MODE else "-dev"
AUTOSAVE_FILE = os.path.join(AUTOSAVE_DIR, "autosave%s.rhre3" % _AS_TAG)
AUTOSAVE_PREV = os.path.join(AUTOSAVE_DIR, "autosave%s-1つ前.rhre3" % _AS_TAG)
AUTOSAVE_META = os.path.join(AUTOSAVE_DIR, "autosave%s.json" % _AS_TAG)
AUTOSAVE_INTERVAL = 20.0
# found = 起動時に見つけた前回の続き、saved_version = 最後に控えを取ったときの版
autosave = {"found": None, "saved_version": -1, "time": 0.0}


def autosave_found():
    """前回の続きが残っていれば、その内容を返す(無ければ None)"""
    try:
        with open(AUTOSAVE_META, encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return None
    if not meta.get("entities") or not os.path.exists(AUTOSAVE_FILE):
        return None
    meta["when"] = time.strftime("%m月%d日 %H時%M分", time.localtime(meta.get("time", 0)))
    return meta


def autosave_write():
    """いま編集中のリミックスの控えを取る(呼ぶ側が lock を持っていること)"""
    os.makedirs(AUTOSAVE_DIR, exist_ok=True)
    tmp = AUTOSAVE_FILE + ".tmp"
    keep = getattr(remix, "file_path", None)
    remix.save(tmp)
    remix.file_path = keep      # 控えを取っただけなので、開いているファイル名は変えない
    if os.path.exists(AUTOSAVE_FILE):
        try:
            os.replace(AUTOSAVE_FILE, AUTOSAVE_PREV)    # 1つ前の控えも残しておく
        except OSError:
            pass
    os.replace(tmp, AUTOSAVE_FILE)
    autosave["saved_version"] = state_version[0]
    autosave["time"] = time.time()
    with open(AUTOSAVE_META, "w", encoding="utf-8") as f:
        json.dump({"time": autosave["time"],
                   "entities": len(remix.entities),
                   "path": keep or "",
                   "name": (os.path.splitext(os.path.basename(keep))[0] if keep else ""),
                   "music": remix.music_name or ""}, f, ensure_ascii=False)


def autosave_clear():
    for f in (AUTOSAVE_FILE, AUTOSAVE_PREV, AUTOSAVE_META):
        try:
            os.remove(f)
        except OSError:
            pass
    autosave["found"] = None
    autosave["saved_version"] = state_version[0]


def save_before_exit():
    """終了する前に、編集中のものを必ず控えておく(電源断以外は、これで何も失われない)"""
    try:
        if remix is not None and remix.entities:
            got = lock.acquire(timeout=5)
            try:
                autosave_write()
                print("終了する前に自動保存しました。")
            finally:
                if got:
                    lock.release()
    except Exception as e:
        print("終了前の自動保存に失敗しました: %s" % e)


def autosave_loop():
    while True:
        time.sleep(AUTOSAVE_INTERVAL)
        try:
            with lock:
                if remix is not None and remix.entities and state_version[0] != autosave["saved_version"]:
                    autosave_write()
        except Exception as e:
            print("自動保存に失敗しました: %s" % e)


PING_TIMEOUT = 90.0        # この秒数だけ画面から連絡が来なければ終了
last_ping = [0.0]


def watchdog():
    last_tick = time.time()
    while True:
        time.sleep(10)
        now = time.time()
        # Macが眠っていた間は数えない。眠っている間は画面から連絡が来ないので、
        # そのまま数えると、目を覚ました直後に「閉じられた」と勘違いして終わってしまう。
        # (2026年9月、これで編集中のリミックスが失われた)
        if now - last_tick > 60:
            print("Macが眠っていたようです。画面からの連絡を待ち直します。")
            last_ping[0] = now
        last_tick = now
        if last_ping[0] and now - last_ping[0] > PING_TIMEOUT:
            print("画面が閉じられたので終了します。")
            save_before_exit()
            clear_state()
            os._exit(0)


# ---------------------------------------------------------------- 効果音データベースの取得
# 進み具合を画面に読み上げさせるため、状態を共有辞書で持つ
db_setup = {"state": "idle", "percent": 0, "message": "", "error": ""}


def _db_set(state, percent, message, error=""):
    db_setup.update(state=state, percent=int(percent), message=message, error=error)


def download_database():
    """効果音データベースを取得する。gitがあれば浅いクローン(あとで更新できる)、
    無ければZIPを展開する。進み具合は db_setup に書き込む。"""
    import shutil as _sh
    import zipfile
    import urllib.request
    from remixvoice import SFX_REPO, SFX_ZIP, SFX_ROOT
    target = SFX_ROOT                       # 例: ~/.rhre3/sfx/master
    parent = os.path.dirname(target)        # 例: ~/.rhre3/sfx
    tmp = target + ".tmp"
    try:
        _db_set("running", 0, "準備しています")
        if os.path.isdir(tmp):
            _sh.rmtree(tmp, ignore_errors=True)
        os.makedirs(parent, exist_ok=True)

        git = _sh.which("git")
        if git:
            _db_set("running", 2, "効果音データベースをダウンロードしています")
            proc = subprocess.Popen(
                [git, "clone", "--depth", "1", "--progress", SFX_REPO, tmp],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", bufsize=1)
            last = 0
            for line in proc.stdout:
                m = _re.search(r"(Receiving objects|Resolving deltas|Updating files):\s+(\d+)%", line)
                if m:
                    pct = int(m.group(2))
                    # 受信を5〜85%、展開を85〜97%に割り当てる
                    if m.group(1) == "Receiving objects":
                        val = 5 + pct * 0.80
                    elif m.group(1) == "Resolving deltas":
                        val = 85 + pct * 0.05
                    else:
                        val = 90 + pct * 0.07
                    if val - last >= 1:
                        last = val
                        _db_set("running", val, f"ダウンロード中 {int(val)}パーセント")
            if proc.wait() != 0:
                raise RuntimeError("gitでの取得に失敗しました")
        else:
            _db_set("running", 2, "効果音データベースをダウンロードしています")
            zpath = os.path.join(parent, "db.zip")
            with urllib.request.urlopen(SFX_ZIP) as r, open(zpath, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                got = 0
                last = 0
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    val = 5 + (got / total * 80 if total else 40)
                    if val - last >= 1:
                        last = val
                        _db_set("running", val, f"ダウンロード中 {int(val)}パーセント")
            _db_set("running", 86, "展開しています")
            with zipfile.ZipFile(zpath) as z:
                z.extractall(parent)
            os.remove(zpath)
            extracted = os.path.join(parent, "RHRE-database-master")
            os.rename(extracted, tmp)

        if not os.path.isdir(os.path.join(tmp, "games")):
            raise RuntimeError("取得したデータにgamesフォルダがありません")

        _db_set("running", 97, "入れ替えています")
        if os.path.isdir(target):
            old = target + ".old"
            _sh.rmtree(old, ignore_errors=True)
            os.rename(target, old)
            _sh.rmtree(old, ignore_errors=True)
        os.rename(tmp, target)

        _db_set("running", 98, "効果音を読み込んでいます")
        with lock:
            n = db.load(required=False)
            for gid, g in db.games.items():
                jp = jp_game_name(g.get("name", ""))
                if jp:
                    db.aliases[gid] = jp
            build_variants()
        _db_set("done", 100, f"効果音データベースの用意ができました。{n}ゲームです。"
                             "このページを読み込み直すと使えます。")
    except Exception as e:
        _sh.rmtree(tmp, ignore_errors=True)
        _db_set("error", 0, "ダウンロードに失敗しました", str(e))


APP_NAME = "RemixVoice"
APP_VERSION = "1.0"
APP_DESC = "リズム天国のリミックスを、キーボードと読み上げだけで作るエディタ"


def bump_version():
    state_version[0] += 1

KIND_JA = {"cue": "単音", "pattern": "パターン", "keepTheBeat": "キープザビート",
           "randomCue": "ランダム", "equidistant": "等間隔",
           "pitchBenderEntity": "ピッチベンダー"}
NOTE_JA = ["ド", "ド#", "レ", "レ#", "ミ", "ファ", "ファ#", "ソ", "ソ#", "ラ", "ラ#", "シ"]

# ゲームの日本語名(game_names_ja.json、ユーザー編集可)
GAME_NAMES_JA = {}
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_names_ja.json"), encoding="utf-8") as _f:
        GAME_NAMES_JA = {k: v for k, v in json.load(_f).items() if not k.startswith("_")}
except Exception:
    pass

import re as _re


# ゲームの登場順(game_order.json、ユーザー編集可)。series値 -> 英語ベース名の配列
GAME_ORDER = {}
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_order.json"), encoding="utf-8") as _f:
        GAME_ORDER = {k: v for k, v in json.load(_f).items() if not k.startswith("_")}
except Exception:
    pass


def order_index(g):
    """登場順の並び位置。定義に無ければ大きい値(=末尾)"""
    key = "custom" if g.get("_custom") else g.get("series", "")
    lst = GAME_ORDER.get(key, [])
    m = _re.match(r"^(.*?)(\s*\(.*\))?$", g.get("name", ""))
    base = m.group(1).strip()
    for suf in (" 2", " Tempo Up!"):
        if base.endswith(suf):
            base = base[:-len(suf)].strip()
    try:
        return lst.index(base)
    except ValueError:
        return len(lst) + 500


SETTINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "remixvoice_settings.json")
settings = {"name_lang": "ja", "order_mode": "name", "volume_normalize": True,
            "auto_select": True, "sfx_lang": "ja"}
try:
    with open(SETTINGS_PATH, encoding="utf-8") as _f:
        settings.update(json.load(_f))
except Exception:
    pass


def save_settings():
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False)
    except OSError:
        pass


def jp_game_name(en_name):
    """英語ゲーム名を日本語名に変換。無ければNone"""
    # カッコ付きの完全名が登録されていればそれを優先(例: Samurai Slice (Fever))
    if en_name in GAME_NAMES_JA:
        return GAME_NAMES_JA[en_name]
    m = _re.match(r"^(.*?)(\s*\(.*\))?$", en_name)
    base, suffix = m.group(1).strip(), (m.group(2) or "").strip()
    extra = ""
    if base in GAME_NAMES_JA:
        jp = GAME_NAMES_JA[base]
    else:
        b = base
        if b.endswith(" Tempo Up!"):
            b, extra = b[:-10].strip(), " テンポアップ"
        elif b.endswith(" 2"):
            b, extra = b[:-2].strip(), " 2"
        jp = GAME_NAMES_JA.get(b)
        if jp is None:
            return None
    if suffix:
        suffix = (suffix.replace("(Megamix)", "(ベスト+)")
                        .replace("(Fever)", "(みんなの)")
                        .replace("(Remix ", "(リミックス "))
    return jp + extra + ((" " + suffix) if suffix else "")


def display_game_name(g):
    en = g.get("name", g["id"])
    name = en if settings.get("name_lang") == "en" else (jp_game_name(en) or en)
    lang = lang_label(g)
    return f"{name}({lang})" if lang else name


def can_repitch(obj):
    """RHRE準拠: repitchableなキューを含むものだけ音程変更できる"""
    if obj is None:
        return False
    if obj["type"] == "pitchBenderEntity":
        return True
    if obj["type"] == "cue":
        return bool(obj.get("repitchable"))
    if obj.get("repitchable"):
        return True
    for p in obj.get("cues", []):
        child = db.resolve(p["id"].replace("*", obj["_game"]))
        if child is not None and child["type"] == "cue" and child.get("repitchable"):
            return True
    return False


def is_stretchable(obj):
    """RHRE準拠: 伸縮できるエンティティか"""
    if obj is None:
        return False
    t = obj["type"]
    if t == "pitchBenderEntity":
        return True
    if t == "keepTheBeat":
        return True
    return bool(obj.get("stretchable"))


def safe_filename(name, default, ext):
    """ユーザーが入力した名前を安全なファイル名にする(パス区切り等を除去)"""
    name = (name or "").strip()
    name = _re.sub(r'[\\/:*?"<>|\r\n\t]', "", name)
    name = name.strip(". ")
    if not name:
        name = default
    if len(name) > 80:
        name = name[:80]
    if name.lower().endswith("." + ext):
        name = name[: -(len(ext) + 1)]
    return name + "." + ext


def beat_of(sec):
    """秒をおおよその拍に直す(読み上げ用。テンポ変更にも追随する)"""
    if remix is None:
        return 0.0
    lo, hi = 0.0, 1.0
    # 目的の秒を超えるまで拍を伸ばす
    for _ in range(40):
        if remix.tempo.beats_to_seconds(hi) >= sec:
            break
        lo, hi = hi, hi * 2
    else:
        return round(hi, 3)
    if sec <= 0:
        # マイナス側は開始テンポで概算
        return round(sec * remix.tempo.changes[0].bpm / 60.0, 3)
    for _ in range(40):
        mid = (lo + hi) / 2
        if remix.tempo.beats_to_seconds(mid) < sec:
            lo = mid
        else:
            hi = mid
    return round((lo + hi) / 2, 3)


def swing_label(t):
    """テンポ変更のスイング状態を短い日本語にする(一覧表示用)"""
    if t.swing_ratio <= 50:
        return ""
    names = {60: "弱スイング", 67: "シャッフル", 72: "強スイング", 75: "付点"}
    nm = names.get(t.swing_ratio, f"{t.swing_ratio}%")
    unit = "8分" if t.swing_division >= 1.0 else "16分"
    return f" スイング:{nm}({unit})"


def note_name(obj, semitone):
    written = obj.get("writtenPitch", 0) if obj and obj["type"] == "cue" else 0
    return NOTE_JA[((semitone + written) % 12 + 12) % 12]


# ---------------------------------------------------------------- 状態のスナップショット(アンドゥ)

def snapshot():
    return {
        "entities": copy.deepcopy(remix.entities),
        "tempos": copy.deepcopy(remix.tempo.changes),
        "volumes": copy.deepcopy(remix.music_volumes),
        "sfx_volumes": copy.deepcopy(getattr(remix, "sfx_volumes", [])),
        "music_start": remix.music_start_sec,
        "music_trim": getattr(remix, "music_trim_sec", 0.0),
    }


def restore(s):
    remix.entities = copy.deepcopy(s["entities"])
    remix.tempo.changes = copy.deepcopy(s["tempos"])
    remix.music_volumes = copy.deepcopy(s["volumes"])
    remix.sfx_volumes = copy.deepcopy(s.get("sfx_volumes", []))
    remix.music_start_sec = s["music_start"]
    remix.music_trim_sec = s.get("music_trim", 0.0)
    remix.dirty = True


def push_undo():
    undo_stack.append(snapshot())
    if len(undo_stack) > 100:
        undo_stack.pop(0)
    redo_stack.clear()
    bump_version()


# ---------------------------------------------------------------- ゲーム/オブジェクト一覧

def game_has_sound(g):
    """そのゲームに音の出る効果音が1つでもあるか(Visual Effects等の音無しゲームを除くため)"""
    if "_has_sound" in g:
        return g["_has_sound"]
    hs = any(o.get("type") == "cue" and db.sound_path(o["_fullId"]) for o in g["objects"])
    g["_has_sound"] = hs
    return hs


def base_game_id(g):
    """言語違いをまとめるためのベースID。末尾の言語コードを外す(DS等の大文字の後でも効くように)。"""
    if g.get("_custom"):
        return g["id"]
    return _re.sub(r'(?<=[A-Za-z0-9])(En|Es|Fr|Ja|Ko|De|It|Pt|Nl|Ru)$', '', g["id"])


LANG_JA = {"ja": "日本語", "en": "英語", "de": "ドイツ語", "es": "スペイン語",
           "fr": "フランス語", "it": "イタリア語", "ko": "韓国語",
           "pt": "ポルトガル語", "nl": "オランダ語", "ru": "ロシア語"}
LANG_ORDER = ["ja", "en", "de", "es", "fr", "it", "ko", "pt", "nl", "ru"]

# ベースID -> 言語違いのゲーム一覧(希望言語を先頭にした順)。
# ゲームID -> そのベースID。設定変更のたびに作り直す。
_variants = {}
_variant_of = {}


def build_variants():
    """言語違いのゲームをまとめ、設定した言語を先頭にした並びを作る"""
    _variants.clear()
    _variant_of.clear()
    want = settings.get("sfx_lang", "ja")
    groups = {}
    for g in db.games.values():
        if not game_has_sound(g):
            continue
        groups.setdefault(base_game_id(g), []).append(g)

    def pref(g):
        lang = g.get("language") or ""
        # 希望の言語が最優先。無ければ日本語→英語→グループ標準→残りは決まった順
        if lang == want:
            return (0, 0)
        if lang == "ja":
            return (1, 0)
        if lang == "en" or g.get("groupDefault"):
            return (2, 0)
        return (3, LANG_ORDER.index(lang) if lang in LANG_ORDER else 99)

    for bid, gs in groups.items():
        gs.sort(key=lambda g: (pref(g), g["id"]))
        _variants[bid] = gs
        for g in gs:
            _variant_of[g["id"]] = bid


def game_variants(g):
    """そのゲームの言語違い一覧(1つしか無ければ空リスト)"""
    vs = _variants.get(_variant_of.get(g["id"], ""), [])
    return vs if len(vs) > 1 else []


def lang_label(g):
    """言語名。既定の版(一覧に出ている版)には付けない"""
    vs = game_variants(g)
    if not vs or vs[0]["id"] == g["id"]:
        return ""
    return LANG_JA.get(g.get("language") or "", g.get("language") or "")


def sorted_games():
    """設定した言語の版を優先しつつ、シリーズ→名前順。カスタムは末尾"""
    by_play = settings.get("order_mode") == "play"

    def key(g):
        lang = g.get("language") or ""
        pref = 0 if lang == "ja" else (1 if g.get("groupDefault") or lang in ("", "en") else 2)
        # ミラクルスターズ(カスタム)はザ・ベスト+の後ろ
        # ミラクルスターズ(groove)はザ・ベスト+の後ろ。自作カスタムは末尾。
        series_order = {"tengoku": 1, "ds": 2, "fever": 3, "megamix": 4, "groove": 5, "other": 6, "side": 7}
        order = 8 if g.get("_custom") else series_order.get(g.get("series", ""), 9)
        second = order_index(g) if by_play else normalize(g.get("group") or g.get("name", ""))
        return (order, second, normalize(g.get("group") or g.get("name", "")), pref)
    games = sorted(db.games.values(), key=key)
    # 音の出ないゲーム(Visual Effects等の画面演出用)は除外し、
    # 言語違いの重複はベースIDでまとめる(続編や別版はID自体が違うので残る)。
    seen = set()
    out = []
    for g in games:
        if not game_has_sound(g):
            continue
        bid = base_game_id(g)
        if bid in seen:
            continue
        seen.add(bid)
        # 言語違いがあるときは、設定した言語の版を代表として出す
        vs = _variants.get(bid)
        out.append(vs[0] if vs else g)
    return out


def same_object_in(game, obj):
    """別の言語版のゲームから、objに当たるオブジェクトを探す。
    まずID(接尾辞)で、無ければ名前で対応づける。
    アイドルDSやケロケロダンスのように、言語ごとにキューのIDが違うゲームがあるため。
    名前で探すのは、その名前がどちらのゲームでも1つだけのときに限る(取り違え防止)。"""
    if game is None or obj is None:
        return None
    suffix = obj["_fullId"][len(obj["_game"]):]
    hit = db.objects.get(game["id"] + suffix)
    if hit is not None:
        return hit
    name = obj.get("name", "")
    if not name:
        return None
    src_game = db.games.get(obj["_game"])
    if src_game is None:
        return None
    if sum(1 for o in src_game["objects"] if o.get("name", "") == name) != 1:
        return None
    cands = [o for o in game["objects"] if o.get("name", "") == name]
    return cands[0] if len(cands) == 1 else None


def game_objects(game, include_cues=False):
    objs = [o for o in game["objects"] if o["type"] != "musicDistortEntity"]
    patterns = [o for o in objs if o["type"] != "cue"]
    if include_cues or not patterns:
        cues = [o for o in objs if o["type"] == "cue"]
        return patterns + cues
    return patterns


def obj_info(obj):
    return {"id": obj["_fullId"],
            "name": obj.get("name", "?"),
            "kind": KIND_JA.get(obj["type"], obj["type"]),
            "dur": round(default_duration(obj), 3)}


def entity_info(i, e):
    obj = db.resolve(e.datamodel)
    name = obj.get("name", e.datamodel) if obj else e.datamodel
    game = display_game_name(db.games[obj["_game"]]) if obj and obj["_game"] in db.games else ""
    return {"index": i, "beat": e.beat, "track": e.track + 1,
            "width": e.width, "name": name, "game": game, "semitone": e.semitone,
            "stop": bool(getattr(e, "stop_at_end", False)), "volume": e.volume}


def bshow(x):
    """読み上げ用に拍を小数3桁で表す(0.3333→0.333)"""
    return f"{round(float(x), 3):g}"


def snap_beat(x, grid=48):
    """拍を48分の1のマス目に合わせる。1/3(三連符)を足し引きしてもずれない"""
    return round(round(float(x) * grid) / grid, 4)


def find_free_track(beat, width):
    for track in range(remix.track_count):
        ok = True
        for e in remix.entities:
            if e.track == track and e.beat < beat + width and beat < e.beat + e.width:
                ok = False
                break
        if ok:
            return track
    return 0


def render_wav_bytes(remix_obj, from_beat, lead_sec=0.0):
    if remix_obj is remix:
        # 編集が変わっていなければ前回のミックスを使い回す(CPU・発熱対策)
        if render_cache["version"] != state_version[0] or render_cache["total"] is None:
            total, _ = audio.render(remix_obj, 0.0)
            render_cache["total"] = total
            render_cache["pad"] = audio._pad_sec
            render_cache["version"] = state_version[0]
        total = render_cache["total"]
        pad = render_cache.get("pad", 0.0)
        data = total[int((remix_obj.tempo.beats_to_seconds(from_beat) + pad) * SAMPLE_RATE):]
    else:
        total, start_sec = audio.render(remix_obj, from_beat)
        data = total[int(start_sec * SAMPLE_RATE):]
    if lead_sec > 0:
        # 書き出し用に先頭へ少し余白を足す(頭が詰まって聞こえるのを防ぐ)
        lead = np.zeros((int(lead_sec * SAMPLE_RATE), 2), dtype=np.float32)
        data = np.concatenate([lead, data])
    pcm = (np.clip(data, -1, 1) * 32767).astype(np.int16)
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return bio.getvalue()


# 試聴キャッシュはmacOSの作法どおり ~/Library/Caches に置く
# (消えても作り直せるデータなので、OSが容量不足のときに整理してくれる場所)
if sys.platform == "darwin":
    PREVIEW_DIR = os.path.expanduser("~/Library/Caches/RemixVoice/previews")
else:
    PREVIEW_DIR = os.path.expanduser("~/.rhre3/remixvoice_cache/previews")
os.makedirs(PREVIEW_DIR, exist_ok=True)
# 試聴キャッシュのディスク上限。超えたら古いものから消す(放っておくと際限なく増えるため)
PREVIEW_LIMIT_BYTES = 1024 * 1024 * 1024      # 1GB
PREVIEW_PRUNE_EVERY = 64 * 1024 * 1024         # これだけ書き足したら掃除する
preview_written = [0]                          # 前回の掃除からの書き込みバイト数
warm_queue = []          # 先読み対象のオブジェクトID
warm_event = threading.Event()


def preview_dir_size():
    """試聴キャッシュの合計バイト数とファイル数"""
    total = n = 0
    try:
        with os.scandir(PREVIEW_DIR) as it:
            for e in it:
                if e.name.endswith(".wav"):
                    try:
                        total += e.stat().st_size
                        n += 1
                    except OSError:
                        pass
    except OSError:
        pass
    return total, n


def prune_previews(limit=None, keep_ratio=0.7):
    """上限を超えていたら、最後に使った時刻が古いものから消す。消したバイト数を返す"""
    limit = PREVIEW_LIMIT_BYTES if limit is None else limit
    files = []
    total = 0
    try:
        with os.scandir(PREVIEW_DIR) as it:
            for e in it:
                if not e.name.endswith(".wav"):
                    continue
                try:
                    st = e.stat()
                except OSError:
                    continue
                files.append((st.st_mtime, st.st_size, e.path))
                total += st.st_size
    except OSError:
        return 0
    if total <= limit:
        return 0
    files.sort()                       # 古い順(使うたびに更新時刻を打ち直している)
    target = int(limit * keep_ratio)
    removed = 0
    for _mtime, size, path in files:
        if total <= target:
            break
        try:
            os.remove(path)
            total -= size
            removed += size
        except OSError:
            pass
    return removed


def human_size(n):
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f}GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.0f}MB"
    return f"{n / 1024:.0f}KB"


def _preview_key(obj_id, at_beat=0.0):
    import hashlib
    # 0.01刻みでキーを作ると、テンポを少し動かすたびに別ファイルが増えてしまうので整数に丸める
    bpm = float(round(remix.tempo.bpm_at(at_beat))) if remix else 120.0
    # カーソル位置(at_beat)が属する区間のスイングを試聴に使う
    sr, sd = 50, 1.0
    if remix and remix.tempo.changes:
        ch = remix.tempo.changes[0]
        for c in remix.tempo.changes:
            if c.beat <= at_beat + 1e-9:
                ch = c
        sr, sd = ch.swing_ratio, ch.swing_division
    fname = hashlib.md5(f"{obj_id}|{bpm}|sw{sr}_{sd}|v10|{int(audio.normalize)}".encode()).hexdigest() + ".wav"
    return fname, bpm, sr, sd


def preview_bytes(obj_id, at_beat=0.0):
    fname, bpm, sr, sd = _preview_key(obj_id, at_beat)
    memkey = (obj_id, bpm, sr, sd)
    if memkey in preview_cache:
        return preview_cache[memkey]
    fpath = os.path.join(PREVIEW_DIR, fname)
    if os.path.exists(fpath):
        with open(fpath, "rb") as f:
            data = f.read()
        try:
            os.utime(fpath, None)   # 最後に使った時刻を更新(古いものから消すため)
        except OSError:
            pass
        preview_cache[memkey] = data
        return data
    with preview_lock:  # 同時に大量生成しない(発熱対策)
        if memkey in preview_cache:
            return preview_cache[memkey]
        obj = db.resolve(obj_id)
        if obj is None:
            return None
        tmp = Remix(db)
        # 現在のリミックスのスイング設定を試聴にも反映する
        tmp.tempo.changes = [TempoChange(0.0, bpm, swing_ratio=sr, swing_division=sd)]
        tmp.add(obj, 0.0)
        total, _ = audio.render(tmp, 0.0)
        # 先頭マージンを外して拍0から試聴する(反応が遅く感じないように)
        total = total[int(audio._pad_sec * SAMPLE_RATE):]
        # 末尾の無音を切ってデータ量と生成コストを減らす
        nz = np.nonzero(np.abs(total).max(axis=1) > 1e-4)[0]
        if len(nz):
            total = total[: min(int(nz[-1] + 0.25 * SAMPLE_RATE), len(total))]
        pcm = (np.clip(total, -1, 1) * 32767).astype(np.int16)
        bio = io.BytesIO()
        with wave.open(bio, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(pcm.tobytes())
        data = bio.getvalue()
        try:
            with open(fpath, "wb") as f:
                f.write(data)
            preview_written[0] += len(data)
            if preview_written[0] >= PREVIEW_PRUNE_EVERY:
                preview_written[0] = 0
                freed = prune_previews()
                if freed:
                    print(f"試聴キャッシュが上限を超えたので古いものを{human_size(freed)}分消しました。")
        except OSError:
            pass
        if len(preview_cache) > 300:
            preview_cache.clear()
        preview_cache[memkey] = data
        return data


def request_warm(obj_ids, at_beat=0.0):
    """表示中の一覧を裏で先読み生成する(直列・低優先)"""
    warm_queue.clear()
    warm_queue.extend((oid, at_beat) for oid in obj_ids)
    warm_event.set()


def _warm_worker():
    import time
    while True:
        warm_event.wait()
        warm_event.clear()
        while warm_queue:
            obj_id, at_beat = warm_queue.pop(0)
            try:
                fname, bpm, sr, sd = _preview_key(obj_id, at_beat)
                if (obj_id, bpm, sr, sd) in preview_cache or os.path.exists(os.path.join(PREVIEW_DIR, fname)):
                    continue
                preview_bytes(obj_id, at_beat)
            except Exception:
                pass
            time.sleep(0.1)  # 発熱を抑えるため間隔を空ける


threading.Thread(target=_warm_worker, daemon=True, name="preview-warmer").start()


PAGE = r"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<title>RemixVoice - リズム天国リミックスエディタ</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body { font-family: -apple-system, sans-serif; max-width: 50em; margin: 1em auto; padding: 0 1em; font-size: 1.05em; }
section { border: 1px solid #999; border-radius: 8px; padding: 0.6em 1em; margin: 1em 0; }
#editor { border: 3px solid #06c; padding: 1em; border-radius: 8px; }
#editor:focus { outline: 4px solid #f90; }
input[type=number], input[type=text] { font-size: 1em; }
button { font-size: 1em; }
.row { margin: 0.4em 0; }
#srmsg { position: absolute; left: -9999px; }
</style>
</head>
<body>
<h1>RemixVoice</h1>
<p>リズム天国のリミックスを、キーボードと読み上げだけで作るエディタです。
編集エリアにフォーカスして矢印キーで操作します。Hキーでキー一覧を読み上げます。</p>
<div id="srmsg" role="status" aria-live="assertive"></div>
<p id="startupNotice" role="status"></p>

<section id="recoverSec" aria-labelledby="h-recover" hidden>
<h2 id="h-recover">前回の続き</h2>
<p id="recoverInfo"></p>
<p><button onclick="restoreAutosave()">前回の続きを復元する</button>
<button onclick="discardAutosave()">使わない(消す)</button></p>
<p>RemixVoiceは編集のたびに、20秒ごとに控えを取っています。復元すると、いま開いている内容は置き換わります。</p>
</section>

<div id="editor" tabindex="0" role="application"
     aria-label="リミックス編集エリア。上下矢印でパターン選択、左右でカーソル移動、エンターで配置、スペースで再生、Hでヘルプ。">
  <p id="editorState" aria-hidden="true">読み込み中...</p>
</div>

<section id="dbSetup" aria-labelledby="h-db" hidden>
<h2 id="h-db">効果音データベース</h2>
<p>RemixVoiceは効果音そのものを同梱していません。初回だけ、有志が更新している
効果音データベース(TheAlternateDoctor版。リズム天国ミラクルスターズを含みます)を
インターネットから取ってきます。</p>
<p>およそ250メガバイトあります。回線によっては10分以上かかります。
進み具合は読み上げでお知らせします。</p>
<p><button id="dbDownloadBtn" onclick="startDbDownload()">効果音データベースをダウンロード</button></p>
<p id="dbProgress" role="status" aria-live="polite"></p>
</section>

<nav aria-label="ページ内の見出し">
<h2 id="h-nav">この下の項目</h2>
<ol>
<li><a href="#h-find">音をさがす</a></li>
<li><a href="#h-timing">拍とテンポ</a></li>
<li><a href="#h-music">音楽ファイル</a></li>
<li><a href="#h-volume">効果音全体の音量</a></li>
<li><a href="#h-play">再生プレイヤー</a></li>
<li><a href="#h-file">保存と書き出し</a></li>
<li><a href="#h-pref">アプリの設定</a></li>
</ol>
</nav>

<section aria-labelledby="h-find">
<h2 id="h-find">音をさがす</h2>
<form onsubmit="doSearch(event)">
<label>検索することば <input type="text" id="q" size="20" placeholder="例: karate / カラテ家"></label>
<button type="submit">検索して編集エリアに反映</button>
<button type="button" onclick="clearSearch()">検索解除</button>
</form>
<p>日本語名でも英語名でも探せます。検索したあとは編集エリアの上下矢印で結果を選べます。</p>
<p><label><input type="checkbox" id="showCues" onchange="reloadObjects()"> 単音キューも表示する(通常はパターンのみ)</label></p>
<p><label><input type="checkbox" id="engNames" onchange="toggleNameLang()"> ゲーム名を英語で表示する</label></p>
<p><label><input type="checkbox" id="playOrder" onchange="toggleOrder()"> ゲームを登場順(解禁される順)に並べる</label></p>
<p><label for="sfxLang">効果音の言語(一覧に出す版。Lキーでゲームごとにも切り替えられます)</label>
<select id="sfxLang" onchange="setSfxLang()">
<option value="ja">日本語版</option>
<option value="en">英語版</option>
<option value="de">ドイツ語版</option>
<option value="es">スペイン語版</option>
<option value="fr">フランス語版</option>
<option value="it">イタリア語版</option>
<option value="ko">韓国語版</option>
</select></p>
</section>

<section aria-labelledby="h-timing">
<h2 id="h-timing">拍とテンポ</h2>
<p><label>スナップ(カーソル移動の単位、拍)
<select id="snap" aria-label="スナップ、カーソル移動の単位" onchange="ann('スナップを ' + this.selectedOptions[0].textContent + ' にしました')">
<option value="1">1拍(4分音符)</option>
<option value="0.5" selected>0.5拍(8分音符)</option>
<option value="0.3333333333">3分の1拍(三連符)</option>
<option value="0.25">0.25拍(16分音符)</option>
<option value="0.1666666667">6分の1拍(16分の三連符)</option>
</select></label></p>

<h3 id="h-tempo">テンポ</h3>
<form onsubmit="addTempo(event)">
<label>BPM <input type="number" id="bpm" value="120" step="0.1" style="width:5em"></label>
<label>拍 <input type="number" id="tempoBeat" value="0" step="0.25" style="width:5em"></label>
<label>変化にかける拍数(0で瞬時) <input type="number" id="tempoWidth" value="0" step="0.5" min="0" style="width:5em"></label>
<button type="submit">テンポを設定</button>
</form>
<p>「変化にかける拍数」に0より大きい数を入れると、その拍数をかけてだんだん速く(遅く)なります。</p>

<h3 id="h-swing">スイング(はねるリズム)</h3>
<p><label for="swingRatio">スイングの強さ</label>
<select id="swingRatio" aria-label="スイングの強さ" onchange="setSwing()">
<option value="50">なし(ストレート)</option>
<option value="60">弱いスイング</option>
<option value="67">シャッフル(三連)</option>
<option value="72">強いスイング</option>
<option value="75">付点</option>
</select></p>
<p><label for="swingDiv">はねる単位</label>
<select id="swingDiv" aria-label="はねる単位" onchange="setSwing()">
<option value="1.0">8分音符ではねる</option>
<option value="0.5">16分音符ではねる</option>
</select></p>
<p><label for="swingBeat">この拍から適用</label>
<input type="number" id="swingBeat" aria-label="スイングを適用する拍" value="0" step="0.25" style="width:5em">
<button type="button" onclick="setSwing()">この設定を適用</button>
<button type="button" onclick="clearSwing()">この拍からスイングをなしにする</button></p>
<p>途中でストレートに戻すには、戻したい拍を入れて「スイングをなしにする」を押してください。</p>

<h3 id="h-tempolist">テンポとスイングの一覧</h3>
<ol id="tempos" aria-label="テンポ変更一覧"></ol>
</section>

<section aria-labelledby="h-music">
<h2 id="h-music">音楽ファイル</h2>
<p><label>音楽ファイルを選択 <input type="file" id="musicFile" accept="audio/*" onchange="uploadMusic()"></label></p>
<p id="musicInfo">音楽: なし</p>

<h3 id="h-music-start">鳴り始める位置</h3>
<p>
<button type="button" onclick="musicTrim()">先頭の無音を自動カット</button>
<button type="button" onclick="musicUntrim()">無音カットを解除</button>
<button type="button" onclick="musicApplyBpm()">検出したテンポを開始テンポに設定</button>
</p>
<form onsubmit="setMusicStartBeat(event)">
<label for="musicStartBeat">音楽開始位置(拍)</label>
<input type="number" id="musicStartBeat" aria-label="音楽開始位置、拍" value="0" step="0.25" style="width:6em">
<button type="submit">拍で設定</button>
</form>
<form onsubmit="setMusicStart(event)">
<label for="musicStart">音楽開始位置(秒)</label>
<input type="number" id="musicStart" aria-label="音楽開始位置、秒" value="0" step="0.05" style="width:6em">
<button type="submit">秒で設定</button>
</form>
<p>拍でも秒でも指定できます。どちらで設定しても無音カットはそのまま効いたままです。</p>

<h3 id="h-music-vol">音楽ファイルの音量</h3>
<form onsubmit="addVolume(event)">
<label for="vol">音楽ファイルの音量(パーセント)</label>
<input type="number" id="vol" aria-label="音楽ファイルの音量、パーセント" value="100" min="0" max="200" style="width:5em">
<label for="volBeat">この拍から</label>
<input type="number" id="volBeat" aria-label="音楽の音量を変える拍" value="0" step="0.25" style="width:5em">
<button type="submit">音楽の音量変更を追加</button>
</form>
<p>(この欄は読み込んだ音楽ファイル専用です。効果音には効きません)</p>
<ol id="musicVolList" aria-label="音楽の音量変更一覧"></ol>
</section>

<section aria-labelledby="h-volume">
<h2 id="h-volume">効果音全体の音量</h2>
<p>置いたパターンや効果音の音量を、指定した拍から先まとめて変えます(サビだけ大きく、終わりに向けて小さく、など)。</p>
<form onsubmit="addSfxVolume(event)">
<label for="sfxVol">効果音の音量(パーセント)</label>
<input type="number" id="sfxVol" aria-label="効果音全体の音量、パーセント" value="100" min="0" max="200" style="width:5em">
<label for="sfxVolBeat">この拍から</label>
<input type="number" id="sfxVolBeat" aria-label="効果音の音量を変える拍" value="0" step="0.25" style="width:5em">
<button type="submit">効果音の音量変更を追加</button>
<button type="button" onclick="clearSfxVolume()">すべて取り消す</button>
</form>
<ol id="sfxVolList" aria-label="効果音の音量変更一覧"></ol>
</section>

<section aria-labelledby="h-play">
<h2 id="h-play">再生プレイヤー</h2>
<p>編集エリアでスペースキーを押すとカーソル位置から再生します。ここでは巻き戻しや一時停止ができます。</p>
<audio id="player" controls aria-label="リミックスプレイヤー"></audio>
<audio id="previewPlayer" aria-hidden="true"></audio>
</section>

<section aria-labelledby="h-file">
<h2 id="h-file">保存と書き出し</h2>
<p><label for="fileName">ファイル名(保存・書き出しに使う名前)</label>
<input type="text" id="fileName" class="wide" aria-label="ファイル名、保存と書き出しに使う名前" placeholder="例: マイリミックス"></p>
<p>
<button onclick="saveRemix()">保存(.rhre3をダウンロード)</button>
<button onclick="exportAudio()">音声書き出し(WAVをダウンロード)</button>
</p>
<p id="autosaveInfo">自動保存: まだです</p>

<h3 id="h-video">YouTube用の動画</h3>
<p><label for="videoTitle">動画のタイトル(空ならファイル名を使います)</label>
<input type="text" id="videoTitle" class="wide" aria-label="動画のタイトル、YouTube動画に表示する文字" placeholder="例: マイリミックス"></p>
<p><button onclick="exportVideo()">YouTube用の動画で書き出し(MP4をダウンロード)</button></p>
<p>YouTubeは音声だけでは投稿できないので、音に合わせて波形が動く動画を作ります。</p>

<h3 id="h-open">開く・新規</h3>
<p><label>リミックスファイルを開く(.rhre3 と RHREfreshの .rhref) <input type="file" id="openFile" accept=".rhre3,.rhref" onchange="openRemix()"></label></p>
<p><button onclick="newRemix()">新規リミックス(全部消去)</button></p>
</section>

<section aria-labelledby="h-pref">
<h2 id="h-pref">アプリの設定</h2>
<p><label><input type="checkbox" id="autoSel" onchange="toggleAutoSelect()"> カーソルを合わせたエンティティを自動で選択する</label></p>
<p><label><input type="checkbox" id="volNorm" onchange="toggleVolNorm()"> GBAのゲームの音量を上げる(GBAは音が小さめなので)</label></p>

<h3 id="h-cache">試聴キャッシュ</h3>
<p id="cacheInfo" aria-live="polite">試聴キャッシュ: 調べています</p>
<p>
<button onclick="showCacheInfo()">キャッシュの大きさを調べる</button>
<button onclick="clearCache()">試聴キャッシュを削除</button>
</p>
<p>試聴した音は次から早く鳴るようにディスクに残ります(上限1GB、超えたら古いものから自動で消えます)。</p>

<h3 id="h-dbupdate">効果音データベースの更新</h3>
<p>新しいゲームが追加されたときは、ここから最新版に更新できます
(取得元: TheAlternateDoctor版のRHRE効果音データベース)。</p>
<p><button onclick="startDbDownload()">効果音データベースを最新にする</button></p>
<p id="dbUpdateProgress" role="status" aria-live="polite"></p>

<h3 id="h-about">このアプリについて</h3>
<p id="aboutInfo">読み込み中...</p>
</section>

<script>
// ------------------------------------------------ 状態
let games = [];          // [{id, name, series}]
let gameIndex = 0;
let objects = [];        // 現在のゲームのパターン一覧 [{id, name, kind, dur}]
let objIndex = 0;
let cursorBeat = 0;
let entities = [];       // サーバーの一覧キャッシュ
let selEntity = -1;      // 選択中エンティティ(entities内index)
let autoSelect = true;   // カーソル位置のエンティティを自動選択するか
let searchMode = false;
let previewTimer = null;
let playing = false;
let stateVersion = 0;

const $ = id => document.getElementById(id);

// アプリとして起動しているときの生存連絡。画面を閉じるとこれが途切れ、サーバーが自分で終わる
setInterval(() => { fetch('/api/ping').catch(() => {}); }, 15000);
fetch('/api/ping').catch(() => {});
const snapVal = () => parseFloat($('snap').value);

function ann(text) {
  // VoiceOverに即時読み上げさせる(ユーザーのVoiceOver速度で読まれます)
  const el = $('srmsg');
  el.textContent = '';
  setTimeout(() => { el.textContent = text; }, 30);
  $('editorState').textContent = text;
}

async function apiJson(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) { ann('エラーが発生しました'); throw new Error(path); }
  return r.json();
}

// 拍は48分の1のマス目に合わせる(1/3を足しても0.999のようにずれない)
function fmt(n) { return Math.round(n * 48) / 48; }
function say3(n) { return Math.round(n * 1000) / 1000; }

// ------------------------------------------------ データ取得
async function loadGames() {
  const d = await apiJson('/api/games');
  games = d.games;
  // 言語を切り替えても元の名前に戻せるように、言語表記なしの名前を覚えておく
  games.forEach(g => { g.baseName = g.name; });
  document.getElementById('engNames').checked = (d.name_lang === 'en');
  document.getElementById('playOrder').checked = (d.order_mode === 'play');
  document.getElementById('volNorm').checked = (d.volume_normalize !== false);
  autoSelect = (d.auto_select !== false);
  document.getElementById('autoSel').checked = autoSelect;
  document.getElementById('sfxLang').value = d.sfx_lang || 'ja';
  // ファイルをダブルクリックして開いたときは、その名前を保存欄に入れておく
  if (d.opened_name && !$('fileName').value) $('fileName').value = d.opened_name;
  showAutosaveFound(d.autosave);
  await reloadObjects();
  await refreshRemix();
  apiJson('/api/cache_info').then(d => { $('cacheInfo').textContent = d.text; }).catch(() => {});
  apiJson('/api/about').then(d => {
    $('aboutInfo').textContent = d.text;
    // 効果音データベースがまだ無いときは、取得の案内を前に出す
    if (d.db_missing) {
      $('dbSetup').hidden = false;
      $('dbSetup').scrollIntoView();
      $('dbDownloadBtn').focus();
    }
    // 使ううえで知っておくべきことがあれば、画面の上のほうに出して読み上げる
    if (d.notes && d.notes.length) {
      $('startupNotice').textContent = 'お知らせ: ' + d.notes.join(' ');
    }
  }).catch(() => {});
}

async function reloadObjects() {
  if (searchMode) return;
  if (!(gameIndex >= 0 && gameIndex < games.length)) gameIndex = 0;
  const g = games[gameIndex];
  const d = await apiJson('/api/objects?game=' + encodeURIComponent(g.id) +
                          '&cues=' + ($('showCues').checked ? 1 : 0) + '&beat=' + cursorBeat);
  objects = d.objects;
  objIndex = Math.min(objIndex, objects.length - 1);
  if (objIndex < 0) objIndex = 0;
}

async function refreshRemix() {
  const d = await apiJson('/api/list');
  stateVersion = d.version || 0;
  if (document.getElementById('swingRatio')) {
    document.getElementById('swingRatio').value = String(d.swing_ratio || 50);
    document.getElementById('swingDiv').value = (d.swing_div === 0.5) ? '0.5' : '1.0';
  }
  entities = d.entities;
  if (d.autosave_ago !== undefined && $('autosaveInfo')) {
    $('autosaveInfo').textContent = (d.autosave_ago < 0) ? '自動保存: まだです'
      : ('自動保存: ' + (d.autosave_ago < 60 ? Math.round(d.autosave_ago) + '秒前'
                                             : Math.round(d.autosave_ago / 60) + '分前'));
  }
  $('musicInfo').textContent = '音楽: ' + d.music;
  const mkVolList = (elId, arr, delApi, label) => {
    const el = document.getElementById(elId);
    if (!el) return;
    el.innerHTML = '';
    (arr || []).forEach(v => {
      const li = document.createElement('li');
      li.textContent = `拍${v.beat}から ${v.volume}パーセント `;
      const b = document.createElement('button');
      b.textContent = '削除';
      b.setAttribute('aria-label', `削除: 拍${v.beat}の${label}音量変更`);
      b.onclick = async () => {
        const r = await apiJson(delApi + '?beat=' + v.beat);
        ann(r.message); await refreshRemix();
      };
      li.appendChild(b);
      el.appendChild(li);
    });
    if (!(arr || []).length) {
      const li = document.createElement('li');
      li.textContent = '(設定なし)';
      el.appendChild(li);
    }
  };
  mkVolList('sfxVolList', d.sfx_volumes, '/api/sfxvolume_delete', '効果音');
  mkVolList('musicVolList', d.music_volumes, '/api/volume_delete', '音楽');
  const ol = $('tempos');
  ol.innerHTML = '';
  d.tempos.forEach(t => {
    const li = document.createElement('li');
    li.textContent = `拍${t.beat}から BPM ${t.bpm}${t.width ? '、' + t.width + '拍かけて変化' : ''}${t.swing||''} `;
    const del = document.createElement('button');
    del.textContent = '削除';
    del.setAttribute('aria-label', `削除: 拍${t.beat}のテンポ変更`);
    del.onclick = async () => { ann((await apiJson('/api/tempo_delete?beat=' + t.beat)).message); await refreshRemix(); };
    li.appendChild(del);
    ol.appendChild(li);
  });
}

// ------------------------------------------------ 自動プレビュー
function schedulePreview() {
  clearTimeout(previewTimer);
  const obj = objects[objIndex];
  if (!obj) return;
  previewTimer = setTimeout(() => {
    const p = $('previewPlayer');
    p.src = '/api/preview_obj?id=' + encodeURIComponent(obj.id) + '&beat=' + cursorBeat + '&sv=' + stateVersion;
    p.play().catch(() => {});
  }, 250);
}

function stopPreview() {
  clearTimeout(previewTimer);
  const p = $('previewPlayer');
  p.pause();
}

// ------------------------------------------------ 読み上げ文
function speakObject() {
  const obj = objects[objIndex];
  if (!obj) { ann('パターンがありません'); return; }
  ann(`${objIndex + 1}。${obj.name}。${obj.kind}、長さ${obj.dur}拍`);
  schedulePreview();
}

function speakGame() {
  const g = games[gameIndex];
  ann(`ゲーム ${gameIndex + 1}、${games.length}中。${g.name}。${g.series}`);
}

// いま選んでいるパターンの言語版を切り替える。
// 基準はゲーム一覧のカーソルではなくパターン自身なので、検索結果の上でも正しく効く。
async function cycleLanguage(dir) {
  const cur = objects[objIndex];
  if (!cur) { ann('パターンが選ばれていません'); return; }
  const d = await apiJson('/api/object_langs?id=' + encodeURIComponent(cur.id));
  if (!d.langs || d.langs.length < 2) {
    ann('このゲームに他の言語版はありません。' + (d.gameName || ''));
    return;
  }
  const n = d.langs.length;
  // 同じ音がある言語版を優先して探す。どこにも無ければ隣の言語版へそのまま移る。
  let i = -1;
  for (let k = 1; k < n; k++) {
    const j = ((d.index + dir * k) % n + n) % n;
    if (d.langs[j].obj) { i = j; break; }
  }
  if (i < 0) i = ((d.index + dir) % n + n) % n;
  const target = d.langs[i];

  // 同じ音があり、検索中なら、検索結果を保ったまま1件だけ差し替える
  if (searchMode && target.obj) {
    objects[objIndex] = {id: target.obj, name: target.gameName + ' の ' + target.name,
                         kind: target.kind, dur: target.dur};
    ann(`${target.label}版。${i + 1}、${n}中。${target.gameName}。${target.name}`);
    schedulePreview();
    return;
  }

  // ゲーム一覧を目的の言語版に切り替える
  const leaving = searchMode ? '検索を解除しました。' : '';
  searchMode = false;
  const gi = games.findIndex(g => (g.langs || []).some(v => v.id === target.game));
  if (gi >= 0) gameIndex = gi;
  games[gameIndex] = Object.assign({}, games[gameIndex],
                                   {id: target.game, name: target.gameName});
  await reloadObjects();
  let note = '';
  if (target.obj) {
    const j = objects.findIndex(o => o.id === target.obj);
    if (j >= 0) objIndex = j;
  } else {
    // アイドルDSやだいスキRAPのように、言語ごとにキューの名前が違うゲーム
    note = '。この言語版に同じパターンはありません';
    if (objIndex >= objects.length) objIndex = objects.length - 1;
    if (objIndex < 0) objIndex = 0;
  }
  ann(`${leaving}${target.label}版。${i + 1}、${n}中。${target.gameName}${note}。`
      + ((objects[objIndex] || {}).name || ''));
  schedulePreview();
}

// 置いたエンティティの言語版を切り替える(コントロール+L)
async function cycleEntityLanguage(dir) {
  if (selEntity < 0 || selEntity >= entities.length) {
    ann('エンティティが選択されていません。カーソルをエンティティに合わせるか、角括弧キーで選択してください');
    return;
  }
  const e = entities[selEntity];
  const d = await apiJson(`/api/entity_lang?index=${e.index}&dir=${dir}`);
  await refreshRemix();
  ann(d.message);
}

// ------------------------------------------------ 効果音データベースの取得
let dbTimer = null;

async function startDbDownload() {
  const btn = $('dbDownloadBtn');
  if (btn) btn.disabled = true;
  const d = await apiJson('/api/db_setup');
  ann(d.message);
  clearInterval(dbTimer);
  let lastSaid = -1;
  dbTimer = setInterval(async () => {
    let p;
    try { p = await apiJson('/api/db_progress'); } catch (e) { return; }
    const text = p.message + (p.error ? '。' + p.error : '');
    ['dbProgress', 'dbUpdateProgress'].forEach(id => { if ($(id)) $(id).textContent = text; });
    // 読み上げが途切れないよう、10パーセント刻みで知らせる
    if (p.state === 'running' && Math.floor(p.percent / 10) > lastSaid) {
      lastSaid = Math.floor(p.percent / 10);
      ann(p.message);
    }
    if (p.state === 'done') {
      clearInterval(dbTimer);
      ann(p.message);
      if (btn) btn.disabled = false;
      setTimeout(() => location.reload(), 2500);
    } else if (p.state === 'error') {
      clearInterval(dbTimer);
      ann('ダウンロードに失敗しました。' + (p.error || '') + ' もう一度お試しください。');
      if (btn) btn.disabled = false;
    }
  }, 1500);
}

async function showCacheInfo() {
  const d = await apiJson('/api/cache_info');
  $('cacheInfo').textContent = d.text;
  ann(d.text);
}

async function clearCache() {
  const d = await apiJson('/api/cache_clear');
  preview_cache_bust = Date.now();
  await showCacheInfo();
  ann(d.message);
}

async function setSfxLang() {
  const lang = document.getElementById('sfxLang').value;
  const d = await apiJson('/api/sfx_lang?lang=' + lang);
  await loadGames();
  ann(d.message);
}

function speakEntity() {
  if (selEntity < 0 || selEntity >= entities.length) { ann('エンティティが選択されていません'); return; }
  const e = entities[selEntity];
  const pitch = e.semitone ? `、半音${e.semitone > 0 ? '+' : ''}${e.semitone}` : '';
  const stop = e.stop ? '、終わりで音を止める' : '';
  const vol = (e.volume !== undefined && e.volume !== 100) ? `、音量${e.volume}パーセント` : '';
  ann(`エンティティ${selEntity + 1}、${entities.length}中。拍${e.beat}、トラック${e.track}。${e.game} の ${e.name}、長さ${e.width}拍${pitch}${vol}${stop}`);
}

// ------------------------------------------------ カーソル位置のエンティティ
// カーソルが乗っているエンティティのindexを全部返す(トラックの小さい順)
function entitiesAtCursor() {
  const EPS = 1e-6;
  const hit = [];
  for (let i = 0; i < entities.length; i++) {
    const e = entities[i];
    const end = e.beat + Math.max(e.width || 0, 1 / 48);
    if (cursorBeat >= e.beat - EPS && cursorBeat < end - EPS) hit.push(i);
  }
  hit.sort((a, b) => (entities[a].track - entities[b].track) || (entities[a].beat - entities[b].beat));
  return hit;
}

// カーソルの読み上げ。自動選択がオンなら、乗っているエンティティを選んで一緒に読む
function annCursor(prefix) {
  const base = (prefix || '') + '拍' + say3(cursorBeat);
  if (!autoSelect) { ann(base); return; }
  const hit = entitiesAtCursor();
  if (!hit.length) {
    if (selEntity >= 0) selEntity = -1;
    ann(base);
    return;
  }
  // すでに選んでいるものがカーソル下にあるなら、それを保つ
  let pick = hit.indexOf(selEntity) >= 0 ? selEntity : hit[0];
  selEntity = pick;
  ann(base + '。' + entityBrief(pick) + (hit.length > 1 ? `、重なり${hit.length}個` : ''));
}

function entityBrief(i) {
  const e = entities[i];
  const mid = (cursorBeat > e.beat + 1e-6) ? 'の途中' : '';
  const pitch = e.semitone ? `、半音${e.semitone > 0 ? '+' : ''}${e.semitone}` : '';
  const vol = (e.volume !== undefined && e.volume !== 100) ? `、音量${e.volume}` : '';
  return `${e.name}${mid}、トラック${e.track}${pitch}${vol}`;
}

// 重なっているエンティティを切り替える(シフト+上下矢印)
function cycleAtCursor(dir) {
  const hit = entitiesAtCursor();
  if (!hit.length) { ann('カーソル位置にエンティティがありません'); return; }
  if (hit.length === 1) { selEntity = hit[0]; ann('重なりなし。' + entityBrief(hit[0])); return; }
  let at = hit.indexOf(selEntity);
  if (at < 0) at = 0; else at = (at + dir + hit.length) % hit.length;
  selEntity = hit[at];
  ann(`${at + 1}、${hit.length}中。` + entityBrief(selEntity));
}

// 読み上げずにカーソル位置へ選択を合わせ直す(削除や元に戻すのあと)
function syncSelectionToCursor() {
  if (!autoSelect) return;
  const hit = entitiesAtCursor();
  selEntity = hit.length ? (hit.indexOf(selEntity) >= 0 ? selEntity : hit[0]) : -1;
}

// 自動選択がオンのときは、角括弧で選ぶとカーソルもそのエンティティの頭へ移動する
function selectEntity(i) {
  selEntity = i;
  if (autoSelect && entities[i]) cursorBeat = fmt(entities[i].beat);
  speakEntity();
}

async function entVolume(delta) {
  if (selEntity < 0 || selEntity >= entities.length) { ann('エンティティが選択されていません。カーソルをエンティティに合わせるか、角括弧キーで選択してください'); return; }
  const e = entities[selEntity];
  const d = await apiJson('/api/entvolume?index=' + e.index + '&delta=' + delta);
  await refreshRemix();
  ann(d.message);
}

async function toggleStopAtEnd() {
  if (selEntity < 0 || selEntity >= entities.length) { ann('エンティティが選択されていません。カーソルをエンティティに合わせるか、角括弧キーで選択してください'); return; }
  const e = entities[selEntity];
  const d = await apiJson('/api/stopatend?index=' + e.index);
  await refreshRemix();
  ann(d.message);
}

async function pitchEntity(delta) {
  if (selEntity < 0 || selEntity >= entities.length) { ann('エンティティが選択されていません。カーソルをエンティティに合わせるか、角括弧キーで選択してください'); return; }
  const e = entities[selEntity];
  const d = await apiJson(`/api/pitch?index=${e.index}&delta=${delta}`);
  await refreshRemix();
  ann(d.message);
}

async function jumpSeries(dir) {
  searchMode = false;
  const cur = games[gameIndex].series;
  let i = gameIndex;
  for (let step = 0; step < games.length; step++) {
    i = (i + dir + games.length) % games.length;
    if (games[i].series !== cur) break;
  }
  if (dir < 0) {
    // 前のシリーズの先頭まで戻る
    const target = games[i].series;
    while (i > 0 && games[i - 1].series === target) i--;
  }
  gameIndex = i;
  objIndex = 0;
  await reloadObjects();
  const g = games[gameIndex];
  ann(`${g.series}。${g.name}`);
}

// ------------------------------------------------ 操作
async function placeCurrent() {
  const obj = objects[objIndex];
  if (!obj) { ann('パターンが選ばれていません'); return; }
  const d = await apiJson(`/api/place?id=${encodeURIComponent(obj.id)}&beat=${cursorBeat}`);
  await refreshRemix();
  selEntity = d.index;
  ann(d.message);
}

async function resizeEntity(dw) {
  if (selEntity < 0 || selEntity >= entities.length) { ann('エンティティが選択されていません。カーソルをエンティティに合わせるか、角括弧キーで選択してください'); return; }
  const e = entities[selEntity];
  const d = await apiJson(`/api/resize?index=${e.index}&dwidth=${dw}`);
  await refreshRemix();
  ann(d.message);
}

async function nudgeEntity(dbeat, dtrack) {
  if (selEntity < 0 || selEntity >= entities.length) { ann('エンティティが選択されていません。カーソルをエンティティに合わせるか、角括弧キーで選択してください'); return; }
  const e = entities[selEntity];
  const d = await apiJson(`/api/nudge?index=${e.index}&dbeat=${dbeat}&dtrack=${dtrack}`);
  await refreshRemix();
  selEntity = d.index;
  // 自動選択がオンなら、動かしたエンティティにカーソルも付いていく
  if (autoSelect && entities[d.index]) cursorBeat = fmt(entities[d.index].beat);
  ann(d.message);
}

async function deleteEntity() {
  if (selEntity < 0 || selEntity >= entities.length) { ann('エンティティが選択されていません'); return; }
  const e = entities[selEntity];
  const d = await apiJson('/api/delete?index=' + e.index);
  await refreshRemix();
  selEntity = Math.min(selEntity, entities.length - 1);
  syncSelectionToCursor();
  ann(d.message);
}

async function playFromCursor() {
  if (playing) { stopPlayback(); return; }
  ann('ミックス中。お待ちください');
  const player = $('player');
  player.src = '/api/render?from=' + cursorBeat + '&t=' + Date.now();
  try { await player.play(); playing = true; ann('再生中。スペースで停止'); }
  catch (e) { ann('再生できませんでした'); }
  player.onended = () => { playing = false; };
}

function stopPlayback() {
  const player = $('player');
  player.pause(); player.currentTime = 0;
  playing = false;
  ann('停止。カーソルは拍' + say3(cursorBeat));
}

async function undo() { const d = await apiJson('/api/undo'); await refreshRemix(); if (selEntity >= entities.length) selEntity = entities.length - 1; syncSelectionToCursor(); ann(d.message); }
async function redo() { const d = await apiJson('/api/redo'); await refreshRemix(); if (selEntity >= entities.length) selEntity = entities.length - 1; syncSelectionToCursor(); ann(d.message); }

function speakStatus() {
  apiJson('/api/status').then(d => ann(d.message + `。カーソルは拍${say3(cursorBeat)}`));
}

const HELP = 'キー一覧。上下矢印、パターンを選択して自動試聴。シフトと左右矢印、ゲームを切り替え。' +
  'ページアップとページダウン、シリーズごとにジャンプ。' +
  'Lキー、これから置くパターンの言語版を切り替え。日本語・英語・ドイツ語・スペイン語・' +
  'フランス語・イタリア語・韓国語の音が使えます。シフトとLで前の言語へ。' +
  'コントロールとL、すでに置いた選択中エンティティの言語版を切り替え。' +
  'コントロールとシフトとLで前の言語へ。拍や長さ、音量、音程はそのままです。' +
  '左右矢印、カーソルを移動。コントロールと左右矢印、4拍ずつ移動。エンター、カーソル位置に配置。' +
  'カーソルを合わせたエンティティは自動で選択され、名前とトラックを読み上げます。' +
  '同じ拍に重なっているときは、シフトと上下矢印で切り替えられます。' +
  'スペース、カーソルから再生と停止。角括弧の開くと閉じる、置いたエンティティを順に選択。' +
  'カンマとピリオド、選択エンティティを左右に移動。シフトとカンマ、ピリオドでトラックを変更。' +
  'コントロールとカンマ、ピリオドで長さを変更。ホッピングロードの間隔やキープザビートの繰り返し回数はこれで調整します。' +
  'プラスとマイナス、選択エンティティの音程を半音ずつ変更。' +
  'Vキーで選択エンティティの音量を下げ、シフトとVで上げます。' +
  'Sキー、選択エンティティの音を終わりで止めるかどうかを切り替え(声が重なるときに使います)。' +
  'デリートまたはX、選択エンティティを削除。Z、元に戻す。Y、やり直す。P、いま選んでいるパターンをもう一度試聴。' +
  'G、選択エンティティの情報。I、リミックスの状態。B、カーソルを拍0へ。E、カーソルを最後のエンティティの終わりへ。' +
  '数字の入力や音楽の読み込みは、タブキーで下のフォームに移動して行ってください。';

// ------------------------------------------------ キーハンドラ
$('editor').addEventListener('keydown', async ev => {
  const k = ev.key;
  const shift = ev.shiftKey, ctrl = ev.ctrlKey || ev.metaKey;
  const snap = snapVal();
  const handled = () => { ev.preventDefault(); ev.stopPropagation(); };

  if (k === 'ArrowDown' && !shift) { handled(); objIndex = Math.min(objIndex + 1, objects.length - 1); speakObject(); }
  else if (k === 'ArrowUp' && !shift) { handled(); objIndex = Math.max(objIndex - 1, 0); speakObject(); }
  else if (k === 'ArrowRight' && shift) { handled(); searchMode = false; gameIndex = (gameIndex + 1) % games.length; objIndex = 0; await reloadObjects(); speakGame(); }
  else if (k === 'ArrowLeft' && shift) { handled(); searchMode = false; gameIndex = (gameIndex - 1 + games.length) % games.length; objIndex = 0; await reloadObjects(); speakGame(); }
  else if (k === 'ArrowRight') { handled(); cursorBeat = fmt(cursorBeat + (ctrl ? 4 : snap)); annCursor(); }
  else if (k === 'ArrowLeft') { handled(); cursorBeat = fmt(Math.max(0, cursorBeat - (ctrl ? 4 : snap))); annCursor(); }
  else if (k === 'ArrowDown' && shift) { handled(); cycleAtCursor(1); }
  else if (k === 'ArrowUp' && shift) { handled(); cycleAtCursor(-1); }
  else if (k === 'Enter') { handled(); stopPreview(); await placeCurrent(); }
  else if (k === ' ') { handled(); stopPreview(); await playFromCursor(); }
  else if (k === '[') { handled(); if (!entities.length) { ann('エンティティがありません'); } else { selectEntity(selEntity <= 0 ? entities.length - 1 : selEntity - 1); } }
  else if (k === ']') { handled(); if (!entities.length) { ann('エンティティがありません'); } else { selectEntity((selEntity + 1) % entities.length); } }
  else if (k === ',' && ctrl) { handled(); await resizeEntity(-snap); }
  else if (k === '.' && ctrl) { handled(); await resizeEntity(snap); }
  else if (k === ',' && !shift) { handled(); await nudgeEntity(-snap, 0); }
  else if (k === '.' && !shift) { handled(); await nudgeEntity(snap, 0); }
  else if ((k === '<') || (k === ',' && shift)) { handled(); await nudgeEntity(0, 1); }
  else if ((k === '>') || (k === '.' && shift)) { handled(); await nudgeEntity(0, -1); }
  else if (k === '+' || k === '=') { handled(); await pitchEntity(1); }
  else if (k === '-' || k === '_') { handled(); await pitchEntity(-1); }
  else if (k.toLowerCase() === 'v' && !ctrl) { handled(); await entVolume(shift ? 10 : -10); }
  else if (k.toLowerCase() === 's' && !ctrl && !shift) { handled(); await toggleStopAtEnd(); }
  else if (k === 'PageDown') { handled(); await jumpSeries(1); }
  else if (k === 'PageUp') { handled(); await jumpSeries(-1); }
  else if (k === 'Delete' || k === 'Backspace' || k.toLowerCase() === 'x') { handled(); await deleteEntity(); }
  else if (k.toLowerCase() === 'z') { handled(); await undo(); }
  else if (k.toLowerCase() === 'y') { handled(); await redo(); }
  else if (k.toLowerCase() === 'l' && ctrl) { handled(); await cycleEntityLanguage(shift ? -1 : 1); }
  else if (k.toLowerCase() === 'l') { handled(); await cycleLanguage(shift ? -1 : 1); }
  else if (k.toLowerCase() === 'p') { handled(); speakObject(); }
  else if (k.toLowerCase() === 'g') { handled(); speakEntity(); }
  else if (k.toLowerCase() === 'i') { handled(); speakStatus(); }
  else if (k.toLowerCase() === 'h' || k === '?') { handled(); ann(HELP); }
  else if (k.toLowerCase() === 'b') { handled(); cursorBeat = 0; annCursor(); }
  else if (k.toLowerCase() === 'e') { handled(); apiJson('/api/status').then(d => { cursorBeat = d.end; annCursor('最後。'); }); }
});

$('editor').addEventListener('focus', () => {
  ann('編集エリア。上下矢印でパターン選択、Hでキー一覧。現在のゲームは ' + (games[gameIndex] ? games[gameIndex].name : '読み込み中'));
});

// ------------------------------------------------ フォーム類
async function toggleAutoSelect() {
  autoSelect = document.getElementById('autoSel').checked;
  const d = await apiJson('/api/auto_select?on=' + (autoSelect ? 1 : 0));
  if (autoSelect) syncSelectionToCursor();
  ann(d.message);
}

async function toggleVolNorm() {
  const on = document.getElementById('volNorm').checked ? 1 : 0;
  const d = await apiJson('/api/volume_norm?on=' + on);
  preview_cache_bust = Date.now();
  await loadGames();
  ann(d.message);
}

async function toggleOrder() {
  const mode = document.getElementById('playOrder').checked ? 'play' : 'name';
  const d = await apiJson('/api/order_mode?mode=' + mode);
  await loadGames();
  ann(d.message);
}

async function toggleNameLang() {
  const lang = document.getElementById('engNames').checked ? 'en' : 'ja';
  const d = await apiJson('/api/name_lang?lang=' + lang);
  await loadGames();
  ann(d.message);
}

async function doSearch(ev) {
  ev.preventDefault();
  const q = $('q').value.trim();
  if (!q) { ann('検索することばを入力してください'); return; }
  const d = await apiJson('/api/search_objects?q=' + encodeURIComponent(q) +
                          '&cues=' + ($('showCues').checked ? 1 : 0));
  if (!d.objects.length) { ann('見つかりませんでした'); return; }
  objects = d.objects;
  objIndex = 0;
  searchMode = true;
  ann(`${objects.length}件見つかりました。編集エリアで上下矢印で選べます。`);
  $('editor').focus();
  speakObject();
}

async function clearSearch() {
  searchMode = false;
  await reloadObjects();
  ann('検索を解除しました。ゲーム: ' + games[gameIndex].name);
}

async function clearSwing() {
  document.getElementById('swingRatio').value = '50';
  await setSwing();
}

async function setSwing() {
  const ratio = document.getElementById('swingRatio').value;
  const div = document.getElementById('swingDiv').value;
  const beat = document.getElementById('swingBeat').value || 0;
  const d = await apiJson('/api/swing?ratio=' + ratio + '&div=' + div + '&beat=' + beat);
  ann(d.message); await refreshRemix();
}

async function addTempo(ev) {
  ev.preventDefault();
  const d = await apiJson(`/api/tempo?bpm=${$('bpm').value}&beat=${$('tempoBeat').value}&width=${($('tempoWidth')||{}).value||0}`);
  ann(d.message); await refreshRemix();
}

async function uploadMusic() {
  const f = $('musicFile').files[0];
  if (!f) return;
  ann('音楽を読み込み中...');
  const r = await fetch('/api/music?name=' + encodeURIComponent(f.name), {method: 'POST', body: await f.arrayBuffer()});
  ann((await r.json()).message); await refreshRemix();
}

async function musicTrim() { ann((await apiJson('/api/music_trim')).message); await refreshRemix(); }
async function musicUntrim() { ann((await apiJson('/api/music_untrim')).message); await refreshRemix(); }
async function setMusicStartBeat(ev) {
  ev.preventDefault();
  const d = await apiJson('/api/music_start?beat=' + $('musicStartBeat').value);
  ann(d.message); await refreshRemix();
}
async function musicApplyBpm() { ann((await apiJson('/api/music_apply_bpm')).message); await refreshRemix(); }

async function setMusicStart(ev) {
  ev.preventDefault();
  const d = await apiJson('/api/music_start?sec=' + $('musicStart').value);
  ann(d.message); await refreshRemix();
}

async function addSfxVolume(ev) {
  ev.preventDefault();
  const d = await apiJson(`/api/sfxvolume?vol=${$('sfxVol').value}&beat=${$('sfxVolBeat').value}`);
  ann(d.message); await refreshRemix();
}

async function clearSfxVolume() {
  const d = await apiJson('/api/sfxvolume_clear');
  ann(d.message); await refreshRemix();
}

async function addVolume(ev) {
  ev.preventDefault();
  const d = await apiJson(`/api/volume?vol=${$('vol').value}&beat=${$('volBeat').value}`);
  ann(d.message); await refreshRemix();
}

function fileNameParam() {
  const v = (document.getElementById('fileName') || {}).value || '';
  return '&name=' + encodeURIComponent(v);
}
function saveRemix() {
  location.href = '/api/save?t=' + Date.now() + fileNameParam();
  const n = (document.getElementById('fileName')||{}).value || 'remix';
  ann(n + '.rhre3 をダウンロードしました');
}
function exportAudio() {
  const n = (document.getElementById('fileName')||{}).value || 'remix';
  ann(n + '.wav を書き出し中。お待ちください');
  location.href = '/api/export?t=' + Date.now() + fileNameParam();
}
function exportVideo() {
  const fname = (document.getElementById('fileName')||{}).value || '';
  const title = ((document.getElementById('videoTitle')||{}).value || '') || fname;
  ann((fname || 'remix') + '.mp4 を作成中です。音の長さによっては少し時間がかかります...');
  location.href = '/api/export_video?title=' + encodeURIComponent(title) + '&t=' + Date.now() + fileNameParam();
}

async function openRemix() {
  const f = $('openFile').files[0];
  if (!f) return;
  const r = await fetch('/api/open?name=' + encodeURIComponent(f.name), {method: 'POST', body: await f.arrayBuffer()});
  ann((await r.json()).message); await refreshRemix();
}

function showAutosaveFound(a) {
  if (!a) return;
  const t = '前回の続きが残っています。' + a.when + '、エンティティ' + a.entities + '個'
          + (a.name ? '、ファイル名' + a.name : '') + '。復元しますか。'
          + 'このページの上のほうにある「前回の続きを復元する」ボタンで戻せます。';
  $('recoverInfo').textContent = t;
  $('recoverSec').hidden = false;
  setTimeout(() => ann(t), 1200);
}

async function restoreAutosave() {
  if (!confirm('前回の続きを復元します。いま開いている内容は置き換わります。よろしいですか?')) return;
  ann((await apiJson('/api/autosave_restore')).message);
  $('recoverSec').hidden = true;
  await refreshRemix();
}

async function discardAutosave() {
  if (!confirm('前回の続きの控えを消します。よろしいですか?')) return;
  ann((await apiJson('/api/autosave_discard')).message);
  $('recoverSec').hidden = true;
}

async function newRemix() {
  if (!confirm('リミックスを全部消去します。よろしいですか?')) return;
  ann((await apiJson('/api/new')).message); await refreshRemix();
}

loadGames().then(() => { ann('準備完了。' + games.length + 'ゲーム。編集エリアにフォーカスして操作してください。'); });
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj):
        self._send(200, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _read_body(self):
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(parsed.query))
        path = parsed.path
        try:
            # 音声系はロック外で(重い処理、preview_cacheはアトミックでなくてもよい)
            if path == "/api/preview_obj":
                data = preview_bytes(q.get("id", ""), float(q.get("beat", 0)))
                if data is None:
                    self._send(404, b"not found", "text/plain")
                else:
                    self._send(200, data, "audio/wav", {"Cache-Control": "max-age=600"})
                return
            if path == "/api/render":
                with lock:
                    data = render_wav_bytes(remix, float(q.get("from", 0)))
                self._send(200, data, "audio/wav")
                return
            if path == "/api/export":
                with lock:
                    data = render_wav_bytes(remix, 0.0, lead_sec=0.5)
                fn = safe_filename(urllib.parse.unquote(q.get("name", "")), "remix", "wav")
                self._send(200, data, "audio/wav",
                           {"Content-Disposition": "attachment; filename=\"remix.wav\"; filename*=UTF-8''"
                                                  + urllib.parse.quote(fn)})
                return
            if path == "/api/export_video":
                import tempfile, urllib.parse as _up
                title = _up.unquote(q.get("title", ""))
                out = tempfile.mktemp(suffix=".mp4")
                with lock:
                    audio.export_video(remix, out, title=title)
                with open(out, "rb") as f:
                    data = f.read()
                os.unlink(out)
                fn = safe_filename(urllib.parse.unquote(q.get("name", "")) or title, "remix", "mp4")
                self._send(200, data, "video/mp4",
                           {"Content-Disposition": "attachment; filename=\"remix.mp4\"; filename*=UTF-8''"
                                                  + urllib.parse.quote(fn)})
                return

            with lock:
                self._handle_get(path, q)
        except BrokenPipeError:
            pass
        except Exception as ex:
            try:
                self._send(500, json.dumps({"message": "エラー: " + str(ex)}, ensure_ascii=False).encode("utf-8"))
            except Exception:
                pass

    def _handle_get(self, path, q):
        global remix
        if path == "/":
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")

        elif path == "/api/games":
            self._json({"autosave": autosave["found"],
                        "opened_name": (os.path.splitext(os.path.basename(remix.file_path))[0]
                                        if getattr(remix, "file_path", None) else ""),
                        "name_lang": settings.get("name_lang", "ja"),
                        "order_mode": settings.get("order_mode", "name"),
                        "volume_normalize": settings.get("volume_normalize", True),
                        "auto_select": settings.get("auto_select", True),
                        "sfx_lang": settings.get("sfx_lang", "ja"),
                        "games": [
                {"id": g["id"],
                 "name": display_game_name(g),
                 "series": "自作カスタム" if g.get("_custom") else SERIES_JA.get(g.get("series", ""), ""),
                 "langs": [{"id": v["id"],
                            "label": LANG_JA.get(v.get("language") or "", v.get("language") or "?")}
                           for v in game_variants(g)]}
                for g in sorted_games()]})

        elif path == "/api/objects":
            game = db.games.get(q.get("game", ""))
            if game is None:
                self._json({"objects": []})
                return
            objs = game_objects(game, include_cues=q.get("cues") == "1")
            request_warm([o["_fullId"] for o in objs], float(q.get("beat", 0)))
            self._json({"objects": [obj_info(o) for o in objs]})

        elif path == "/api/search_objects":
            include_cues = q.get("cues") == "1"
            found = db.search(q.get("q", ""), limit=100)
            if not include_cues:
                pats = [o for o in found if o["type"] != "cue"]
                found = pats if pats else found
            out = []
            for o in found[:50]:
                info = obj_info(o)
                info["name"] = display_game_name(db.games.get(o["_game"], {"id": o["_game"]})) + " の " + info["name"]
                out.append(info)
            request_warm([o["_fullId"] for o in found[:50]], float(q.get("beat", 0)))
            self._json({"objects": out})

        elif path == "/api/place":
            obj = db.resolve(q.get("id", ""))
            if obj is None:
                self._json({"message": "パターンが見つかりません", "index": -1})
                return
            beat = snap_beat(q.get("beat", 0))
            width = default_duration(obj)
            track = find_free_track(beat, width)
            push_undo()
            e = remix.add(obj, beat, track)
            idx = remix.entities.index(e)
            self._json({"message": f'配置。{obj.get("name", "?")}、拍{bshow(beat)}、トラック{track + 1}',
                        "index": idx})

        elif path == "/api/nudge":
            i = int(q.get("index", -1))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": "その番号はありません", "index": -1})
                return
            e = remix.entities[i]
            push_undo()
            e.beat = max(0.0, snap_beat(e.beat + float(q.get("dbeat", 0))))
            e.track = max(0, min(e.track + int(q.get("dtrack", 0)), remix.track_count - 1))
            remix.entities.sort(key=lambda x: (x.beat, x.track))
            remix.dirty = True
            self._json({"message": f"拍{bshow(e.beat)}、トラック{e.track + 1}",
                        "index": remix.entities.index(e)})

        elif path == "/api/list":
            self._json({
                "entities": [entity_info(i, e) for i, e in enumerate(remix.entities)],
                "tempos": [{"beat": t.beat, "bpm": t.bpm, "swing": swing_label(t),
                            "width": t.width} for t in remix.tempo.changes],
                "music": (remix.music_name or "なし") + f"(開始位置{remix.music_start_sec:g}秒 = 拍{beat_of(remix.music_start_sec):g}"
                         + (f"、無音カット{remix.music_trim_sec:.2f}秒" if getattr(remix, "music_trim_sec", 0) > 0 else "") + ")",
                "sfx_volumes": sorted(getattr(remix, "sfx_volumes", []), key=lambda v: v.get("beat", 0)),
                "music_volumes": sorted(remix.music_volumes, key=lambda v: v.get("beat", 0)),
                "swing_ratio": remix.tempo.changes[0].swing_ratio if remix.tempo.changes else 50,
                "swing_div": remix.tempo.changes[0].swing_division if remix.tempo.changes else 1.0,
                "version": state_version[0],
                "autosave_ago": (time.time() - autosave["time"]) if autosave["time"] else -1,
            })

        elif path == "/api/resize":
            i = int(q.get("index", -1))
            dw = float(q.get("dwidth", 0))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": "エンティティが選択されていません", "index": -1})
                return
            e = remix.entities[i]
            obj = db.resolve(e.datamodel)
            if not is_stretchable(obj):
                self._json({"message": "このエンティティは伸縮できません", "index": i})
                return
            push_undo()
            e.width = max(0.125, snap_beat(e.width + dw))
            remix.dirty = True
            if obj["type"] == "equidistant":
                msg = f"間隔{bshow(e.width)}拍"
            else:
                msg = f"長さ{bshow(e.width)}拍"
            self._json({"message": msg, "index": i})

        elif path == "/api/entvolume":
            i = int(q.get("index", -1))
            delta = int(float(q.get("delta", 0)))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": "エンティティが選択されていません", "index": -1})
                return
            e = remix.entities[i]
            push_undo()
            e.volume = max(0, min(200, e.volume + delta))
            remix.dirty = True
            self._json({"message": f"音量{e.volume}パーセント", "index": i})

        elif path == "/api/stopatend":
            i = int(q.get("index", -1))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": "エンティティが選択されていません", "index": -1})
                return
            e = remix.entities[i]
            push_undo()
            e.stop_at_end = not getattr(e, "stop_at_end", False)
            remix.dirty = True
            self._json({"message": ("終わりで音を止めます" if e.stop_at_end
                                    else "終わりで音を止めません(最後まで鳴らす)"), "index": i})

        elif path == "/api/entity_lang":
            # 置いたエンティティの言語版を差し替える(拍・長さ・音量・音程はそのまま)
            i = int(q.get("index", -1))
            dr = 1 if int(q.get("dir", 1)) >= 0 else -1
            if not (0 <= i < len(remix.entities)):
                self._json({"message": "エンティティが選択されていません", "index": -1})
                return
            e = remix.entities[i]
            obj = db.resolve(e.datamodel)
            game = db.games.get(obj["_game"]) if obj else None
            vs = game_variants(game) if game else []
            if obj is None or len(vs) < 2:
                self._json({"message": "このエンティティに他の言語版はありません。"
                            + (display_game_name(game) if game else ""), "index": i})
                return
            at = next((k for k, v in enumerate(vs) if v["id"] == obj["_game"]), 0)
            target = None
            for _ in range(len(vs) - 1):   # 一周して自分自身に戻らないようにする
                at = (at + dr) % len(vs)
                cand = same_object_in(vs[at], obj)
                if cand is not None:
                    target = (vs[at], cand)
                    break
            if target is None:
                self._json({"message": "他の言語版に同じキューがありません。"
                            "このゲームは言語ごとにキューの名前が違います("
                            + display_game_name(game) + ")。"
                            "Lキーでその言語版の一覧を開いて選び直してください", "index": i})
                return
            v, cand = target
            push_undo()
            e.datamodel = cand["_fullId"]
            remix.dirty = True
            label = LANG_JA.get(v.get("language") or "", v.get("language") or "?")
            self._json({"message": f"{label}版にしました。{at + 1}、{len(vs)}中。"
                        + f"{display_game_name(v)} の {cand.get('name', '')}", "index": i})

        elif path == "/api/pitch":
            i = int(q.get("index", -1))
            delta = int(q.get("delta", 0))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": "エンティティが選択されていません", "index": -1})
                return
            e = remix.entities[i]
            obj = db.resolve(e.datamodel)
            if not can_repitch(obj):
                self._json({"message": "このキューは音程を変更できません", "index": i})
                return
            push_undo()
            e.semitone = max(-24, min(24, e.semitone + delta))
            remix.dirty = True
            self._json({"message": f"半音{e.semitone:+d}、{note_name(obj, e.semitone)}", "index": i})

        elif path == "/api/delete":
            i = int(q.get("index", -1))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": "その番号はありません"})
                return
            push_undo()
            e = remix.entities.pop(i)
            remix.dirty = True
            obj = db.resolve(e.datamodel)
            self._json({"message": f'削除。{obj.get("name", "?") if obj else "エンティティ"}'})

        elif path == "/api/undo":
            if not undo_stack:
                self._json({"message": "これ以上戻れません"})
                return
            redo_stack.append(snapshot())
            restore(undo_stack.pop())
            bump_version()
            self._json({"message": f"元に戻しました。エンティティ{len(remix.entities)}個"})

        elif path == "/api/redo":
            if not redo_stack:
                self._json({"message": "やり直すものがありません"})
                return
            undo_stack.append(snapshot())
            restore(redo_stack.pop())
            bump_version()
            self._json({"message": f"やり直しました。エンティティ{len(remix.entities)}個"})

        elif path == "/api/status":
            end = remix.end_beat()
            sec = remix.tempo.beats_to_seconds(end)
            svs = sorted(getattr(remix, "sfx_volumes", []), key=lambda v: v.get("beat", 0))
            mvs = sorted(remix.music_volumes, key=lambda v: v.get("beat", 0))
            vol_msg = ""
            if svs:
                vol_msg += "。効果音の音量変更: " + "、".join(
                    f"拍{v['beat']:g}から{v['volume']}パーセント" for v in svs)
            if mvs:
                vol_msg += "。音楽の音量変更: " + "、".join(
                    f"拍{v['beat']:g}から{v.get('volume', 100)}パーセント" for v in mvs)
            msg = (f"エンティティ{len(remix.entities)}個。長さ{end:g}拍、約{sec:.1f}秒。"
                   f"開始テンポ{remix.tempo.changes[0].bpm:g}。"
                   f'音楽は{remix.music_name or "なし"}' + vol_msg)
            self._json({"message": msg, "end": end})

        elif path == "/api/swing":
            ratio = max(50, min(99, int(float(q.get("ratio", 50)))))
            div = float(q.get("div", 1.0))
            div = div if div in (1.0, 0.5) else 1.0
            beat = float(q.get("beat", 0))
            push_undo()
            # 指定した拍にスイングの切り替え点(テンポ変更)を作る/更新する。テンポ自体は変えない。
            target = None
            for t in remix.tempo.changes:
                if abs(t.beat - beat) < 1e-6:
                    target = t
                    break
            if target is None:
                target = TempoChange(beat, remix.tempo.bpm_at(beat))
                remix.tempo.changes.append(target)
            target.swing_ratio = ratio
            target.swing_division = div
            remix.tempo.sort()
            remix.dirty = True
            names = {50: "なし(ストレート)", 60: "弱いスイング", 67: "シャッフル(三連)",
                     72: "強いスイング", 75: "付点"}
            nm = names.get(ratio, f"{ratio}%")
            unit = "8分音符" if div >= 1.0 else "16分音符"
            self._json({"message": f"拍{beat:g}から{nm}、{unit}単位にしました"})

        elif path == "/api/tempo":
            bpm = float(q.get("bpm", 120))
            beat = float(q.get("beat", 0))
            width = max(0.0, float(q.get("width", 0)))
            push_undo()
            for t in remix.tempo.changes:
                if abs(t.beat - beat) < 1e-6:
                    t.bpm = bpm
                    t.width = width
                    break
            else:
                remix.tempo.changes.append(TempoChange(beat, bpm, width))
            remix.tempo.sort()
            remix.dirty = True
            preview_cache.clear()
            if width > 0:
                self._json({"message": f"拍{beat:g}から{width:g}拍かけてテンポ{bpm:g}に変化させます"})
            else:
                self._json({"message": f"拍{beat:g}からテンポ{bpm:g}にしました"})

        elif path == "/api/tempo_delete":
            beat = float(q.get("beat", -1))
            if len(remix.tempo.changes) <= 1:
                self._json({"message": "最後のテンポは削除できません"})
                return
            push_undo()
            remix.tempo.changes = [t for t in remix.tempo.changes if abs(t.beat - beat) > 1e-6]
            remix.tempo.sort()
            remix.dirty = True
            self._json({"message": f"拍{beat:g}のテンポ変更を削除しました"})

        elif path == "/api/music_trim":
            if remix.music_bytes is None:
                self._json({"message": "音楽が読み込まれていません"})
                return
            silence = music_analysis.get("silence", 0.0)
            if silence < 0.05:
                self._json({"message": "先頭の無音はほぼありません"})
                return
            remix.music_trim_sec = silence
            remix.dirty = True
            bump_version()
            self._json({"message": f"先頭の無音{silence:.2f}秒をカットしました。"
                                   f"開始位置(拍{beat_of(remix.music_start_sec):g})はそのままです"})

        elif path == "/api/music_untrim":
            remix.music_trim_sec = 0.0
            remix.dirty = True
            bump_version()
            self._json({"message": "無音カットを解除しました。音楽ファイルの先頭から鳴ります"})

        elif path == "/api/music_apply_bpm":
            bpm = music_analysis.get("bpm")
            if not bpm:
                self._json({"message": "検出されたテンポがありません。先に音楽を読み込んでください"})
                return
            push_undo()
            remix.tempo.changes[0].bpm = bpm
            remix.tempo.sort()
            remix.dirty = True
            self._json({"message": f"開始テンポを{bpm:g}にしました"})

        elif path == "/api/music_start":
            if "beat" in q:
                b = float(q.get("beat", 0))
                remix.music_start_sec = remix.tempo.beats_to_seconds(b)
                unit = f"拍{b:g}(約{remix.music_start_sec:.2f}秒)"
            else:
                remix.music_start_sec = float(q.get("sec", 0))
                unit = f"{remix.music_start_sec:g}秒(拍{beat_of(remix.music_start_sec):g})"
            remix.dirty = True
            bump_version()
            trim = getattr(remix, "music_trim_sec", 0.0)
            extra = f"。先頭の無音カット{trim:.2f}秒はそのままです" if trim > 0 else ""
            self._json({"message": f"音楽開始位置を{unit}にしました{extra}"})

        elif path == "/api/volume_delete":
            beat = float(q.get("beat", -1))
            push_undo()
            remix.music_volumes = [m for m in remix.music_volumes
                                   if abs(m.get("beat", 0) - beat) > 1e-6]
            remix.dirty = True
            self._json({"message": f"拍{beat:g}の音楽音量変更を削除しました"})

        elif path == "/api/sfxvolume_delete":
            beat = float(q.get("beat", -1))
            push_undo()
            remix.sfx_volumes = [v for v in getattr(remix, "sfx_volumes", [])
                                 if abs(v.get("beat", 0) - beat) > 1e-6]
            remix.dirty = True
            self._json({"message": f"拍{beat:g}の効果音音量変更を削除しました"})

        elif path == "/api/sfxvolume":
            vol = int(float(q.get("vol", 100)))
            beat = float(q.get("beat", 0))
            push_undo()
            remix.sfx_volumes = [v for v in getattr(remix, "sfx_volumes", [])
                                 if abs(v.get("beat", 0) - beat) > 1e-6]
            if vol != 100 or beat > 0:
                remix.sfx_volumes.append({"beat": beat, "volume": vol})
            remix.sfx_volumes.sort(key=lambda v: v.get("beat", 0))
            remix.dirty = True
            self._json({"message": f"拍{beat:g}から効果音の音量を{vol}パーセントにしました"})

        elif path == "/api/sfxvolume_clear":
            push_undo()
            remix.sfx_volumes = []
            remix.dirty = True
            self._json({"message": "効果音の音量変更をすべて取り消しました"})

        elif path == "/api/volume":
            vol = int(float(q.get("vol", 100)))
            beat = float(q.get("beat", 0))
            push_undo()
            remix.music_volumes = [m for m in remix.music_volumes
                                   if abs(m.get("beat", 0) - beat) > 1e-6]
            remix.music_volumes.append({"beat": beat, "width": 0.0, "volume": vol})
            remix.dirty = True
            self._json({"message": f"拍{beat:g}から音楽音量{vol}%にしました"})

        elif path == "/api/save":
            import tempfile
            tmp = tempfile.mktemp(suffix=".rhre3")
            remix.save(tmp)
            with open(tmp, "rb") as f:
                data = f.read()
            os.unlink(tmp)
            fn = safe_filename(urllib.parse.unquote(q.get("name", "")), "remix", "rhre3")
            self._send(200, data, "application/octet-stream",
                       {"Content-Disposition": "attachment; filename=\"remix.rhre3\"; filename*=UTF-8''"
                                              + urllib.parse.quote(fn)})

        elif path == "/api/autosave_restore":
            found = autosave["found"]
            if not found or not os.path.exists(AUTOSAVE_FILE):
                self._json({"message": "前回の続きは見つかりませんでした"})
                return
            missing = remix.load(AUTOSAVE_FILE)
            # 控えのファイル名が「開いているファイル」になってしまわないよう、元の名前に戻す
            remix.file_path = found.get("path") or None
            undo_stack.clear()
            redo_stack.clear()
            bump_version()
            autosave["found"] = None
            autosave["saved_version"] = state_version[0]
            m = f"前回の続きを復元しました。エンティティ{len(remix.entities)}個"
            if missing:
                m += f"。{len(missing)}個は見つからずスキップ"
            self._json({"message": m})

        elif path == "/api/autosave_discard":
            autosave_clear()
            self._json({"message": "前回の続きを消しました"})

        elif path == "/api/volume_norm":
            on = q.get("on", "1") == "1"
            audio.normalize = on
            settings["volume_normalize"] = on
            save_settings()
            audio.cache_clear()
            preview_cache.clear()
            render_cache["version"] = -1
            self._json({"message": "GBAのゲームの音量を" + ("上げます" if on else "上げません(素材そのまま)")})

        elif path == "/api/object_langs":
            # いま選んでいるパターン(オブジェクト)を基準に、その言語版一覧を返す。
            # ゲーム一覧のカーソルではなくパターン自身を見るので、検索中でも正しく効く。
            oid = q.get("id", "")
            obj = db.resolve(oid)
            if obj is None:
                self._json({"langs": [], "gameName": "", "index": 0})
                return
            gid = obj["_game"]
            game = db.games.get(gid)
            vs = game_variants(game) if game else []
            langs = []
            for v in vs:
                o2 = same_object_in(v, obj)
                langs.append({
                    "game": v["id"],
                    "label": LANG_JA.get(v.get("language") or "", v.get("language") or "?"),
                    "gameName": display_game_name(v),
                    "obj": o2["_fullId"] if o2 else None,
                    "name": o2.get("name", "") if o2 else "",
                    "dur": round(default_duration(o2), 3) if o2 else 0,
                    "kind": KIND_JA.get(o2["type"], o2["type"]) if o2 else "",
                })
            index = next((i for i, v in enumerate(vs) if v["id"] == gid), 0)
            self._json({"langs": langs, "index": index,
                        "gameName": display_game_name(game) if game else ""})

        elif path == "/api/db_setup":
            if db_setup["state"] != "running":
                _db_set("running", 0, "準備しています")
                threading.Thread(target=download_database, daemon=True).start()
            self._json({"message": "効果音データベースのダウンロードを始めました。"
                                   "回線によっては10分以上かかります。"
                                   "進み具合は読み上げでお知らせします。"})

        elif path == "/api/db_progress":
            self._json(dict(db_setup))

        elif path == "/api/ping":
            last_ping[0] = time.time()
            self._json({"ok": True})

        elif path == "/api/about":
            csize, cfiles = preview_dir_size()
            notes = []
            if not HAS_FFMPEG:
                notes.append(
                    "ffmpegが見つかりません。テンポに合わせて伸縮する効果音は、"
                    "ピッチを保つかわりに再生速度を変える方式(RHRE本家のMac版と同じ)で鳴ります。"
                    "動画の書き出しも使えません。"
                    "ターミナルで brew install ffmpeg を実行すると本来の音になります。")
            if db.version >= 0:
                dbver = f"第{db.version}版"
            else:
                dbver = "版数不明"
            if getattr(db, "missing", False):
                notes.insert(0, "効果音データベースがまだありません。"
                                "下の「効果音データベース」の項目からダウンロードしてください。")
            self._json({
                "db_missing": bool(getattr(db, "missing", False)),
                "name": APP_NAME, "version": APP_VERSION,
                "text": f"{APP_NAME} バージョン{APP_VERSION}。{APP_DESC}。"
                        f"効果音データベース{dbver}、{len(sorted_games())}ゲーム。"
                        f"試聴キャッシュ{human_size(csize)}({cfiles}ファイル)。"
                        f"ffmpeg: {'あり' if HAS_FFMPEG else 'なし'}。",
                "notes": notes,
                "ffmpeg": bool(HAS_FFMPEG),
            })

        elif path == "/api/cache_info":
            total, n = preview_dir_size()
            self._json({"bytes": total, "files": n,
                        "text": f"試聴キャッシュ {human_size(total)}({n}ファイル)。"
                                f"上限{human_size(PREVIEW_LIMIT_BYTES)}"})

        elif path == "/api/cache_clear":
            preview_cache.clear()
            audio.cache_clear()
            removed = 0
            try:
                with os.scandir(PREVIEW_DIR) as it:
                    for e in it:
                        if e.name.endswith(".wav"):
                            try:
                                removed += e.stat().st_size
                                os.remove(e.path)
                            except OSError:
                                pass
            except OSError:
                pass
            self._json({"message": f"試聴キャッシュを{human_size(removed)}分消しました。"
                                   "次の試聴は少し時間がかかります"})

        elif path == "/api/sfx_lang":
            lang = q.get("lang", "ja")
            settings["sfx_lang"] = lang if lang in LANG_JA else "ja"
            save_settings()
            build_variants()
            self._json({"message": "効果音の言語を" + LANG_JA[settings["sfx_lang"]]
                        + "版優先にしました。その言語版が無いゲームは日本語版か英語版になります"})

        elif path == "/api/auto_select":
            on = q.get("on", "1") == "1"
            settings["auto_select"] = on
            save_settings()
            self._json({"message": "カーソル位置のエンティティを自動選択します" if on
                        else "自動選択をやめました。角括弧キーで選択してください"})

        elif path == "/api/order_mode":
            mode = q.get("mode", "name")
            settings["order_mode"] = "play" if mode == "play" else "name"
            save_settings()
            self._json({"message": "ゲームを" + ("登場順" if settings["order_mode"] == "play" else "名前順") + "に並べました"})

        elif path == "/api/name_lang":
            lang = q.get("lang", "ja")
            settings["name_lang"] = "en" if lang == "en" else "ja"
            save_settings()
            save = "英語" if settings["name_lang"] == "en" else "日本語"
            self._json({"message": f"ゲーム名を{save}表示にしました"})

        elif path == "/api/new":
            globals()["remix"] = Remix(db)
            undo_stack.clear()
            redo_stack.clear()
            bump_version()
            self._json({"message": "新規リミックス。テンポ120から始まります"})

        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(parsed.query))
        path = parsed.path
        body = self._read_body()
        try:
            with lock:
                if path == "/api/music":
                    remix.music_bytes = body
                    remix.music_name = q.get("name", "music")
                    remix.dirty = True
                    bump_version()
                    buf = audio.decode(remix.music_bytes, remix.music_name)
                    if buf is None:
                        self._json({"message": "この音楽ファイルはデコードできませんでした"})
                    else:
                        silence = detect_leading_silence(buf)
                        bpm, conf = detect_bpm(buf, start_sec=silence)
                        music_analysis["silence"] = silence
                        music_analysis["bpm"] = bpm
                        music_analysis["conf"] = conf
                        msg = f"音楽を読み込みました。{remix.music_name}、{len(buf) / SAMPLE_RATE:.1f}秒。"
                        if silence >= 0.05:
                            msg += f"先頭に{silence:.2f}秒の無音があります。"
                        else:
                            msg += "先頭の無音はほぼありません。"
                        if bpm:
                            msg += f"推定テンポは{bpm:g}です。下のボタンで適用できます。"
                        else:
                            msg += "テンポは検出できませんでした。"
                        # RHREはmp3・ogg・wavしか読めない。そのまま入れると相手側で開けないので知らせる
                        if os.path.splitext(remix.music_name or "")[1].lower() not in RHRE_MUSIC_EXTS:
                            msg += ("この形式はRHREやRHREfreshでは開けないので、"
                                    "保存するときにmp3へ変換して入れます。")
                        self._json({"message": msg})

                elif path == "/api/open":
                    import tempfile
                    tmp = tempfile.mktemp(suffix=".rhre3")
                    with open(tmp, "wb") as f:
                        f.write(body)
                    try:
                        missing = remix.load(tmp)
                        undo_stack.clear()
                        redo_stack.clear()
                        bump_version()
                        m = f"開きました。エンティティ{len(remix.entities)}個"
                        if missing:
                            m += f"。{len(missing)}個は見つからずスキップ"
                        self._json({"message": m})
                    finally:
                        os.unlink(tmp)

                else:
                    self._send(404, b"not found", "text/plain")
        except BrokenPipeError:
            pass
        except Exception as ex:
            try:
                self._send(500, json.dumps({"message": "エラー: " + str(ex)}, ensure_ascii=False).encode("utf-8"))
            except Exception:
                pass


def main():
    global audio, remix
    # 多重起動の後始末用にPIDを記録(起動スクリプト版のみ)。
    # アプリ版では自分のバンドル内に書き込まない。署名が壊れるうえ、
    # ダウンロードフォルダなどに置かれていると権限の確認が出て止まってしまうため。
    if not APP_MODE:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "remixvoice.pid"), "a") as f:
                f.write(str(os.getpid()) + "\n")
        except OSError:
            pass
    print("RemixVoice GUI を起動しています。データベース読み込み中...")
    n = db.load(required=not APP_MODE)
    for gid, g in db.games.items():
        jp = jp_game_name(g.get("name", ""))
        if jp:
            db.aliases[gid] = jp
    build_variants()
    freed = prune_previews()
    csize, cfiles = preview_dir_size()
    if freed:
        print(f"試聴キャッシュが上限を超えていたので{human_size(freed)}分整理しました。")
    print(f"試聴キャッシュ: {human_size(csize)}({cfiles}ファイル / 上限{human_size(PREVIEW_LIMIT_BYTES)})")
    audio = AudioEngine(db)
    audio.normalize = settings.get("volume_normalize", True)
    remix = Remix(db)
    # .rhre3 をダブルクリックして起動されたときは、そのファイルを開いた状態で始める
    opening = os.environ.get("REMIXVOICE_OPEN", "")
    if opening and os.path.exists(opening):
        try:
            remix.load(opening)
            remix.file_path = opening
            print(f"リミックスを開きました: {os.path.basename(opening)}"
                  f"({len(remix.entities)}エンティティ)")
        except Exception as e:
            print(f"このファイルは開けませんでした: {opening} ({e})")
    autosave["found"] = autosave_found()
    autosave["saved_version"] = state_version[0]
    if autosave["found"]:
        print(f'前回の続きが残っています({autosave["found"]["when"]}、'
              f'エンティティ{autosave["found"]["entities"]}個)。画面から復元できます。')
    threading.Thread(target=autosave_loop, daemon=True).start()
    print(f"読み込み完了。{n}ゲーム。")
    server = None
    port = PORT
    for candidate in range(PORT, PORT + 10):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if server is None:
        print("エラー: 空きポートが見つかりません。Macを再起動してから試してください。")
        return
    url = f"http://127.0.0.1:{port}/"
    if APP_MODE:
        last_ping[0] = time.time()
        write_state(url)
        atexit.register(clear_state)

        def _bye(signum, frame):
            save_before_exit()
            clear_state()
            os._exit(0)

        for _sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            try:
                signal.signal(_sig, _bye)
            except (ValueError, OSError):
                pass
        threading.Thread(target=watchdog, daemon=True).start()
    if APP_MODE:
        print(f"ブラウザで {url} を開きます。画面を閉じるとRemixVoiceも終了します。")
    else:
        print(f"ブラウザで {url} を開きます。このウインドウは閉じずにそのままにしてください。")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    print("終了しました。")


if __name__ == "__main__":
    main()
