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

import editing
import remixvoice as rv
from remixvoice import (FFMPEG, HAS_FFMPEG, RHRE_MUSIC_EXTS, SfxDatabase, Remix, AudioEngine, TempoChange,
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
SUPPORT_DIR = rv.app_data_dir("RemixVoice")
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
    lt = time.localtime(meta.get("time", 0))
    meta["when"] = T("{0}月{1}日 {2}時{3}分", lt.tm_mon, lt.tm_mday, lt.tm_hour, "%02d" % lt.tm_min)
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


BRANCH_FILE = os.path.join(SUPPORT_DIR, "db_branch.txt")
BRANCH_JA = {"master": "安定版(master)", "dev": "開発版(dev)"}


def saved_branch():
    """使うことにしている効果音データベースのブランチ(アプリを入れ替えても残る場所に覚えておく)"""
    try:
        with open(BRANCH_FILE, encoding="utf-8") as f:
            b = f.read().strip()
        return b if b in rv.SFX_BRANCHES else "master"
    except OSError:
        return "master"


def save_branch(branch):
    try:
        os.makedirs(SUPPORT_DIR, exist_ok=True)
        with open(BRANCH_FILE, "w", encoding="utf-8") as f:
            f.write(branch)
    except OSError:
        pass


def branch_ready(branch):
    return os.path.isdir(os.path.join(rv.sfx_root_for(branch), "games"))


def current_branch():
    return "dev" if os.path.normpath(rv.SFX_ROOT) == os.path.normpath(rv.sfx_root_for("dev")) else "master"


def reload_database():
    """効果音データベースを読み直す(呼ぶ側が lock を持っていること)。
    前のデータベースの音が残らないよう、音と試聴の控えも捨てる"""
    n = db.load(required=False)
    for gid, g in db.games.items():
        jp = jp_game_name(g.get("name", ""))
        if jp:
            db.aliases[gid] = jp
    build_variants()
    if audio is not None:
        audio.cache_clear()
    preview_cache.clear()
    render_cache["version"] = -1
    with stream_lock:
        stream_sessions.clear()
    return n


def download_database(branch="master"):
    """効果音データベースを取得する。gitがあれば浅いクローン(あとで更新できる)、
    無ければZIPを展開する。進み具合は db_setup に書き込む。
    branch は master(安定版)か dev(開発版)。dev は別のフォルダに入れる(sfx_root_for の説明)。"""
    import shutil as _sh
    import zipfile
    import urllib.request
    from remixvoice import SFX_REPO
    branch = branch if branch in rv.SFX_BRANCHES else "master"
    target = rv.sfx_root_for(branch)        # 例: ~/.rhre3/sfx/master、~/.rhre3/sfx/dev
    parent = os.path.dirname(target)        # 例: ~/.rhre3/sfx
    tmp = target + ".tmp"
    try:
        _db_set("running", 0, T("準備しています"))
        if os.path.isdir(tmp):
            _sh.rmtree(tmp, ignore_errors=True)
        os.makedirs(parent, exist_ok=True)

        git = _sh.which("git")
        if git:
            _db_set("running", 2, T("効果音データベースをダウンロードしています"))
            proc = subprocess.Popen(
                [git, "clone", "--depth", "1", "--branch", branch, "--progress", SFX_REPO, tmp],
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
                        _db_set("running", val, T("ダウンロード中 {0}パーセント", int(val)))
            if proc.wait() != 0:
                raise RuntimeError(T("gitでの取得に失敗しました"))
        else:
            _db_set("running", 2, T("効果音データベースをダウンロードしています"))
            zpath = os.path.join(parent, "db.zip")
            with urllib.request.urlopen(rv.sfx_zip_url(branch)) as r, open(zpath, "wb") as f:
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
                        _db_set("running", val, T("ダウンロード中 {0}パーセント", int(val)))
            _db_set("running", 86, T("展開しています"))
            with zipfile.ZipFile(zpath) as z:
                z.extractall(parent)
            os.remove(zpath)
            extracted = os.path.join(parent, "RHRE-database-" + branch)
            os.rename(extracted, tmp)

        if not os.path.isdir(os.path.join(tmp, "games")):
            raise RuntimeError(T("取得したデータにgamesフォルダがありません"))

        _db_set("running", 97, T("入れ替えています"))
        if os.path.isdir(target):
            old = target + ".old"
            _sh.rmtree(old, ignore_errors=True)
            os.rename(target, old)
            _sh.rmtree(old, ignore_errors=True)
        os.rename(tmp, target)

        _db_set("running", 98, T("効果音を読み込んでいます"))
        with lock:
            rv.set_sfx_root(target)
            save_branch(branch)
            reload_database()
        n = sum(1 for g in db.games.values() if not g.get("_custom"))
        _db_set("done", 100, T("効果音データベース{0}の用意ができました。第{1}版、{2}ゲームです。このページを読み込み直すと使えます。",
                               T(BRANCH_JA[branch]), db.version, n))
    except Exception as e:
        _sh.rmtree(tmp, ignore_errors=True)
        _db_set("error", 0, T("ダウンロードに失敗しました"), str(e))


APP_NAME = "RemixVoice"
APP_VERSION = "1.1"
APP_DESC = "リズム天国のリミックスを、キーボードと読み上げだけで作るエディタ"


def bump_version():
    state_version[0] += 1

KIND_JA = {"cue": "単音", "pattern": "パターン", "keepTheBeat": "キープザビート",
           "randomCue": "ランダム", "equidistant": "等間隔",
           "pitchBenderEntity": "ピッチベンダー", "subtitleEntity": "字幕",
           "shakeEntity": "画面揺れ", "endEntity": "リミックスの終わり", "tapeMeasure": "目盛り"}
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
if APP_MODE:
    # アプリ版では設定をアプリの外に置く。アプリの中に書くと署名が壊れ(macOSが起動を
    # 止めることがある)、アプリを入れ替えるたびに設定が消えてしまうため。
    _bundled_settings = SETTINGS_PATH
    SETTINGS_PATH = os.path.join(SUPPORT_DIR, "settings.json")
    if not os.path.exists(SETTINGS_PATH) and os.path.exists(_bundled_settings):
        try:
            os.makedirs(SUPPORT_DIR, exist_ok=True)
            import shutil as _shutil
            _shutil.copyfile(_bundled_settings, SETTINGS_PATH)
        except OSError:
            pass
settings = {"metronome": False, "name_lang": "ja", "order_mode": "name", "volume_normalize": True,
            "auto_select": True, "sfx_lang": "ja", "show_cues": True}
try:
    with open(SETTINGS_PATH, encoding="utf-8") as _f:
        settings.update(json.load(_f))
except Exception:
    pass


def system_lang():
    """OSの言語がいちばん上で日本語なら ja、それ以外は en"""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"],
                                 capture_output=True, text=True, timeout=3).stdout
            m = _re.search(r'[A-Za-z]{2}', out)
            return "ja" if m and m.group(0).lower() == "ja" else "en"
        if os.name == "nt":
            import ctypes
            # 0x11 は日本語(LANGID の下位10ビット)
            return "ja" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x11 else "en"
        for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
            v = os.environ.get(var)
            if v:
                return "ja" if v.lower().startswith("ja") else "en"
    except Exception:
        pass
    return "en"


if settings.get("ui_lang") not in ("ja", "en"):
    settings["ui_lang"] = system_lang()
    if settings["ui_lang"] == "en":
        settings["name_lang"] = "en"

# 画面の言葉の英訳(i18n_en.json)。キーは日本語の文、{0} {1} は差し込む値
I18N_EN = {}
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "i18n_en.json"), encoding="utf-8") as _f:
        I18N_EN = {k: v for k, v in json.load(_f).items() if not k.startswith("_")}
except Exception:
    pass


def T(text, *args):
    """画面に出す文。英語にしているときは英訳を使う"""
    if settings.get("ui_lang") == "en":
        text = I18N_EN.get(text, text)
    for i, a in enumerate(args):
        text = text.replace("{%d}" % i, str(a))
    return text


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
            b, extra = b[:-10].strip(), " テンポアップ"   # 日本語名のときだけ通る
        elif b.endswith(" 2"):
            b, extra = b[:-2].strip(), " 2"
        jp = GAME_NAMES_JA.get(b)
        if jp is None:
            return None
    if suffix:
        suffix = (suffix.replace("(Megamix)", "(ベスト+)")
                        .replace("(Fever)", "(みんなの)")
                        .replace("(Remix ", "(リミックス ")
                        .replace("(2 Players)", "(2人プレイ)")
                        .replace("(DS Remixes)", "(DSのリミックス)")
                        .replace("(Original L/R Balance)", "(元の左右バランス)"))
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
    nm = T(names[t.swing_ratio]) if t.swing_ratio in names else f"{t.swing_ratio}%"
    unit = T("8分") if t.swing_division >= 1.0 else T("16分")
    return T(" スイング:{0}({1})", nm, unit)


def note_name(obj, semitone):
    written = obj.get("writtenPitch", 0) if obj and obj["type"] == "cue" else 0
    return T(NOTE_JA[((semitone + written) % 12 + 12) % 12])


# ---------------------------------------------------------------- 状態のスナップショット(アンドゥ)

def snapshot():
    return {
        "entities": copy.deepcopy(remix.entities),
        "tempos": copy.deepcopy(remix.tempo.ordered()),
        "volumes": copy.deepcopy(remix.music_volumes),
        "sfx_volumes": copy.deepcopy(getattr(remix, "sfx_volumes", [])),
        "music_start": remix.music_start_sec,
        "music_trim": getattr(remix, "music_trim_sec", 0.0),
        "time_signatures": copy.deepcopy(getattr(remix, "time_signatures", [])),
        "track_count": remix.track_count,
    }


def restore(s):
    remix.entities = copy.deepcopy(s["entities"])
    # テンポの一覧が空の控えは戻さない(万一そんな控えができても曲が壊れないように)
    if s["tempos"]:
        remix.tempo.changes = copy.deepcopy(s["tempos"])
    remix.music_volumes = copy.deepcopy(s["volumes"])
    remix.sfx_volumes = copy.deepcopy(s.get("sfx_volumes", []))
    remix.music_start_sec = s["music_start"]
    remix.music_trim_sec = s.get("music_trim", 0.0)
    remix.time_signatures = copy.deepcopy(s.get("time_signatures", []))
    remix.track_count = s.get("track_count", remix.track_count)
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
    # 字幕や画面揺れは音が無いが、RHREのリミックスには欠かせないので一覧に出す
    hs = hs or g.get("id") == "specialVfx"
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
    return T(LANG_JA.get(g.get("language") or "", g.get("language") or ""))


def sorted_games():
    """設定した言語の版を優先しつつ、シリーズ→名前順。カスタムは末尾"""
    by_play = settings.get("order_mode") == "play"

    def key(g):
        lang = g.get("language") or ""
        pref = 0 if lang == "ja" else (1 if g.get("groupDefault") or lang in ("", "en") else 2)
        # ミラクルスターズ(groove)はザ・ベスト+の後ろ。カスタムは末尾にまとめる。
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
    # 画像エンティティは画像ファイルが要るので、RemixVoiceからは置かない(読み込んだものは残る)
    objs = [o for o in game["objects"] if o["type"] not in ("musicDistortEntity", "textureEntity")]
    patterns = [o for o in objs if o["type"] != "cue"]
    if include_cues or not patterns:
        cues = [o for o in objs if o["type"] == "cue"]
        return patterns + cues
    return patterns


# 特殊なオブジェクトの日本語名(英語名表示のときは元のまま)
SPECIAL_NAMES_JA = {"Subtitle": "字幕", "Song Title": "曲名の表示", "Song Artist": "アーティスト名の表示",
                    "Shake Screen": "画面を揺らす", "End Remix": "リミックスの終わり(End Remix)",
                    "Pitch Bend": "ピッチベンド", "Tape Measure": "目盛り", "Game Change": "ゲーム切り替えの合図",
                    "silence": "無音"}


def obj_display_name(obj):
    name = obj.get("name", "?")
    if settings.get("name_lang") != "en" and obj.get("_game") in ("specialVfx", "special"):
        return SPECIAL_NAMES_JA.get(name, name)
    return name


def obj_info(obj):
    return {"id": obj["_fullId"],
            "name": obj_display_name(obj),
            "kind": T(KIND_JA.get(obj["type"], obj["type"])),
            "dur": round(default_duration(obj), 3)}


def entity_info(i, e):
    obj = db.resolve(e.datamodel)
    name = obj_display_name(obj) if obj else e.datamodel
    game = display_game_name(db.games[obj["_game"]]) if obj and obj["_game"] in db.games else ""
    extra = getattr(e, "extra", {}) or {}
    if (obj is None or obj.get("type") == "subtitleEntity") and "subtitle" in extra:
        name = f'{obj_display_name(obj) if obj else T("字幕")}: {extra.get("subtitle") or T("(文字なし)")}'
    elif obj is not None and obj.get("type") == "subtitleEntity":
        name = f'{obj_display_name(obj)}: {T("(文字なし)")}'
    is_text = (obj is not None and obj.get("type") == "subtitleEntity") or "subtitle" in extra
    return {"index": i, "uid": e.uid, "beat": e.beat, "track": e.track + 1,
            "width": e.width, "span": remix.entity_span(e), "name": name, "game": game,
            "gameId": obj["_game"] if obj else "", "known": obj is not None,
            "stretch": is_stretchable(obj), "repitch": can_repitch(obj), "text": is_text,
            "kind": obj.get("type", "") if obj else "",
            "semitone": e.semitone,
            "stop": bool(getattr(e, "stop_at_end", False)), "volume": e.volume}


waveform_cache = {"key": None, "data": None}


def music_waveform():
    """見える画面の波形用: 音楽を10ミリ秒ごとの最大値(0〜255)にしたもの"""
    if remix.music_bytes is None:
        return {"present": False}
    trim = max(getattr(remix, "music_trim_sec", 0.0), 0.0)
    key = (len(remix.music_bytes), remix.music_name, trim)
    if waveform_cache["key"] != key:
        buf = audio.music_audio(remix)
        if buf is None:
            return {"present": False}
        buf = buf[int(trim * SAMPLE_RATE):]
        step = int(SAMPLE_RATE * 0.01)
        n = len(buf) // step
        peaks = np.abs(buf[:n * step]).max(axis=1).reshape(n, step).max(axis=1) if n else np.zeros(0)
        top = float(peaks.max()) if len(peaks) else 1.0
        waveform_cache["key"] = key
        waveform_cache["data"] = [int(v) for v in np.clip(peaks / (top or 1.0) * 255, 0, 255)]
    return {"present": True, "start_sec": remix.music_start_sec, "step": 0.01,
            "name": remix.music_name, "peaks": waveform_cache["data"]}


def fixed_widths_note():
    """読み込みで長さを直したエンティティがあれば知らせる(直したものは保存し直すとRHREでも正しく鳴る)"""
    n = getattr(remix, "fixed_widths", 0)
    if not n:
        return ""
    remix.dirty = True
    bump_version()          # 自動保存にも直した長さを残す
    return T("。{0}個のパターンの長さが以前のRemixVoiceの計算違いで違う長さで保存されていたので、"
             "RHREと同じ長さに直しました。保存し直すとRHREでも正しい速さで鳴ります", n)


def entities_by_uids(text):
    """"12,15,20" のようなuidの並びから、エンティティの一覧を作る(見つからないものは飛ばす)"""
    want = set()
    for part in (text or "").split(","):
        try:
            want.add(int(part))
        except ValueError:
            pass
    return [e for e in remix.entities if e.uid in want]


def stored_preview_bytes(pid, at_beat=0.0):
    """保存したパターンの試聴。パターンの中身が変わることはないので、IDとテンポで使い回す"""
    fname, bpm, sr, sd = _preview_key(pid, at_beat)
    memkey = (pid, bpm, sr, sd)
    if memkey in preview_cache:
        return preview_cache[memkey]
    p = editing.get_pattern(db, pid)
    if p is None:
        return None
    tmp = Remix(db)
    tmp.tempo.changes = [TempoChange(0.0, bpm, swing_ratio=sr, swing_division=sd)]
    tmp.track_count = max(p["tracks"], 1)
    editing.place_nodes(tmp, db, p["nodes"], 0.0)
    total, _ = audio.render(tmp, 0.0)
    total = total[int(audio._pad_sec * SAMPLE_RATE):]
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
    preview_cache[memkey] = bio.getvalue()
    return preview_cache[memkey]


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


# ---------------------------------------------------------------- 少しずつ作る再生
# スペースで再生するとき、最後までを一度に作ってから送ると、長い音楽では何秒も待たされる
# (19分の音楽なら200MBのWAVを毎回作っていた)。そこで「最後までの長さのWAVファイル」が
# あるように見せ、プレイヤーが読みに来た部分だけをその場で作って返す。巻き戻し・早送りも効く。
stream_sessions = {}
stream_lock = threading.Lock()


def stream_session(from_beat, metronome):
    key = (state_version[0], round(from_beat, 6), bool(metronome))
    with stream_lock:
        st = stream_sessions.get(key)
    if st is not None:
        return st
    with lock:   # 編集と混ざらないよう、使うものをここで写し取る
        ticks = []
        if metronome:
            end = remix.end_beat() + 4096
            ticks = editing.metronome_ticks(getattr(remix, "time_signatures", []), from_beat, end)
        st = audio.prepare_stream(remix, from_beat, ticks)
    st["cursor"] = {"pos": None, "acc": None}
    with stream_lock:
        if len(stream_sessions) > 6:
            stream_sessions.clear()
        stream_sessions[key] = st
    return st


def warm_music():
    """音楽を裏で読み込んでおく(最初の再生で待たないように)"""
    def work():
        try:
            audio.music_audio(remix)
        except Exception:
            pass
    threading.Thread(target=work, daemon=True, name="music-warm").start()


def wav_header(n_samples):
    import struct
    data = n_samples * 4
    return (b"RIFF" + struct.pack("<I", 36 + data) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 2, SAMPLE_RATE, SAMPLE_RATE * 4, 4, 16) +
            b"data" + struct.pack("<I", data))


def render_wav_bytes(remix_obj, from_beat, lead_sec=0.0, metronome=False):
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
    if metronome:
        data = editing.add_metronome(np.array(data, dtype=np.float32), remix_obj.tempo,
                                     getattr(remix_obj, "time_signatures", []), from_beat, 0.0)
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


# 試聴キャッシュは消えても作り直せるので、OSのキャッシュの場所に置く
# (Mac は ~/Library/Caches。容量不足のときにOSが整理してくれる)
PREVIEW_DIR = os.path.join(rv.app_cache_dir("RemixVoice"), "previews")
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
    # カーソル位置(at_beat)が属する区間のスイングを試聴に使う。
    # ここは編集のロックの外で動くので、テンポの一覧は写しを見る
    sr, sd = 50, 1.0
    changes = remix.tempo.ordered() if remix else []
    if changes:
        ch = changes[0]
        for c in changes:
            if c.beat <= at_beat + 1e-9:
                ch = c
        sr, sd = ch.swing_ratio, ch.swing_division
    dbkey = "" if current_branch() == "master" else f"|db{current_branch()}{db.version}"
    fname = hashlib.md5(f"{obj_id}|{bpm}|sw{sr}_{sd}|v10|{int(audio.normalize)}{dbkey}".encode()).hexdigest() + ".wav"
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


# 画面(HTML・JavaScript・CSS)は web/ フォルダにある。晴眼者向けの見える画面もここ。
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
WEB_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
             ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml"}


def web_file(name):
    """web/ の中のファイルを返す(フォルダの外は読ませない)。無ければ None"""
    path = os.path.normpath(os.path.join(WEB_DIR, name))
    if not path.startswith(WEB_DIR + os.sep) or not os.path.isfile(path):
        return None, None
    with open(path, "rb") as f:
        return f.read(), WEB_TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _stream(self, q):
        """カーソルから最後までのWAVを、読みに来た範囲(Range)だけ作って返す"""
        st = stream_session(float(q.get("from", 0)), q.get("metro") == "1")
        header = wav_header(st["n"])
        size = len(header) + st["n"] * 4
        a, b = 0, size - 1
        rng = self.headers.get("Range", "")
        m = _re.match(r"bytes=(\d*)-(\d*)", rng)
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                a = int(m.group(1))
                if m.group(2):
                    b = min(int(m.group(2)), size - 1)
            else:
                a = max(size - int(m.group(2)), 0)
        if a >= size:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(b - a + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            if a < len(header):
                self.wfile.write(header[a:b + 1])
                a = len(header)
            # 音の部分: 4バイト=1サンプル(左右16bit)。最初は短く作ってすぐ鳴らし、あとは2秒ずつ
            ab0, ab1 = a - len(header), b - len(header)    # 音の部分の中でのバイト位置(両端を含む)
            pos, last = ab0 // 4, ab1 // 4
            skip = ab0 - pos * 4
            remaining = ab1 - ab0 + 1
            win = SAMPLE_RATE // 4
            while remaining > 0 and pos <= last:
                n = min(win, last - pos + 1)
                buf = audio.stream_window(st, pos, pos + n)
                pcm = (np.clip(buf, -1, 1) * 32767).astype("<i2").tobytes()
                if skip:
                    pcm = pcm[skip:]
                    skip = 0
                pcm = pcm[:remaining]
                self.wfile.write(pcm)
                remaining -= len(pcm)
                pos += n
                win = SAMPLE_RATE * 2
        except (BrokenPipeError, ConnectionResetError):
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
                oid = q.get("id", "")
                if oid.startswith("stored:"):
                    with lock:
                        data = stored_preview_bytes(oid, float(q.get("beat", 0)))
                else:
                    data = preview_bytes(oid, float(q.get("beat", 0)))
                if data is None:
                    self._send(404, b"not found", "text/plain")
                else:
                    self._send(200, data, "audio/wav", {"Cache-Control": "max-age=600"})
                return
            if path == "/api/stream":
                self._stream(q)
                return
            if path == "/api/render":
                with lock:
                    data = render_wav_bytes(remix, float(q.get("from", 0)),
                                            metronome=settings.get("metronome", False))
                self._send(200, data, "audio/wav")
                return
            if path == "/api/export":
                fmt = q.get("format", "wav")
                with lock:
                    data = render_wav_bytes(remix, 0.0, lead_sec=0.5)
                ctype = "audio/wav"
                if fmt in ("mp3", "ogg") and HAS_FFMPEG:
                    # RHREと同じく mp3 と ogg でも書き出せるようにする(ffmpegで変換)
                    import tempfile, subprocess
                    src = tempfile.mktemp(suffix=".wav")
                    dst = tempfile.mktemp(suffix="." + fmt)
                    with open(src, "wb") as f:
                        f.write(data)
                    codec = ["-c:a", "libmp3lame", "-q:a", "2"] if fmt == "mp3" else ["-c:a", "libvorbis", "-q:a", "6"]
                    try:
                        try:
                            subprocess.run([FFMPEG, "-v", "error", "-y", "-i", src] + codec + [dst], check=True)
                        except subprocess.CalledProcessError:
                            if fmt != "ogg":
                                raise
                            subprocess.run([FFMPEG, "-v", "error", "-y", "-i", src, "-c:a", "vorbis",
                                            "-strict", "-2", "-q:a", "6", dst], check=True)
                        with open(dst, "rb") as f:
                            data = f.read()
                        ctype = "audio/mpeg" if fmt == "mp3" else "audio/ogg"
                    except Exception:
                        fmt = "wav"
                    finally:
                        for x in (src, dst):
                            try:
                                os.unlink(x)
                            except OSError:
                                pass
                else:
                    fmt = "wav"
                fn = safe_filename(urllib.parse.unquote(q.get("name", "")), "remix", fmt)
                self._send(200, data, ctype,
                           {"Content-Disposition": f"attachment; filename=\"remix.{fmt}\"; filename*=UTF-8''"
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
                self._send(500, json.dumps({"message": T("エラー: ") + str(ex)}, ensure_ascii=False).encode("utf-8"))
            except Exception:
                pass

    def _handle_get(self, path, q):
        global remix
        if path == "/":
            data, ctype = web_file("index.html")
            self._send(200, data, ctype, {"Cache-Control": "no-cache"})

        elif path.startswith("/web/"):
            data, ctype = web_file(path[len("/web/"):])
            if data is None:
                self._send(404, b"not found", "text/plain")
            else:
                self._send(200, data, ctype, {"Cache-Control": "no-cache"})

        elif path == "/api/games":
            self._json({"autosave": autosave["found"],
                        "opened_name": (os.path.splitext(os.path.basename(remix.file_path))[0]
                                        if getattr(remix, "file_path", None) else ""),
                        "name_lang": settings.get("name_lang", "ja"),
                        "order_mode": settings.get("order_mode", "name"),
                        "show_cues": settings.get("show_cues", True),
                        "volume_normalize": settings.get("volume_normalize", True),
                        "auto_select": settings.get("auto_select", True),
                        "sfx_lang": settings.get("sfx_lang", "ja"),
                        "games": [
                {"id": g["id"],
                 "name": display_game_name(g),
                 "series": T("カスタム") if g.get("_custom") else T(SERIES_JA.get(g.get("series", ""), "")),
                 "langs": [{"id": v["id"],
                            "label": T(LANG_JA.get(v.get("language") or "", v.get("language") or "?"))}
                           for v in game_variants(g)]}
                for g in sorted_games()] + [
                {"id": editing.STORED_GAME_ID, "name": T("保存したパターン"), "series": T("自分のパターン"),
                 "langs": [], "stored": True}]})

        elif path == "/api/objects" and q.get("game") == editing.STORED_GAME_ID:
            self._json({"objects": [{"id": p["id"], "name": p["name"] if p["name"] != "名前なし" else T("名前なし"),
                                     "kind": T("保存パターン({0})", p["source"]),
                                     "dur": p["dur"], "own": p["own"], "count": p["count"]}
                                    for p in editing.list_patterns(db)]})

        elif path == "/api/objects":
            game = db.games.get(q.get("game", ""))
            if game is None:
                self._json({"objects": []})
                return
            objs = game_objects(game, include_cues=q.get("cues") == "1")
            request_warm([o["_fullId"] for o in objs], float(q.get("beat", 0)))
            self._json({"objects": [obj_info(o) for o in objs]})

        elif path == "/api/place" and q.get("id", "").startswith("stored:"):
            p = editing.get_pattern(db, q.get("id", ""))
            if p is None:
                self._json({"message": T("保存したパターンが見つかりません"), "index": -1})
                return
            beat = snap_beat(q.get("beat", 0))
            push_undo()
            prefer = int(float(q["track"])) if "track" in q else None
            added = editing.place_nodes(remix, db, p["nodes"], beat, prefer)
            self._json({"message": T("配置。保存パターン{0}、{1}個、拍{2}、トラック{3}から",
                                     p["name"], len(added), bshow(beat), min(e.track for e in added) + 1),
                        "index": remix.entities.index(added[0]), "uids": [e.uid for e in added]})

        elif path == "/api/place":
            obj = db.resolve(q.get("id", ""))
            if obj is None:
                self._json({"message": T("パターンが見つかりません"), "index": -1})
                return
            beat = snap_beat(q.get("beat", 0))
            width = default_duration(obj)
            track = find_free_track(beat, width)
            if "track" in q:
                # 見える画面でトラックを指して置いたときは、空いていればそのトラックに置く
                want = max(0, min(int(float(q["track"])), remix.track_count - 1))
                if not any(e.track == want and e.beat < beat + width and beat < e.beat + e.width
                           for e in remix.entities):
                    track = want
            push_undo()
            e = remix.add(obj, beat, track)
            idx = remix.entities.index(e)
            if obj.get("type") == "subtitleEntity":
                e.extra = {"subtitle": "", "subtitleType": obj.get("subtitleType", "subtitle")}
                self._json({"message": T("{0}を置きました。拍{1}、トラック{2}。Wキーで文字を入力します",
                                         obj_display_name(obj), bshow(beat), track + 1), "index": idx, "uids": [e.uid]})
                return
            self._json({"message": T("配置。{0}、拍{1}、トラック{2}", obj.get("name", "?"), bshow(beat), track + 1),
                        "index": idx})

        elif path == "/api/nudge":
            i = int(q.get("index", -1))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": T("その番号はありません"), "index": -1})
                return
            e = remix.entities[i]
            push_undo()
            e.beat = max(0.0, snap_beat(e.beat + float(q.get("dbeat", 0))))
            e.track = max(0, min(e.track + int(q.get("dtrack", 0)), remix.track_count - 1))
            remix.entities.sort(key=lambda x: (x.beat, x.track))
            remix.dirty = True
            self._json({"message": T("拍{0}、トラック{1}", bshow(e.beat), e.track + 1),
                        "index": remix.entities.index(e)})

        elif path == "/api/list":
            self._json({
                "entities": [entity_info(i, e) for i, e in enumerate(remix.entities)],
                "tempos": [{"beat": t.beat, "bpm": t.bpm, "swing": swing_label(t),
                            "width": t.width} for t in remix.tempo.ordered()],
                "music": (remix.music_name or T("なし")) + T("(開始位置{0}秒 = 拍{1}", f"{remix.music_start_sec:g}", f"{beat_of(remix.music_start_sec):g}")
                         + (T("、無音カット{0}秒", f"{remix.music_trim_sec:.2f}") if getattr(remix, "music_trim_sec", 0) > 0 else "") + ")",
                "sfx_volumes": sorted(getattr(remix, "sfx_volumes", []), key=lambda v: v.get("beat", 0)),
                "music_volumes": sorted(remix.music_volumes, key=lambda v: v.get("beat", 0)),
                "swing_ratio": remix.tempo.changes[0].swing_ratio if remix.tempo.changes else 50,
                "swing_div": remix.tempo.changes[0].swing_division if remix.tempo.changes else 1.0,
                "version": state_version[0],
                "autosave_ago": (time.time() - autosave["time"]) if autosave["time"] else -1,
                "track_count": remix.track_count,
                "time_signatures": remix.time_signatures,
                "metronome": settings.get("metronome", False),
                "end_beat": remix.end_beat(),
            })

        elif path == "/api/resize":
            i = int(q.get("index", -1))
            dw = float(q.get("dwidth", 0))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": T("エンティティが選択されていません"), "index": -1})
                return
            e = remix.entities[i]
            obj = db.resolve(e.datamodel)
            if not is_stretchable(obj):
                self._json({"message": T("このエンティティは伸縮できません"), "index": i})
                return
            push_undo()
            e.width = max(0.125, snap_beat(e.width + dw))
            remix.dirty = True
            if obj["type"] == "equidistant":
                msg = T("間隔{0}拍", bshow(e.width))
            else:
                msg = T("長さ{0}拍", bshow(e.width))
            self._json({"message": msg, "index": i})

        elif path == "/api/entvolume":
            i = int(q.get("index", -1))
            delta = int(float(q.get("delta", 0)))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": T("エンティティが選択されていません"), "index": -1})
                return
            e = remix.entities[i]
            push_undo()
            e.volume = max(0, min(200, e.volume + delta))
            remix.dirty = True
            self._json({"message": T("音量{0}パーセント", e.volume), "index": i})

        elif path == "/api/stopatend":
            i = int(q.get("index", -1))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": T("エンティティが選択されていません"), "index": -1})
                return
            e = remix.entities[i]
            push_undo()
            e.stop_at_end = not getattr(e, "stop_at_end", False)
            remix.dirty = True
            self._json({"message": (T("終わりで音を止めます") if e.stop_at_end
                                    else T("終わりで音を止めません(最後まで鳴らす)")), "index": i})

        elif path == "/api/entity_lang":
            # 置いたエンティティの言語版を差し替える(拍・長さ・音量・音程はそのまま)
            i = int(q.get("index", -1))
            dr = 1 if int(q.get("dir", 1)) >= 0 else -1
            if not (0 <= i < len(remix.entities)):
                self._json({"message": T("エンティティが選択されていません"), "index": -1})
                return
            e = remix.entities[i]
            obj = db.resolve(e.datamodel)
            game = db.games.get(obj["_game"]) if obj else None
            vs = game_variants(game) if game else []
            if obj is None or len(vs) < 2:
                self._json({"message": T("このエンティティに他の言語版はありません。")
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
                self._json({"message": T("他の言語版に同じキューがありません。このゲームは言語ごとにキューの名前が違います({0})。"
                                         "Lキーでその言語版の一覧を開いて選び直してください", display_game_name(game)), "index": i})
                return
            v, cand = target
            push_undo()
            e.datamodel = cand["_fullId"]
            remix.dirty = True
            label = T(LANG_JA.get(v.get("language") or "", v.get("language") or "?"))
            self._json({"message": T("{0}版にしました。{1}、{2}中。{3} の {4}", label, at + 1, len(vs),
                                     display_game_name(v), cand.get('name', '')), "index": i})

        elif path == "/api/pitch":
            i = int(q.get("index", -1))
            delta = int(q.get("delta", 0))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": T("エンティティが選択されていません"), "index": -1})
                return
            e = remix.entities[i]
            obj = db.resolve(e.datamodel)
            if not can_repitch(obj):
                self._json({"message": T("このキューは音程を変更できません"), "index": i})
                return
            push_undo()
            e.semitone = max(-24, min(24, e.semitone + delta))
            remix.dirty = True
            self._json({"message": T("半音{0}、{1}", f"{e.semitone:+d}", note_name(obj, e.semitone)), "index": i})

        elif path == "/api/delete":
            i = int(q.get("index", -1))
            if not (0 <= i < len(remix.entities)):
                self._json({"message": T("その番号はありません")})
                return
            push_undo()
            e = remix.entities.pop(i)
            remix.dirty = True
            obj = db.resolve(e.datamodel)
            self._json({"message": T("削除。{0}", obj.get("name", "?") if obj else T("エンティティ"))})

        # ------------------------------------------------ 複数選択・見える画面の編集
        elif path == "/api/move_many":
            ents = entities_by_uids(q.get("uids"))
            if not ents:
                self._json({"message": T("エンティティが選択されていません"), "uids": []})
                return
            dbeat = float(q.get("dbeat", 0))
            dtrack = int(float(q.get("dtrack", 0)))
            # 一番左が0拍より前、上下がトラックの外に出ないように、まとめて動かせる量に抑える
            dbeat = max(dbeat, -min(e.beat for e in ents))
            dtrack = max(min(dtrack, remix.track_count - 1 - max(e.track for e in ents)), -min(e.track for e in ents))
            if abs(dbeat) < 1e-9 and dtrack == 0:
                self._json({"message": T("動かせません"), "uids": [e.uid for e in ents]})
                return
            push_undo()
            for e in ents:
                e.beat = max(0.0, snap_beat(e.beat + dbeat))
                e.track += dtrack
            remix.entities.sort(key=lambda x: (x.beat, x.track))
            remix.dirty = True
            first = min(ents, key=lambda x: (x.beat, x.track))
            self._json({"message": T("{0}個を移動。先頭は拍{1}、トラック{2}", len(ents), bshow(first.beat), first.track + 1),
                        "uids": [e.uid for e in ents]})

        elif path == "/api/set_width":
            ents = entities_by_uids(q.get("uid"))
            if not ents:
                self._json({"message": T("エンティティが選択されていません")})
                return
            e = ents[0]
            if not is_stretchable(db.resolve(e.datamodel)):
                self._json({"message": T("このエンティティは伸縮できません")})
                return
            push_undo()
            e.width = max(snap_beat(float(q.get("width", e.width))), 1 / 48)
            remix.dirty = True
            self._json({"message": T("長さ{0}拍", bshow(e.width))})

        elif path == "/api/delete_many":
            ents = entities_by_uids(q.get("uids"))
            if not ents:
                self._json({"message": T("エンティティが選択されていません")})
                return
            push_undo()
            ids = {id(e) for e in ents}
            remix.entities = [e for e in remix.entities if id(e) not in ids]
            remix.dirty = True
            self._json({"message": T("{0}個を削除しました", len(ents))})

        elif path == "/api/copy":
            ents = entities_by_uids(q.get("uids"))
            self._json({"data": editing.entities_to_clip(ents),
                        "message": T("{0}個をコピーしました", len(ents)) if ents else T("エンティティが選択されていません")})

        elif path == "/api/track_count":
            n = max(1, min(int(float(q.get("n", remix.track_count))), 20))
            used = max((e.track for e in remix.entities), default=-1) + 1
            if n < used:
                self._json({"message": T("トラック{0}にエンティティがあるので、{0}より減らせません", used),
                            "track_count": remix.track_count})
                return
            push_undo()
            remix.track_count = n
            remix.dirty = True
            self._json({"message": T("トラックは{0}本です", n), "track_count": n})

        elif path == "/api/beat_times":
            # 再生位置の表示用: 拍 from から0.25拍ごとの「from からの秒」
            start = float(q.get("from", 0))
            base = remix.tempo.beats_to_seconds(start)
            end = max(remix.end_beat(), start) + 64
            steps = min(int((end - start) / 0.25) + 1, 40000)
            self._json({"from": start, "step": 0.25,
                        "secs": [round(remix.tempo.beats_to_seconds(start + i * 0.25) - base, 5)
                                 for i in range(steps)]})

        elif path == "/api/icon":
            game = db.games.get(q.get("game", ""))
            icon = os.path.join(game["_dir"], "icon.png") if game else None
            if icon and os.path.isfile(icon):
                with open(icon, "rb") as f:
                    self._send(200, f.read(), "image/png", {"Cache-Control": "max-age=86400"})
            else:
                self._send(404, b"", "text/plain")

        elif path == "/api/entity_text":
            ents = entities_by_uids(q.get("uid"))
            if not ents:
                self._json({"message": T("エンティティが選択されていません")})
                return
            e = ents[0]
            obj = db.resolve(e.datamodel)
            if not ((obj and obj.get("type") == "subtitleEntity") or "subtitle" in (e.extra or {})):
                self._json({"message": T("文字を入れられるのは字幕のエンティティだけです")})
                return
            push_undo()
            e.extra = dict(e.extra or {})
            e.extra["subtitle"] = q.get("text", "")
            e.extra.setdefault("subtitleType", obj.get("subtitleType", "subtitle") if obj else "subtitle")
            remix.dirty = True
            self._json({"message": T("字幕の文字を「{0}」にしました", q.get("text", ""))})

        elif path == "/api/waveform":
            self._json(music_waveform())

        # ------------------------------------------------ メトロノームと拍子
        elif path == "/api/metronome":
            on = q.get("on", "1") == "1"
            settings["metronome"] = on
            save_settings()
            self._json({"message": T("メトロノーム、オン。再生で拍ごとに鳴ります(書き出しには入りません)") if on
                        else T("メトロノーム、オフ"), "metronome": on})

        elif path == "/api/timesig":
            beat = max(0.0, snap_beat(q.get("beat", 0)))
            div = max(1, min(int(float(q.get("divisions", 4))), 64))
            unit = int(float(q.get("unit", 4)))
            if unit not in (2, 4, 8, 16):
                unit = 4
            push_undo()
            sigs = [x for x in remix.time_signatures if abs(float(x.get("beat", 0)) - beat) > 1e-6]
            sigs.append({"beat": beat, "divisions": div, "beatUnit": unit})
            remix.time_signatures = editing.renumber_signatures(sigs)
            remix.dirty = True
            self._json({"message": T("拍{0}から{1}/{2}拍子にしました", bshow(beat), div, unit)})

        elif path == "/api/timesig_delete":
            beat = float(q.get("beat", 0))
            sigs = [x for x in remix.time_signatures if abs(float(x.get("beat", 0)) - beat) > 1e-6]
            if len(sigs) == len(remix.time_signatures):
                self._json({"message": T("その拍に拍子はありません")})
                return
            push_undo()
            remix.time_signatures = editing.renumber_signatures(sigs)
            remix.dirty = True
            self._json({"message": T("拍{0}の拍子を消しました", bshow(beat))})

        # ------------------------------------------------ 保存したパターン
        elif path == "/api/pattern_delete":
            ok = editing.delete_pattern(db, q.get("id", ""))
            self._json({"message": T("保存したパターンを削除しました") if ok
                        else T("削除できるのはRemixVoiceで保存したパターンだけです")})

        elif path == "/api/pattern_rename":
            ok = editing.rename_pattern(db, q.get("id", ""), q.get("name", ""))
            self._json({"message": T("名前を変えました") if ok
                        else T("名前を変えられるのはRemixVoiceで保存したパターンだけです")})

        elif path == "/api/undo":
            if not undo_stack:
                self._json({"message": T("これ以上戻れません")})
                return
            redo_stack.append(snapshot())
            restore(undo_stack.pop())
            bump_version()
            self._json({"message": T("元に戻しました。エンティティ{0}個", len(remix.entities))})

        elif path == "/api/redo":
            if not redo_stack:
                self._json({"message": T("やり直すものがありません")})
                return
            undo_stack.append(snapshot())
            restore(redo_stack.pop())
            bump_version()
            self._json({"message": T("やり直しました。エンティティ{0}個", len(remix.entities))})

        elif path == "/api/status":
            end = remix.end_beat()
            sec = remix.tempo.beats_to_seconds(end)
            svs = sorted(getattr(remix, "sfx_volumes", []), key=lambda v: v.get("beat", 0))
            mvs = sorted(remix.music_volumes, key=lambda v: v.get("beat", 0))
            vol_msg = ""
            if svs:
                vol_msg += T("。効果音の音量変更: ") + T("、").join(
                    T("拍{0}から{1}パーセント", f"{v['beat']:g}", v['volume']) for v in svs)
            if mvs:
                vol_msg += T("。音楽の音量変更: ") + T("、").join(
                    T("拍{0}から{1}パーセント", f"{v['beat']:g}", v.get('volume', 100)) for v in mvs)
            msg = T("エンティティ{0}個。長さ{1}拍、約{2}秒。開始テンポ{3}。音楽は{4}",
                    len(remix.entities), f"{end:g}", f"{sec:.1f}", f"{remix.tempo.changes[0].bpm:g}",
                    remix.music_name or T("なし")) + vol_msg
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
            nm = T(names[ratio]) if ratio in names else f"{ratio}%"
            unit = T("8分音符") if div >= 1.0 else T("16分音符")
            self._json({"message": T("拍{0}から{1}、{2}単位にしました", f"{beat:g}", nm, unit)})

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
                self._json({"message": T("拍{0}から{1}拍かけてテンポ{2}に変化させます", f"{beat:g}", f"{width:g}", f"{bpm:g}")})
            else:
                self._json({"message": T("拍{0}からテンポ{1}にしました", f"{beat:g}", f"{bpm:g}")})

        elif path == "/api/tempo_delete":
            beat = float(q.get("beat", -1))
            if len(remix.tempo.changes) <= 1:
                self._json({"message": T("最後のテンポは削除できません")})
                return
            push_undo()
            remix.tempo.changes = [t for t in remix.tempo.changes if abs(t.beat - beat) > 1e-6]
            remix.tempo.sort()
            remix.dirty = True
            self._json({"message": T("拍{0}のテンポ変更を削除しました", f"{beat:g}")})

        elif path == "/api/music_trim":
            if remix.music_bytes is None:
                self._json({"message": T("音楽が読み込まれていません")})
                return
            silence = music_analysis.get("silence", 0.0)
            if silence < 0.05:
                self._json({"message": T("先頭の無音はほぼありません")})
                return
            remix.music_trim_sec = silence
            remix.dirty = True
            bump_version()
            self._json({"message": T("先頭の無音{0}秒をカットしました。開始位置(拍{1})はそのままです",
                                     f"{silence:.2f}", f"{beat_of(remix.music_start_sec):g}")})

        elif path == "/api/music_untrim":
            remix.music_trim_sec = 0.0
            remix.dirty = True
            bump_version()
            self._json({"message": T("無音カットを解除しました。音楽ファイルの先頭から鳴ります")})

        elif path == "/api/music_apply_bpm":
            bpm = music_analysis.get("bpm")
            if not bpm:
                self._json({"message": T("検出されたテンポがありません。先に音楽を読み込んでください")})
                return
            push_undo()
            remix.tempo.changes[0].bpm = bpm
            remix.tempo.sort()
            remix.dirty = True
            self._json({"message": T("開始テンポを{0}にしました", f"{bpm:g}")})

        elif path == "/api/music_start":
            if "beat" in q:
                b = float(q.get("beat", 0))
                remix.music_start_sec = remix.tempo.beats_to_seconds(b)
                unit = T("拍{0}(約{1}秒)", f"{b:g}", f"{remix.music_start_sec:.2f}")
            else:
                remix.music_start_sec = float(q.get("sec", 0))
                unit = T("{0}秒(拍{1})", f"{remix.music_start_sec:g}", f"{beat_of(remix.music_start_sec):g}")
            remix.dirty = True
            bump_version()
            trim = getattr(remix, "music_trim_sec", 0.0)
            extra = T("。先頭の無音カット{0}秒はそのままです", f"{trim:.2f}") if trim > 0 else ""
            self._json({"message": T("音楽開始位置を{0}にしました", unit) + extra})

        elif path == "/api/volume_delete":
            beat = float(q.get("beat", -1))
            push_undo()
            remix.music_volumes = [m for m in remix.music_volumes
                                   if abs(m.get("beat", 0) - beat) > 1e-6]
            remix.dirty = True
            self._json({"message": T("拍{0}の音楽音量変更を削除しました", f"{beat:g}")})

        elif path == "/api/sfxvolume_delete":
            beat = float(q.get("beat", -1))
            push_undo()
            remix.sfx_volumes = [v for v in getattr(remix, "sfx_volumes", [])
                                 if abs(v.get("beat", 0) - beat) > 1e-6]
            remix.dirty = True
            self._json({"message": T("拍{0}の効果音音量変更を削除しました", f"{beat:g}")})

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
            self._json({"message": T("拍{0}から効果音の音量を{1}パーセントにしました", f"{beat:g}", vol)})

        elif path == "/api/sfxvolume_clear":
            push_undo()
            remix.sfx_volumes = []
            remix.dirty = True
            self._json({"message": T("効果音の音量変更をすべて取り消しました")})

        elif path == "/api/volume":
            vol = int(float(q.get("vol", 100)))
            beat = float(q.get("beat", 0))
            push_undo()
            remix.music_volumes = [m for m in remix.music_volumes
                                   if abs(m.get("beat", 0) - beat) > 1e-6]
            remix.music_volumes.append({"beat": beat, "width": 0.0, "volume": vol})
            remix.dirty = True
            self._json({"message": T("拍{0}から音楽音量{1}%にしました", f"{beat:g}", vol)})

        elif path == "/api/save":
            import tempfile
            tmp = tempfile.mktemp(suffix=".rhre3")
            fn = safe_filename(urllib.parse.unquote(q.get("name", "")), "remix", "rhre3")
            remix.save(tmp)
            # save() は書き出し先を「開いているファイル」として覚えるが、ここでの書き出し先は
            # 受け渡し用の一時ファイル。画面に出す名前が tmp…… になってしまうので付け直す
            remix.file_path = fn
            with open(tmp, "rb") as f:
                data = f.read()
            os.unlink(tmp)
            self._send(200, data, "application/octet-stream",
                       {"Content-Disposition": "attachment; filename=\"remix.rhre3\"; filename*=UTF-8''"
                                              + urllib.parse.quote(fn)})

        elif path == "/api/autosave_restore":
            found = autosave["found"]
            if not found or not os.path.exists(AUTOSAVE_FILE):
                self._json({"message": T("前回の続きは見つかりませんでした")})
                return
            missing = remix.load(AUTOSAVE_FILE)
            warm_music()
            # 控えのファイル名が「開いているファイル」になってしまわないよう、元の名前に戻す
            remix.file_path = found.get("path") or None
            undo_stack.clear()
            redo_stack.clear()
            bump_version()
            autosave["found"] = None
            autosave["saved_version"] = state_version[0]
            m = T("前回の続きを復元しました。エンティティ{0}個", len(remix.entities))
            if missing:
                m += T("。{0}個は見つからずスキップ", len(missing))
            m += fixed_widths_note()
            self._json({"message": m})

        elif path == "/api/autosave_discard":
            autosave_clear()
            self._json({"message": T("前回の続きを消しました")})

        elif path == "/api/volume_norm":
            on = q.get("on", "1") == "1"
            audio.normalize = on
            settings["volume_normalize"] = on
            save_settings()
            audio.cache_clear()
            preview_cache.clear()
            render_cache["version"] = -1
            self._json({"message": T("GBAのゲームの音量を上げます") if on else T("GBAのゲームの音量を上げません(素材そのまま)")})

        elif path == "/api/object_langs":
            # いま選んでいるパターン(オブジェクト)を基準に、その言語版一覧を返す。
            # ゲーム一覧のカーソルではなくパターン自身を見る。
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
            branch = q.get("branch", current_branch())
            branch = branch if branch in rv.SFX_BRANCHES else "master"
            if db_setup["state"] != "running":
                _db_set("running", 0, T("準備しています"))
                threading.Thread(target=download_database, args=(branch,), daemon=True).start()
            self._json({"message": T("効果音データベース{0}のダウンロードを始めました。回線によっては10分以上かかります。"
                                     "進み具合は読み上げでお知らせします。", T(BRANCH_JA[branch]))})

        elif path == "/api/db_info":
            n = sum(1 for g in db.games.values() if not g.get("_custom"))
            self._json({"branch": current_branch(), "version": db.version, "games": n,
                        "ready": {b: branch_ready(b) for b in rv.SFX_BRANCHES},
                        "text": T("いま使っている効果音データベース: {0}、第{1}版、{2}ゲーム",
                                  T(BRANCH_JA[current_branch()]), db.version, n)})

        elif path == "/api/db_switch":
            branch = q.get("branch", "master")
            if branch not in rv.SFX_BRANCHES:
                self._json({"message": T("そのブランチはありません")})
            elif branch == current_branch():
                self._json({"message": T("もう{0}を使っています", T(BRANCH_JA[branch]))})
            elif not branch_ready(branch):
                self._json({"message": T("{0}はまだ取得していません。「最新にする」で取得してください", T(BRANCH_JA[branch])),
                            "need_download": True})
            else:
                rv.set_sfx_root(rv.sfx_root_for(branch))
                save_branch(branch)
                reload_database()
                n = sum(1 for g in db.games.values() if not g.get("_custom"))
                self._json({"message": T("{0}に切り替えました。第{1}版、{2}ゲームです", T(BRANCH_JA[branch]), db.version, n),
                            "reload": True})

        elif path == "/api/db_progress":
            self._json(dict(db_setup))

        elif path == "/api/ping":
            last_ping[0] = time.time()
            self._json({"ok": True})

        elif path == "/api/about":
            csize, cfiles = preview_dir_size()
            notes = []
            if not HAS_FFMPEG:
                notes.append(T(
                    "ffmpegが見つかりません。テンポに合わせて伸縮する効果音は、"
                    "ピッチを保つかわりに再生速度を変える方式(RHRE本家のMac版と同じ)で鳴ります。"
                    "動画の書き出しも使えません。"
                    "ターミナルで brew install ffmpeg を実行すると本来の音になります。"))
            if db.version >= 0:
                dbver = T("{0}第{1}版", T(BRANCH_JA[current_branch()]), db.version)
            else:
                dbver = T("版数不明")
            if getattr(db, "missing", False):
                notes.insert(0, T("効果音データベースがまだありません。"
                                  "下の「効果音データベース」の項目からダウンロードしてください。"))
            self._json({
                "db_missing": bool(getattr(db, "missing", False)),
                "name": APP_NAME, "version": APP_VERSION,
                "text": T("{0} バージョン{1}。{2}。効果音データベース{3}、{4}ゲーム。試聴キャッシュ{5}({6}ファイル)。ffmpeg: {7}。",
                          APP_NAME, APP_VERSION, T(APP_DESC), dbver, len(sorted_games()),
                          human_size(csize), cfiles, T("あり") if HAS_FFMPEG else T("なし")),
                "notes": notes,
                "ffmpeg": bool(HAS_FFMPEG),
            })

        elif path == "/api/cache_info":
            total, n = preview_dir_size()
            self._json({"bytes": total, "files": n,
                        "text": T("試聴キャッシュ {0}({1}ファイル)。上限{2}",
                                  human_size(total), n, human_size(PREVIEW_LIMIT_BYTES))})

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
            self._json({"message": T("試聴キャッシュを{0}分消しました。次の試聴は少し時間がかかります", human_size(removed))})

        elif path == "/api/sfx_lang":
            lang = q.get("lang", "ja")
            settings["sfx_lang"] = lang if lang in LANG_JA else "ja"
            save_settings()
            build_variants()
            self._json({"message": T("効果音の言語を{0}版優先にしました。その言語版が無いゲームは日本語版か英語版になります",
                                     T(LANG_JA[settings["sfx_lang"]]))})

        elif path == "/api/auto_select":
            on = q.get("on", "1") == "1"
            settings["auto_select"] = on
            save_settings()
            self._json({"message": T("カーソル位置のエンティティを自動選択します") if on
                        else T("自動選択をやめました。角括弧キーで選択してください")})

        elif path == "/api/order_mode":
            mode = q.get("mode", "name")
            settings["order_mode"] = "play" if mode == "play" else "name"
            save_settings()
            self._json({"message": T("ゲームを登場順に並べました") if settings["order_mode"] == "play" else T("ゲームを名前順に並べました")})

        elif path == "/api/show_cues":
            settings["show_cues"] = q.get("on") == "1"
            save_settings()
            self._json({"message": T("単音キューも表示します") if settings["show_cues"] else T("パターンだけを表示します")})

        elif path == "/api/name_lang":
            lang = q.get("lang", "ja")
            settings["name_lang"] = "en" if lang == "en" else "ja"
            save_settings()
            self._json({"message": T("ゲーム名を英語表示にしました") if settings["name_lang"] == "en"
                        else T("ゲーム名を日本語表示にしました")})

        elif path == "/api/i18n":
            self._json({"lang": settings.get("ui_lang", "ja"),
                        "table": I18N_EN if settings.get("ui_lang") == "en" else {}})

        elif path == "/api/ui_lang":
            lang = "en" if q.get("lang") == "en" else "ja"
            settings["ui_lang"] = lang
            settings["name_lang"] = lang
            save_settings()
            self._json({"message": T("画面の言語を英語にしました") if lang == "en" else T("画面の言語を日本語にしました")})

        elif path == "/api/new":
            globals()["remix"] = Remix(db)
            undo_stack.clear()
            redo_stack.clear()
            bump_version()
            self._json({"message": T("新規リミックス。テンポ120から始まります")})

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
                    buf = audio.music_audio(remix)
                    if buf is None:
                        self._json({"message": T("この音楽ファイルはデコードできませんでした")})
                    else:
                        silence = detect_leading_silence(buf)
                        bpm, conf = detect_bpm(buf, start_sec=silence)
                        music_analysis["silence"] = silence
                        music_analysis["bpm"] = bpm
                        music_analysis["conf"] = conf
                        msg = T("音楽を読み込みました。{0}、{1}秒。", remix.music_name, f"{len(buf) / SAMPLE_RATE:.1f}")
                        if silence >= 0.05:
                            msg += T("先頭に{0}秒の無音があります。", f"{silence:.2f}")
                        else:
                            msg += T("先頭の無音はほぼありません。")
                        if bpm:
                            msg += T("推定テンポは{0}です。下のボタンで適用できます。", f"{bpm:g}")
                        else:
                            msg += T("テンポは検出できませんでした。")
                        # RHREはmp3・ogg・wavしか読めない。そのまま入れると相手側で開けないので知らせる
                        if os.path.splitext(remix.music_name or "")[1].lower() not in RHRE_MUSIC_EXTS:
                            msg += T("この形式はRHREやRHREfreshでは開けないので、"
                                     "保存するときにmp3へ変換して入れます。")
                        self._json({"message": msg})

                elif path == "/api/paste":
                    nodes = editing.clip_to_nodes(body.decode("utf-8", "replace"))
                    if not nodes:
                        self._json({"message": T("貼り付けられるパターンがありません"), "uids": []})
                    else:
                        beat = snap_beat(q.get("beat", 0))
                        push_undo()
                        added = editing.place_nodes(remix, db, nodes, beat)
                        bump_version()
                        self._json({"message": T("{0}個を貼り付けました。拍{1}から", len(added), bshow(beat)),
                                    "uids": [e.uid for e in added]})

                elif path == "/api/pattern_save":
                    ents = entities_by_uids(q.get("uids"))
                    if not ents:
                        self._json({"message": T("パターンにするエンティティが選択されていません")})
                    else:
                        name = body.decode("utf-8", "replace").strip() or q.get("name", "")
                        pid = editing.save_pattern(name, ents)
                        self._json({"message": T("{0}個を保存パターン「{1}」にしました。ゲーム一覧の最後の「保存したパターン」から置けます",
                                                 len(ents), name or T("名前なし")), "id": pid})

                elif path == "/api/open":
                    import tempfile
                    tmp = tempfile.mktemp(suffix=".rhre3")
                    with open(tmp, "wb") as f:
                        f.write(body)
                    try:
                        missing = remix.load(tmp)
                        # 一時ファイルの名前ではなく、選んだファイルの名前を覚えておく(保存欄と自動保存に使う)
                        remix.file_path = q.get("name") or None
                        warm_music()
                        undo_stack.clear()
                        redo_stack.clear()
                        bump_version()
                        m = T("開きました。エンティティ{0}個", len(remix.entities))
                        if missing:
                            m += T("。{0}個は見つからずスキップ", len(missing))
                        m += fixed_widths_note()
                        self._json({"message": m})
                    finally:
                        os.unlink(tmp)

                else:
                    self._send(404, b"not found", "text/plain")
        except BrokenPipeError:
            pass
        except Exception as ex:
            try:
                self._send(500, json.dumps({"message": T("エラー: ") + str(ex)}, ensure_ascii=False).encode("utf-8"))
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
    # 開発版(dev)を使うことにしていて、取得済みならそちらを読む
    if saved_branch() == "dev" and branch_ready("dev"):
        rv.set_sfx_root(rv.sfx_root_for("dev"))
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
            warm_music()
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
        print("エラー: 空きポートが見つかりません。パソコンを再起動してから試してください。")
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

        for _sig in [getattr(signal, n) for n in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, n)]:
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
