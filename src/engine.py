#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RHRE Access の効果音データベースと、音を作るエンジン。
RHREの効果音データベース(~/.rhre3/sfx/master)とファイル形式(.rhre3)に互換。
macOS・Windows・Linux で動く。依存: numpy、soundfile(ffmpegは任意)
"""

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
import wave
import zipfile
from dataclasses import dataclass, field

try:
    import numpy as np
except ImportError:
    print("numpyがありません。RHRE Accessの起動用ファイルから起動してください。 / numpy is missing. Start RHRE Access with its launcher.")
    sys.exit(1)

try:
    import soundfile as _soundfile
except ImportError:
    _soundfile = None

def app_data_dir(name):
    """アプリのデータを置く場所(OSごとの作法に合わせる)"""
    if sys.platform == "darwin":
        return os.path.expanduser(os.path.join("~/Library/Application Support", name))
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~/AppData/Roaming"), name)
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), name)


def app_cache_dir(name):
    """消えても作り直せるデータの置き場所"""
    if sys.platform == "darwin":
        return os.path.expanduser(os.path.join("~/Library/Caches", name))
    if os.name == "nt":
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local"), name, "Cache")
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), name)


def move_old_app_dirs():
    """以前の名前(RemixVoice)のデータとキャッシュを、新しい名前の場所へ移す。
    以前の RemixVoice がまだ動いているときは、何もしない。"""
    import urllib.request
    for new, old in ((app_data_dir("RHRE Access"), app_data_dir("RemixVoice")),
                     (app_cache_dir("RHRE Access"), app_cache_dir("RemixVoice"))):
        if not os.path.isdir(old) or os.path.exists(new):
            continue
        try:
            with open(os.path.join(old, "url.txt"), encoding="utf-8") as f:
                urllib.request.urlopen(f.read().strip(), timeout=3).close()
            return      # まだ動いている
        except Exception:
            pass
        try:
            os.makedirs(os.path.dirname(new), exist_ok=True)
            os.rename(old, new)
            for name in ("url.txt", "remixvoice.pid"):
                try:
                    os.remove(os.path.join(new, name))
                except OSError:
                    pass
        except OSError:
            pass


# RHRE本家・RHRE Accessの置き場所 ~/.rhre3 と、
# RHREfresh(旧RHRE Advance)の置き場所 ~/.rhrefresh(Linuxは ~/.config/RHREfresh)。
# RHREfresh 4.0.1 からは Mac では ~/Library/Application Support/RHREfresh、
# Windows では ~/AppData/Roaming/RHREfresh に移った。
# RHREfreshだけを使っている人でも、効果音をダウンロードし直さずに済むようにする。
RHRE_HOMES = [os.path.expanduser("~/.rhre3"),
              os.path.expanduser("~/.rhrefresh"),
              os.path.expanduser("~/Library/Application Support/RHREfresh"),
              os.path.expanduser("~/AppData/Roaming/RHREfresh"),
              os.path.expanduser("~/.config/RHREfresh")]


def _pick_sfx_root():
    """games フォルダがある最初の場所を使う。どこにも無ければ ~/.rhre3(ダウンロード先)"""
    for home in RHRE_HOMES:
        cand = os.path.join(home, "sfx", "master")
        if os.path.isdir(os.path.join(cand, "games")):
            return cand
    # RHREfresh 4.0.1 は sfx/ の中に直接データベースを置く
    for home in RHRE_HOMES:
        cand = os.path.join(home, "sfx")
        if os.path.isdir(os.path.join(cand, "games")):
            return cand
    return os.path.join(RHRE_HOMES[0], "sfx", "master")


SFX_ROOT = _pick_sfx_root()
GAMES_DIR = os.path.join(SFX_ROOT, "games")
# ブランチごとの置き場所の親(例: ~/.rhre3/sfx)。RHREfresh 4.0.1 のデータベースを借りているときは
# そこにブランチのフォルダを作らず、RHRE Accessが取得するぶんは ~/.rhre3/sfx に入れる
SFX_PARENT = (os.path.dirname(SFX_ROOT) if os.path.basename(SFX_ROOT) in ("master", "dev")
              else os.path.join(RHRE_HOMES[0], "sfx"))
# 取得元のブランチ。master は安定版で、RHRE本体(読み上げ版)も同じ場所を使う。
# dev は新しいゲームや修正が先に入る開発版。RHRE本体(v3.20.6)はこの版を読めない
# (current.json の editor が v4.0.0 で、自分より新しい版だと起動時に止まる)うえ、
# 起動するたびに master へ戻してしまうので、dev は別のフォルダに置いて本体には触らせない。
SFX_BRANCHES = ("master", "dev")


def sfx_root_for(branch):
    return os.path.join(SFX_PARENT, "dev" if branch == "dev" else "master")


def set_sfx_root(root):
    """使う効果音データベースの場所を切り替える(次の SfxDatabase.load から効く)"""
    global SFX_ROOT, GAMES_DIR
    SFX_ROOT = root
    GAMES_DIR = os.path.join(root, "games")
CUSTOM_DIR = os.path.expanduser("~/.rhre3/customSounds")
# RHREfreshは自作ゲームを ~/.rhrefresh/customSounds に移すので、そちらも読む
CUSTOM_DIRS = [os.path.join(h, "customSounds") for h in RHRE_HOMES]
# 昔のGroove Pacなど、古いリミックスのIDを解決するためだけの互換フォルダ。
# ゲーム一覧や検索には出さず、保存済みファイルが鳴るようにするためだけに使う。
COMPAT_DIR = os.path.expanduser("~/.rhre3/compat_sounds")

# 効果音データベースの取得先。
# RHRE本家(chrislo27)は更新が止まっているため、有志が引き継いだ
# TheAlternateDoctor版を使う(リズム天国ミラクルスターズを含む)。
SFX_REPO = "https://github.com/TheAlternateDoctor/RHRE-database.git"
SFX_ZIP = "https://codeload.github.com/TheAlternateDoctor/RHRE-database/zip/refs/heads/master"


def sfx_zip_url(branch):
    return "https://codeload.github.com/TheAlternateDoctor/RHRE-database/zip/refs/heads/" + branch


def _find_ffmpeg():
    """ffmpegの実行ファイルを探す。
    Finderからアプリとして起動するとPATHが/usr/bin:/binだけになるので、
    Homebrewなどのよくある置き場所も自分で見に行く。"""
    import shutil
    found = shutil.which("ffmpeg")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/ffmpeg",      # Apple Silicon の Homebrew
                 "/usr/local/bin/ffmpeg",          # Intel の Homebrew
                 "/opt/local/bin/ffmpeg",          # MacPorts
                 "/usr/bin/ffmpeg"):
        if os.path.exists(cand) and os.access(cand, os.X_OK):
            return cand
    return None


FFMPEG = _find_ffmpeg()
HAS_FFMPEG = FFMPEG is not None
SAMPLE_RATE = 44100
SERIES_JA = {
    "tengoku": "リズム天国",
    "ds": "リズム天国ゴールド",
    "fever": "みんなのリズム天国",
    "megamix": "リズム天国 ザ・ベスト+",
    "groove": "リズム天国ミラクルスターズ",
    "side": "サイドゲーム",
    "other": "その他",
}


def normalize(s):
    return unicodedata.normalize("NFKC", s).lower()


# ---------------------------------------------------------------- SFXデータベース

class SfxDatabase:
    def __init__(self):
        self.games = {}        # gameId -> game dict
        self.objects = {}      # full object id -> (game, obj)
        self.deprecated = {}   # old id -> new id
        self.aliases = {}      # gameId -> 検索用の別名(日本語名など)
        self.obj_dir = {}      # 互換オブジェクトID -> 音源フォルダ(一覧には出さない)
        self.version = -1
        self.missing = False

    def load(self, required=True):
        """効果音データベースを読み込む。
        required=False なら、見つからなくても終了せず空のまま返す
        (アプリ版は起動後に画面からダウンロードできるようにするため)。
        読み直すとき(ブランチの切り替えなど)のために、前の内容はここで空にする。"""
        self.games = {}
        self.objects = {}
        self.deprecated = {}
        self.aliases = {}
        self.obj_dir = {}
        self.version = -1
        _DURATION_DB[0] = self
        self.missing = not os.path.isdir(GAMES_DIR)
        if self.missing:
            if required:
                print("エラー: 効果音データベースが見つかりません: " + GAMES_DIR)
                print("先にRHRE本体を一度起動してデータベースをダウンロードしてください。")
                sys.exit(1)
            print("効果音データベースがまだありません: " + GAMES_DIR)
            return 0
        cur = os.path.join(SFX_ROOT, "current.json")
        if os.path.exists(cur):
            try:
                self.version = json.load(open(cur)).get("v", -1)
            except Exception:
                pass
        count = 0
        # 公式データベース → カスタム(customSounds) → 効果音パック(compat_sounds) の順に読む。
        # カスタム側に公式と同じIDのゲームがあっても、中身を混ぜたり公式を置き換えたりはしない。
        # そのゲームはそのまま「カスタム」として別に並べる(一覧・選択用のIDだけ分ける)。
        # 音のIDは data.json のまま。同じIDの音は先に読んだほう(公式)が鳴るので、
        # 前に作ったリミックスの鳴り方は変わらない。
        roots = [(GAMES_DIR, False)]
        roots += [(d, True) for d in CUSTOM_DIRS + [COMPAT_DIR] if os.path.isdir(d)]
        for root, custom in roots:
            for gid in sorted(os.listdir(root)):
                gdir = os.path.join(root, gid)
                path = os.path.join(gdir, "data.json")
                if not os.path.exists(path):
                    continue
                try:
                    text = open(path, encoding="utf-8").read()
                    # 一部のファイルはコメント付きJSONなので取り除く
                    text = re.sub(r'^\s*//.*$', '', text, flags=re.M)
                    data = json.loads(text)
                except Exception:
                    continue
                real_id = data["id"]      # 音のIDに使われている本来のゲームID
                # 同じカスタムゲームが2つのフォルダにあるとき(RHREfreshが新しい場所へコピーしたものなど)は
                # 先に読んだほうだけを使う。別のゲームとして2つ並ぶと紛らわしいため
                if custom and self.games.get(real_id, {}).get("_custom"):
                    continue
                objects = []
                for obj in data.get("objects", []):
                    oid = obj["id"].replace("*", data["id"])
                    known = self.objects.get(oid)
                    if known is None:
                        obj = dict(obj)
                        obj["_fullId"] = oid
                        # パターンの中の音は「*」をゲームIDに置き換えて探すので、
                        # _game は data.json のゲームID(音のIDと同じ綴り)のままにする
                        obj["_game"] = data["id"]
                        if custom:
                            obj["_custom"] = True
                            self.obj_dir[oid] = gdir     # 音源はこのフォルダにある
                        self.objects[oid] = obj
                        for dep in obj.get("deprecatedIDs", []):
                            if custom:
                                self.deprecated.setdefault(dep, oid)
                            else:
                                self.deprecated[dep] = oid
                        known = obj
                    # 同じIDの音が先にあれば、その音をこのゲームにも並べる(鳴るのは先のほう)
                    objects.append(known)
                # 公式に同じIDのゲームがあるときは、一覧で指すためのIDだけ分ける
                key = real_id
                while key in self.games:
                    key = "custom-" + key
                data["id"] = key
                data["_realId"] = real_id
                data["_dir"] = gdir
                data["_custom"] = custom
                data["objects"] = objects
                self.games[key] = data
                count += 1
        return count

    def resolve(self, oid):
        if oid in self.objects:
            return self.objects[oid]
        if oid in self.deprecated:
            return self.objects.get(self.deprecated[oid])
        return None

    def sound_path(self, cue_id):
        game, _, name = cue_id.partition("/")
        gdir = (self.obj_dir.get(cue_id)
                or self.games.get(game, {}).get("_dir")
                or os.path.join(GAMES_DIR, game))
        base = os.path.join(gdir, name)
        for ext in (".ogg", ".wav", ".mp3"):
            if os.path.exists(base + ext):
                return base + ext
        return None

    def search(self, query, limit=30):
        """ゲーム名・パターン名で検索。プレース可能なオブジェクトを返す"""
        q = normalize(query)
        words = q.split()
        results = []
        for game in self.games.values():
            gname = (normalize(game.get("name", "")) + " " + normalize(game.get("group", ""))
                     + " " + normalize(self.aliases.get(game["id"], "")))
            # 日本語音声版を優先、次にグループ標準版
            lang = game.get("language") or ""
            pref = 0 if lang == "ja" else (1 if game.get("groupDefault") else (2 if lang in ("", "en") else 3))
            for obj in game["objects"]:
                if obj["type"] == "musicDistortEntity":
                    continue
                text = gname + " " + normalize(obj.get("name", ""))
                if all(w in text for w in words):
                    results.append((pref, obj))
        results.sort(key=lambda x: x[0])
        return [o for _, o in results[:limit]]


# ---------------------------------------------------------------- テンポマップ

@dataclass
class TempoChange:
    beat: float
    bpm: float
    width: float = 0.0  # 緩やかな変化(未対応、保存互換のため保持)
    swing_ratio: int = 50
    swing_division: float = 1.0


class TempoMap:
    def __init__(self):
        self.changes = [TempoChange(0.0, 120.0)]

    @staticmethod
    def _in_order(ch):
        return all(ch[i].beat <= ch[i + 1].beat for i in range(len(ch) - 1))

    def sort(self):
        """拍順に並べ直す(テンポを足したり消したりした側だけが呼ぶ)。

        その場で並べ替えない(changes.sort()を使わない)のには理由がある。
        Pythonのlist.sort()は並べ替えている間そのリストを空にするので、
        同じ瞬間に別のしごと(アンドゥ用の控え・自動保存・再生用の写し)が
        テンポの一覧を読むと『1つも無い』ように見えてしまう。
        それが控えや保存ファイルに入ると、設定したテンポ変更が全部消える。
        並べ替えが要るときだけ、新しい一覧を作って差し替える。"""
        ch = self.changes
        if not ch:
            self.changes = [TempoChange(0.0, 120.0)]
        elif not self._in_order(ch):
            self.changes = sorted(ch, key=lambda t: t.beat)

    def ordered(self):
        """読む側が使う一覧。共有の一覧には手を触れない(上のsortの説明のとおり)"""
        ch = self.changes
        if not ch:
            return [TempoChange(0.0, 120.0)]
        if not self._in_order(ch):
            return sorted(ch, key=lambda t: t.beat)
        return ch

    @staticmethod
    def _swing_to_linear(beat_rel, ratio, period):
        """スイングの拍位置を実際の再生拍に変換(RHRE SwingUtils準拠)。
        period拍を1周期とし、前半を伸ばし後半を縮めて『タッカ・タッカ』にする。"""
        if period <= 0 or beat_rel <= 0:
            return beat_rel
        base = int(beat_rel / period + 1e-9)
        alpha = (beat_rel - base * period) / period  # 周期内の位置 0..1
        if alpha <= 0.5:
            lin = 2 * ratio * alpha
        else:
            lin = 2 * (alpha - 0.5) * (1 - ratio) + ratio
        return (base + lin) * period

    def _apply_swing(self, beat):
        """beatが属するテンポ区間のスイング設定を適用した実再生拍を返す"""
        changes = self.ordered()
        ch = changes[0]
        for c in changes:
            if c.beat <= beat + 1e-9:
                ch = c
            else:
                break
        if ch.swing_ratio <= 50:  # ストレート(スイングなし)
            return beat
        ratio = min(max(ch.swing_ratio / 100.0, 0.5001), 0.9999)
        period = ch.swing_division if ch.swing_division > 0 else 1.0
        return ch.beat + self._swing_to_linear(beat - ch.beat, ratio, period)

    def beats_to_seconds(self, beat):
        # スイングを効かせるため、拍を実際の再生位置に変換してから秒に直す
        return self._linear_beats_to_seconds(self._apply_swing(beat))

    @staticmethod
    def _ramp_seconds(beat_width, start_bpm, end_bpm):
        """テンポが直線的に変化する区間の所要秒数(RHRE getSecondsDuration準拠)"""
        return ((2 * beat_width) / (start_bpm + end_bpm)) * 60.0

    def _linear_beats_to_seconds(self, beat):
        """拍→秒。テンポ変更にwidth(緩やかな変化の長さ)があれば直線補間する。"""
        changes = self.ordered()
        sec = 0.0
        prev = changes[0]
        prev_bpm = prev.bpm   # 直前区間の一定テンポ
        if beat <= prev.beat:
            return beat * 60.0 / prev.bpm

        sec = prev.beat * 60.0 / prev.bpm
        pos = prev.beat       # 秒数を積算済みの拍位置
        for ch in changes[1:] + [None]:
            # prevの区間: [pos, 次の変更点 or beat] まで。prev.widthぶんは前テンポからの傾斜。
            seg_end = beat if ch is None or beat <= ch.beat else ch.beat
            # 傾斜部分(prev.beat〜prev.beat+prev.width)
            ramp_end = prev.beat + max(prev.width, 0.0)
            if prev.width > 0 and pos < ramp_end:
                r_end = min(seg_end, ramp_end)
                if r_end > pos:
                    # 傾斜の途中で終わる場合、その時点のテンポまでで計算する
                    frac = (r_end - prev.beat) / prev.width
                    bpm_at_r = prev_bpm + (prev.bpm - prev_bpm) * min(max(frac, 0.0), 1.0)
                    bpm_at_pos = prev_bpm + (prev.bpm - prev_bpm) * min(max((pos - prev.beat) / prev.width, 0.0), 1.0)
                    sec += self._ramp_seconds(r_end - pos, bpm_at_pos, bpm_at_r)
                    pos = r_end
            # 一定テンポ部分
            if seg_end > pos:
                sec += (seg_end - pos) * 60.0 / prev.bpm
                pos = seg_end
            if ch is None or beat <= ch.beat:
                return sec
            prev_bpm = prev.bpm
            prev = ch
            pos = ch.beat
        return sec

    def bpm_at(self, beat):
        """その拍のテンポ。緩やかな変化(width>0)の途中なら直線補間した値を返す。"""
        changes = self.ordered()
        prev_bpm = changes[0].bpm
        cur = changes[0]
        for ch in changes:
            if ch.beat <= beat + 1e-9:
                prev_bpm = cur.bpm if ch is not cur else prev_bpm
                cur = ch
            else:
                break
        if cur.width > 0 and cur.beat <= beat < cur.beat + cur.width:
            frac = (beat - cur.beat) / cur.width
            return prev_bpm + (cur.bpm - prev_bpm) * min(max(frac, 0.0), 1.0)
        return cur.bpm


# ---------------------------------------------------------------- リミックスモデル

_uid_counter = [0]


def _next_uid():
    _uid_counter[0] += 1
    return _uid_counter[0]


# RHRE本家・RHREfreshが読める音楽の形式。これ以外(m4a、flac、opusなど)を
# そのまま .rhre3 に入れると、RHRE側は「リミックスファイルが壊れています」と言って開けない。
# RHRE Access自身はffmpegで何でも読めるので、保存するときだけ変換する。
RHRE_MUSIC_EXTS = (".mp3", ".ogg", ".wav")


def music_for_rhre(data, name):
    """RHREでも開ける音楽に直して (バイト列, ファイル名) を返す。直せないときはそのまま返す。"""
    if not data:
        return data, name
    base, ext = os.path.splitext(name or "music")
    if ext.lower() in RHRE_MUSIC_EXTS:
        return data, name
    if not HAS_FFMPEG:
        return data, name
    src = tempfile.mktemp(suffix=ext or ".bin")
    with open(src, "wb") as f:
        f.write(data)
    try:
        for out_ext, codec in ((".mp3", ["-c:a", "libmp3lame", "-q:a", "2"]),
                               (".wav", ["-c:a", "pcm_s16le"])):
            dst = tempfile.mktemp(suffix=out_ext)
            try:
                subprocess.run([FFMPEG, "-v", "error", "-y", "-i", src, "-vn"] + codec + [dst],
                               check=True)
                with open(dst, "rb") as f:
                    return f.read(), base + out_ext
            except Exception:
                continue
            finally:
                try:
                    os.unlink(dst)
                except OSError:
                    pass
    finally:
        try:
            os.unlink(src)
        except OSError:
            pass
    return data, name


@dataclass
class RemixEntity:
    datamodel: str
    beat: float
    track: int
    width: float
    height: int = 1
    semitone: int = 0
    volume: int = 100
    stop_at_end: bool = False  # 終わりで音を止める(RHREのstopAtEnd)
    # RHRE Accessが使わない項目(字幕の文字、画像、プレイアロングの設定など)。保存時にそのまま書き戻す
    extra: dict = field(default_factory=dict)
    # ランダムキューの抽選を配置ごとに固定するためのシード(保存はしない)
    uid: int = field(default_factory=_next_uid)


class Remix:
    def __init__(self, db):
        self.db = db
        self.entities = []
        self.tempo = TempoMap()
        self.music_volumes = []  # [{beat, width, volume}] 音楽ファイル用
        self.sfx_volumes = []    # [{beat, volume}] 効果音全体用(RHRE Access独自)
        self.playback_start = 0.0
        self.music_start_sec = 0.0   # タイムライン上で音楽が鳴り始める秒(拍指定でもここに入る)
        self.music_trim_sec = 0.0    # 音楽ファイルの先頭を読み飛ばす秒(無音カット)
        self.track_count = 5
        self.music_bytes = None
        self.music_name = None
        self.file_path = None
        self.dirty = False
        # 拍子 [{beat, divisions, beatUnit, measure}]。RHREと同じ形で持つ
        self.time_signatures = []
        # RHRE Accessが使わないファイル全体の項目と、zipの中のその他のファイル(画像など)。そのまま書き戻す
        self.extra_tree = {}
        self.extra_files = {}

    # ---------- 追加/削除
    def add(self, obj, beat, track=0, width=None):
        if width is None:
            width = default_duration(obj)
        e = RemixEntity(obj["_fullId"], beat, track, width)
        self.entities.append(e)
        self.entities.sort(key=lambda x: (x.beat, x.track))
        self.dirty = True
        return e

    def entity_span(self, e):
        """エンティティが実際に占める拍数。等間隔は間隔×ステップ数"""
        obj = self.db.resolve(e.datamodel)
        if obj is not None and obj["type"] == "equidistant":
            cues = obj.get("cues", [])
            advances = sum(1 for i, p in enumerate(cues) if i > 0 and p.get("track", 0) == 0)
            return e.width * (advances + 1)
        return e.width

    def end_beat(self):
        return max((e.beat + self.entity_span(e) for e in self.entities), default=0.0)

    # ---------- 保存/読み込み (.rhre3互換)
    def save(self, path):
        # RHREでも開けるように、必要なら音楽の形式を直す(結果は覚えておいて何度も変換しない)
        music_bytes, music_name = self.music_bytes, self.music_name
        if music_bytes is not None:
            key = (len(music_bytes), music_name)
            if getattr(self, "_rhre_music_key", None) != key:
                self._rhre_music_key = key
                self._rhre_music = music_for_rhre(music_bytes, music_name)
            music_bytes, music_name = self._rhre_music
        # テンポの一覧はここで写し取る(書き出している最中に変わらないように)
        tempo_changes = self.tempo.ordered()
        tree = {
            "version": "v3.20.6",
            "databaseVersion": self.db.version,
            "playbackStart": self.playback_start,
            "musicStartSec": self.music_start_sec - self.music_trim_sec,
            "trackCount": self.track_count,
            "isAutosave": False,
            "midiInstruments": 0,
            "musicData": {"present": self.music_bytes is not None,
                          **({"filename": music_name,
                              "extension": os.path.splitext(music_name)[1].lstrip(".")}
                             if self.music_bytes is not None else {})},
            "textures": self.extra_tree.get("textures", []),
            "entities": [
                {**getattr(e, "extra", {}),
                 "type": "model", "beat": e.beat, "track": e.track,
                 "width": e.width, "height": e.height, "datamodel": e.datamodel,
                 **({"semitone": e.semitone} if e.semitone else {}),
                 **({"volume": e.volume} if e.volume != 100 else {}),
                 **({"stopAtEnd": True} if e.stop_at_end else {})}
                for e in self.entities
            ],
            "trackers": {
                # RHREfreshは最初のテンポを「固定(isImmutable)」として扱うので印を付ける。
                # RHRE本家は知らないキーを無視するので、どちらでも開ける。
                "tempos": {"trackers": [
                    {"beat": t.beat, "seconds": self.tempo.beats_to_seconds(t.beat),
                     "bpm": t.bpm, "width": t.width,
                     "swingRatio": t.swing_ratio, "swingDivision": t.swing_division,
                     "isImmutable": i == 0}
                    for i, t in enumerate(tempo_changes)]},
                "musicVolumes": {"trackers": self.music_volumes},
            },
            "remixVoiceSfxVolumes": self.sfx_volumes,
            "remixVoiceMusicStart": self.music_start_sec,
            "remixVoiceMusicTrim": self.music_trim_sec,
            "timeSignatures": self.time_signatures,
        }
        for k, v in self.extra_tree.items():
            tree.setdefault(k, v)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("remix.json", json.dumps(tree, ensure_ascii=False))
            if music_bytes is not None:
                z.writestr("music.bin", music_bytes)
            for name, data in self.extra_files.items():
                z.writestr(name, data)
        self.file_path = path
        self.dirty = False

    KNOWN_TREE_KEYS = {"version", "databaseVersion", "playbackStart", "musicStartSec", "trackCount",
                       "isAutosave", "midiInstruments", "musicData", "entities", "trackers",
                       "timeSignatures", "remixVoiceSfxVolumes", "remixVoiceMusicStart", "remixVoiceMusicTrim"}
    KNOWN_ENTITY_KEYS = {"type", "beat", "track", "width", "height", "datamodel", "semitone", "volume", "stopAtEnd"}

    def load(self, path):
        with zipfile.ZipFile(path) as z:
            tree = json.loads(z.read("remix.json").decode("utf-8"))
            self.music_bytes = z.read("music.bin") if "music.bin" in z.namelist() else None
            self.extra_files = {n: z.read(n) for n in z.namelist() if n not in ("remix.json", "music.bin")}
        self.extra_tree = {k: v for k, v in tree.items() if k not in self.KNOWN_TREE_KEYS}
        self.time_signatures = list(tree.get("timeSignatures", []) or [])
        self.playback_start = tree.get("playbackStart", 0.0)
        self.music_start_sec = tree.get("musicStartSec", 0.0)
        self.music_trim_sec = 0.0
        if "remixVoiceMusicStart" in tree:
            # RHRE Accessで保存したファイルは「開始位置」と「無音カット」を分けて復元する
            self.music_start_sec = tree.get("remixVoiceMusicStart", 0.0)
            self.music_trim_sec = tree.get("remixVoiceMusicTrim", 0.0)
        self.track_count = tree.get("trackCount", 5)
        music = tree.get("musicData", {})
        self.music_name = music.get("filename") if music.get("present") else None
        self.entities = []
        missing = []
        for node in tree.get("entities", []):
            if node.get("type") != "model":
                continue
            dm = node.get("datamodel", "")
            obj = self.db.resolve(dm)
            if obj is None:
                # 見つからない音(RHREにしかない特殊エンティティ、持っていないカスタム音など)も
                # 消さずに残す。鳴らないだけで、保存すれば元どおり書き戻される
                missing.append(dm)
            self.entities.append(RemixEntity(
                obj["_fullId"] if obj else dm, node.get("beat", 0.0), node.get("track", 0),
                node.get("width", default_duration(obj) if obj else 1.0), node.get("height", 1),
                node.get("semitone", 0), node.get("volume", 100),
                bool(node.get("stopAtEnd", False)),
                extra={k: v for k, v in node.items() if k not in self.KNOWN_ENTITY_KEYS}))
        self.entities.sort(key=lambda x: (x.beat, x.track))
        # 伸縮できないパターン・ランダムキューは、RHREでは長さを変えられない。本来の長さと
        # 違うのは、以前の版の計算違いで保存されたもの(RHREで中身が押し縮められて
        # 速く鳴る)なので、本来の長さに直しておく。保存し直せばRHREでも正しく鳴る。
        self.fixed_widths = 0
        for e in self.entities:
            obj = self.db.resolve(e.datamodel)
            if obj is None or obj["type"] not in ("pattern", "randomCue") or obj.get("stretchable"):
                continue
            natural = default_duration(obj)
            if abs(e.width - natural) > 1e-6:
                e.width = natural
                self.fixed_widths += 1
        # いったん別の一覧に組み立ててから入れ替える(読んでいる最中の
        # 別のしごとに、テンポが1つも無い状態を見せないため)
        loaded = [TempoChange(t.get("beat", 0.0), t.get("bpm", 120.0), t.get("width", 0.0),
                              t.get("swingRatio", 50), t.get("swingDivision", 1.0))
                  for t in tree.get("trackers", {}).get("tempos", {}).get("trackers", [])]
        self.tempo.changes = loaded or [TempoChange(0.0, 120.0)]
        self.tempo.sort()
        self.music_volumes = tree.get("trackers", {}).get("musicVolumes", {}).get("trackers", [])
        self.sfx_volumes = tree.get("remixVoiceSfxVolumes", []) or []
        self.file_path = path
        self.dirty = False
        return missing


# 長さの計算でパターンの中の参照先を引くための、いま使っている効果音データベース
_DURATION_DB = [None]


def _pointer_duration(owner, pointer, depth):
    """RHRE準拠(CuePointer.duration): 長さが書いていない参照は、参照先そのものの長さ。
    以前は1拍とみなしていたため、2〜4拍の型を選ぶランダムキュー(レスラー会見など)を
    1拍の長さで保存してしまい、RHREで開くと中身が1拍に押し縮められて速く鳴っていた。"""
    d = pointer.get("duration") or 0
    if d > 0:
        return d
    db = _DURATION_DB[0]
    target = db.resolve(pointer["id"].replace("*", owner.get("_game", ""))) if db is not None else None
    if target is None or depth > 8:
        return 1.0
    return default_duration(target, depth + 1)


def default_duration(obj, depth=0):
    t = obj["type"]
    if t == "cue":
        return obj.get("duration", 1.0)
    if t == "pattern":
        return max((c.get("beat", 0.0) + _pointer_duration(obj, c, depth) for c in obj["cues"]), default=1.0)
    if t == "keepTheBeat":
        return obj.get("defaultDuration", 2.0)
    if t == "randomCue":
        return max((_pointer_duration(obj, c, depth) for c in obj["cues"]), default=1.0)
    if t == "equidistant":
        # RHRE仕様: エンティティの幅は1ステップぶんの距離
        return obj.get("distance", 1.0)
    return 1.0


def cue_duration(db, pointer):
    """パターン内キューの長さ(拍)"""
    if "duration" in pointer and pointer["duration"]:
        return pointer["duration"]
    obj = db.resolve(pointer["id"])
    if obj is not None:
        return default_duration(obj)     # 参照先がパターンやランダムキューでも、その長さ
    return 1.0


# ---------------------------------------------------------------- オーディオエンジン

class AudioEngine:
    def __init__(self, db):
        self.db = db
        self.cache = {}
        self.cache_bytes = 0
        # メモリ上のデコード済み音の上限。個数ではなくバイト数で見る
        # (個数だけだと長い曲が混ざったときに何GBにもなるため)
        self.cache_limit = 384 * 1024 * 1024   # 384MB
        self.play_proc = None
        self.tmpdir = tempfile.mkdtemp(prefix="rhre_access_")
        self._pad_sec = 0.0   # 先頭マージン(earliness等で音が拍0より前に出ても切れないように)
        self.normalize = True  # GBA(リズム天国)のゲームは音が小さめなので持ち上げる
        self.gba_boost = 1.6   # GBAゲームの音量倍率(大きくするともっと上がる)
        self._pitch_benders = []  # ピッチベンダー区間 [(開始拍, 終了拍, 半音)]
        self._cur_uid = 0          # いま展開中のエンティティ(ランダム音程を配置ごとに固定するため)

    def _game_id_from_path(self, path):
        """音源ファイルのパスから所属ゲームID(親フォルダ名)を得る"""
        return os.path.basename(os.path.dirname(path))

    def decode(self, path_or_bytes, name="music", stretch=1.0):
        """デコードする。GBAのゲームの効果音だけ音量を上げる。stretchは再生速度倍率。"""
        raw = self._decode_raw(path_or_bytes, name, stretch)
        if raw is None:
            return None
        # GBA(series=tengoku)のゲームの効果音だけ持ち上げる。他のゲームや音楽は素のまま。
        if self.normalize and isinstance(path_or_bytes, str):
            g = self.db.games.get(self._game_id_from_path(path_or_bytes))
            if g is not None and g.get("series") == "tengoku":
                peak = float(np.abs(raw).max())
                if peak > 1e-6:
                    # 小さい音は倍率どおり上げ、もともと大きい音はクリップしない範囲までに抑える
                    gain = min(self.gba_boost, 0.97 / peak)
                    if gain > 1.001:
                        return (raw * gain).astype(np.float32)
        return raw

    def _decode_raw(self, path_or_bytes, name="music", stretch=1.0):
        """素のデコード(音量ならしなし)。stretchは再生速度倍率(ffmpeg atempo)。"""
        stretch = round(stretch, 4)
        base = path_or_bytes if isinstance(path_or_bytes, str) else ("bytes:" + name + str(len(path_or_bytes)))
        key = (base, stretch)
        if key in self.cache:
            return self.cache[key]
        if isinstance(path_or_bytes, str):
            src = path_or_bytes
        else:
            src = os.path.join(self.tmpdir, "music_input")
            with open(src, "wb") as f:
                f.write(path_or_bytes)

        # 高速経路: soundfile(プロセス起動なし)。タイムストレッチ不要のときのみ。
        if _soundfile is not None and abs(stretch - 1.0) <= 1e-4:
            try:
                data, srate = _soundfile.read(src, dtype="float32", always_2d=True)
                if data.shape[1] == 1:
                    data = np.repeat(data, 2, axis=1)
                elif data.shape[1] > 2:
                    data = data[:, :2]
                if srate != SAMPLE_RATE and len(data) > 1:
                    n = int(len(data) * SAMPLE_RATE / srate)
                    idx = np.linspace(0, len(data) - 1, n)
                    src_idx = np.arange(len(data))
                    data = np.stack([np.interp(idx, src_idx, data[:, 0]),
                                     np.interp(idx, src_idx, data[:, 1])], axis=1).astype(np.float32)
                data = np.ascontiguousarray(data)
                self._cache_put(key, data)
                return data
            except Exception:
                pass  # ffmpegにフォールバック(mp3など)

        # 抽出ツールが作ったファイルなど、先頭にゴミが付いていて形式を判別できないものは
        # 拡張子から形式を指定して読み直す(例: 先頭1024バイトが0のmp3)
        force = ""
        ext = os.path.splitext(path_or_bytes if isinstance(path_or_bytes, str) else name)[1].lower()
        force = {".mp3": "mp3", ".wav": "wav", ".ogg": "ogg", ".flac": "flac",
                 ".aif": "aiff", ".aiff": "aiff", ".aac": "aac"}.get(ext, "")

        if not HAS_FFMPEG:
            return None
        cmd = [FFMPEG, "-v", "error", "-i", src]
        if abs(stretch - 1.0) > 1e-4:
            # atempoは0.5〜2.0の範囲なのでチェーンにする
            factors = []
            s = stretch
            while s > 2.0:
                factors.append(2.0)
                s /= 2.0
            while s < 0.5:
                factors.append(0.5)
                s /= 0.5
            factors.append(s)
            cmd += ["-filter:a", ",".join(f"atempo={f:.6f}" for f in factors)]
        cmd += ["-f", "f32le", "-ac", "2", "-ar", str(SAMPLE_RATE), "-"]
        try:
            out = subprocess.run(cmd, capture_output=True, check=True).stdout
        except Exception:
            if not force:
                return None
            try:   # 形式を指定してもう一度
                out = subprocess.run(cmd[:3] + ["-f", force] + cmd[3:],
                                     capture_output=True, check=True).stdout
            except Exception:
                return None
        buf = np.frombuffer(out, dtype=np.float32).reshape(-1, 2).copy()
        self._cache_put(key, buf)
        return buf

    def _cache_put(self, key, arr):
        """デコード結果をしまう。上限を超えたら古いものから捨てる"""
        import threading
        lock = self.__dict__.setdefault("_cache_lock", threading.Lock())
        with lock:
            if key in self.cache:
                return
            self.cache[key] = arr
            self.cache_bytes += arr.nbytes
            while self.cache_bytes > self.cache_limit and len(self.cache) > 1:
                old_key = next(iter(self.cache))          # 入れた順に古いものから
                self.cache_bytes -= self.cache.pop(old_key).nbytes

    def music_audio(self, remix):
        """リミックスの音楽をデコードしたもの。効果音のキャッシュとは別に1つだけ覚えておく。
        (20分近い音楽は400MB近くになり、効果音のキャッシュに入れると全部を押し出してしまい、
        再生のたびに音楽も効果音も読み直すことになっていた)"""
        if remix.music_bytes is None:
            return None
        import threading
        lock = self.__dict__.setdefault("_music_lock", threading.Lock())
        key = (len(remix.music_bytes), remix.music_name, bool(self.normalize))
        with lock:
            if getattr(self, "_music_key", None) == key:
                return self._music_arr
            src = os.path.join(self.tmpdir, "music_decode")
            with open(src, "wb") as f:
                f.write(remix.music_bytes)
            ext = os.path.splitext(remix.music_name or "")[1]
            if ext:
                os.replace(src, src + ext)
                src = src + ext
            arr = None
            try:
                limit, self.cache_limit = self.cache_limit, float("inf")   # この1回だけ上限なしで読む
                arr = self._decode_raw(src, remix.music_name or "music")
            finally:
                self.cache_limit = limit
                # 効果音のキャッシュからは外しておく(別枠で持つため)
                for k in [k for k in self.cache if k[0] == src]:
                    self.cache_bytes -= self.cache.pop(k).nbytes
                try:
                    os.remove(src)
                except OSError:
                    pass
            self._music_key, self._music_arr = key, arr
            return arr

    # ---------------------------------------------------------------- 少しずつ作る再生
    def prepare_stream(self, remix, from_beat, ticks=()):
        """カーソルから最後までを、必要なところだけその場で作れるように準備する。
        編集中に中身が変わっても困らないよう、使うものはここで全部写し取る。
        ticks: メトロノームの [(拍, 小節の頭か)]"""
        import copy as _copy
        tempo = _copy.deepcopy(remix.tempo)
        benders = self.collect_pitch_benders(remix)
        events = []
        for e in remix.entities:
            for obj, beat, dur, vol, semi, cut, cents in self.expand_entity(remix, e):
                events.append((obj, beat, dur, vol * self.sfx_gain_at(remix, beat), semi, cut, cents))
        end_beat = remix.end_beat()
        for _obj, beat, dur_beats, _v, _s, _c, _ct in events:
            end_beat = max(end_beat, beat + dur_beats)
        end_sec = tempo.beats_to_seconds(end_beat) + 3.0
        music = self.music_audio(remix)
        trim = max(getattr(remix, "music_trim_sec", 0.0), 0.0)
        if music is not None:
            end_sec = max(end_sec, len(music) / SAMPLE_RATE - trim + remix.music_start_sec + 1.0)
        start_sec = tempo.beats_to_seconds(from_beat)
        # 開始時刻(秒)の順に並べ、窓ごとに必要なものだけ拾えるようにする
        timed = []
        for ev in events:
            obj, beat = ev[0], ev[1]
            t0 = tempo.beats_to_seconds(beat) - obj.get("earliness", 0.0)
            t1 = tempo.beats_to_seconds(beat + ev[2])
            timed.append((t0, t1, ev))
        timed.sort(key=lambda x: x[0])
        return {"tempo": tempo, "benders": benders, "events": timed, "start_sec": start_sec,
                "n": max(int((end_sec - start_sec) * SAMPLE_RATE), SAMPLE_RATE // 10),
                "music": music, "music_start": remix.music_start_sec, "trim": trim,
                "music_volumes": sorted(_copy.deepcopy(remix.music_volumes), key=lambda x: x.get("beat", 0)),
                "ticks": [(tempo.beats_to_seconds(b), acc) for b, acc in ticks]}

    TAIL_SEC = 90.0   # 1つの音がどこまで長く鳴り続けうるか(これより長い音は切れる)

    def stream_window(self, st, a, b):
        """準備したもののうち、カーソルから a〜b サンプル目(ステレオ float32)を作る"""
        # 位置は全部まとめて作るとき(render)と同じく int() で切り捨てて求め、あとは整数で足し引きする
        # (丸め方が違うと1サンプルずれるため)
        offset = int(st["start_sec"] * SAMPLE_RATE) + a
        w0_sec = offset / SAMPLE_RATE
        n = b - a
        out = np.zeros((n, 2), dtype=np.float32)
        tempo = st["tempo"]
        # 音楽
        m = st["music"]
        if m is not None:
            # 音楽の中での位置 = 時刻 - 鳴り始める時刻 + 無音カット
            m0 = offset - int(st["music_start"] * SAMPLE_RATE) + int(st["trim"] * SAMPLE_RATE)
            src0, dst0 = max(m0, 0), max(-m0, 0)
            cnt = min(n - dst0, len(m) - src0)
            if cnt > 0:
                seg = m[src0:src0 + cnt]
                if st["music_volumes"]:
                    gain = np.ones(cnt, dtype=np.float32)
                    for mv in st["music_volumes"]:
                        s = int((tempo.beats_to_seconds(mv.get("beat", 0)) - w0_sec) * SAMPLE_RATE) - dst0
                        if s < cnt:
                            gain[max(s, 0):] = mv.get("volume", 100) / 100.0
                    seg = seg * gain[:, None]
                out[dst0:dst0 + cnt] += seg
        # 効果音: この窓で鳴っている可能性があるものだけ(始まりが窓より後のものは次の窓で)
        w1_sec = w0_sec + n / SAMPLE_RATE
        for t0, t1, ev in st["events"]:
            if t0 >= w1_sec:
                break
            if max(t1, t0 + self.TAIL_SEC) < w0_sec:
                continue
            obj, beat, dur, vol, semi, cut, cents = ev
            self._render_cue(out, tempo, obj, beat, dur, vol, semi, cut_beat=cut, cents=cents,
                             offset=offset, pad=0.0, benders=st["benders"])
        # メトロノーム
        if st["ticks"]:
            from editing import CLICK_ACCENT, CLICK_NORMAL
            for t, accent in st["ticks"]:
                pos = int(t * SAMPLE_RATE) - offset
                click = CLICK_ACCENT if accent else CLICK_NORMAL
                if pos + len(click) <= 0 or pos >= n:
                    continue
                c0 = max(-pos, 0)
                c1 = min(len(click), n - pos)
                out[pos + c0:pos + c1] += click[c0:c1]
        return out

    def cache_clear(self):
        self.cache.clear()
        self.cache_bytes = 0

    @staticmethod
    def resample(buf, factor):
        """factor倍の速さにする(ピッチも変わる簡易方式)"""
        if abs(factor - 1.0) < 1e-6 or len(buf) == 0:
            return buf
        n = max(int(len(buf) / factor), 1)
        idx = np.linspace(0, len(buf) - 1, n)
        left = np.interp(idx, np.arange(len(buf)), buf[:, 0])
        right = np.interp(idx, np.arange(len(buf)), buf[:, 1])
        return np.stack([left, right], axis=1).astype(np.float32)

    def expand_obj(self, obj, beat, width, vol, semitone, out, depth=0, rng=None, ent_semitone=0,
                   stop_at_end=False, ent_end_beat=None):
        """データモデルを再帰的に (cueオブジェクト, 開始拍, 長さ拍, 音量, 半音) に展開する。
        パターン内のポインタがrandomCueや別パターンを指す場合にも対応。"""
        if obj is None or depth > 6:
            return
        if rng is None:
            import random
            rng = random.Random(0)

        def pointer(p, base_beat, scale=1.0, force_dur=None):
            cid = p["id"].replace("*", obj["_game"])
            child = self.db.resolve(cid)
            if child is None:
                return
            dur = force_dur if force_dur is not None else (p.get("duration") or default_duration(child)) * scale
            self.expand_obj(child,
                            base_beat + p.get("beat", 0.0) * scale,
                            dur,
                            vol * (p.get("volume", 100) / 100.0),
                            semitone + p.get("semitone", 0),
                            out, depth + 1, rng, ent_semitone, stop_at_end, ent_end_beat)

        t = obj["type"]
        if t == "cue":
            # RHRE準拠: エンティティ全体の音程変更(ent_semitone)はrepitchableなキューにだけ効く。
            # パターン内に焼き込まれた半音(pointerのsemitone)は常に効く。
            total_semitone = semitone + (ent_semitone if obj.get("repitchable") else 0)
            # stop_at_endのときは、エンティティの終わり(ent_end_beat)で音を止める
            cut = ent_end_beat if stop_at_end else None
            out.append((obj, beat, width, vol, total_semitone, cut, self._random_cents(obj, beat)))
        elif t == "pattern":
            base = default_duration(obj)
            scale = width / base if obj.get("stretchable") and base > 0 else 1.0
            for p in obj["cues"]:
                pointer(p, beat, scale)
        elif t == "keepTheBeat":
            # RHRE仕様: 周期 = max(defaultDuration, キュー列の実スパン)。
            # キュー単位で繰り返し、開始位置がエンティティ幅を超えたら打ち切り。
            cues = obj["cues"]
            if cues:
                def pdur(p):
                    child = self.db.resolve(p["id"].replace("*", obj["_game"]))
                    return p.get("duration") or (default_duration(child) if child else 1.0)
                # RHRE準拠: 「いちばん後ろの拍のキュー」1つだけで長さを測る
                # (KeepTheBeat.totalSequenceDuration = max.beat + max.duration)
                last = max(cues, key=lambda p: p.get("beat", 0.0))
                span = last.get("beat", 0.0) + pdur(last)
                seq = max(obj.get("defaultDuration", 2.0), span)
                index = 0
                while True:
                    cycle = index // len(cues)
                    p = cues[index % len(cues)]
                    rel = p.get("beat", 0.0) + cycle * seq
                    if rel >= width - 1e-9:
                        break
                    pointer(p, beat + cycle * seq)
                    index += 1
        elif t == "randomCue":
            # RHRE準拠: 抽選は配置ごとに固定(再生のたびに変わらない)
            pointer(rng.choice(obj["cues"]), beat, force_dur=width)
        elif t == "equidistant":
            # RHRE仕様: エンティティ幅 = 1ステップの距離。
            # トラック0のキューが来るたびに1ステップ進み、トラック0以外は同じ位置で同時に鳴る。
            step = width if obj.get("stretchable") else obj.get("distance", width)
            rel = 0.0
            for i, p in enumerate(obj["cues"]):
                if p.get("track", 0) == 0 and i > 0:
                    rel += step
                p2 = dict(p)
                p2["beat"] = 0.0
                pointer(p2, beat + rel, force_dur=step)

    def collect_pitch_benders(self, remix):
        """ピッチベンダー(音程を上下させる区間)を集める。[(開始拍, 終了拍, 半音)]"""
        out = []
        for e in remix.entities:
            obj = self.db.resolve(e.datamodel)
            if obj is not None and obj.get("type") == "pitchBenderEntity":
                out.append((e.beat, e.beat + e.width, e.semitone))
        out.sort()
        return out

    def _random_cents(self, obj, beat):
        """RHREfresh(旧RHRE Advance)の音程ランダム化。
        キューに randomPitchLowCents / randomPitchHighCents があれば、
        その範囲(両端を含む)から整数のセントを選ぶ。1セント=半音の100分の1。
        RHREfreshは再生のたびに選び直すが、RHRE Accessでは配置ごとに固定する
        (試聴や再生のたびに音が変わると、どれが正しいのか分からなくなるため)。
        乱数の流れ(rng)は使わず、エンティティと拍と音からハッシュで決める。
        こうすると既存のランダムキューの抽選結果が一切変わらない。"""
        lo = int(obj.get("randomPitchLowCents", 0) or 0)
        hi = int(obj.get("randomPitchHighCents", 0) or 0)
        if lo == 0 and hi == 0:
            return 0
        if lo > hi:
            lo, hi = hi, lo
        import zlib
        key = f"{self._cur_uid}|{beat:.4f}|{obj.get('_fullId', '')}".encode()
        return lo + zlib.crc32(key) % (hi - lo + 1)

    def expand_entity(self, remix, e):
        import random
        obj = self.db.resolve(e.datamodel)
        out = []
        if obj is None:
            return out   # 鳴らせないエンティティ(特殊エンティティなど)は無音
        self._cur_uid = getattr(e, "uid", 0)
        self.expand_obj(obj, e.beat, e.width, e.volume / 100.0, 0, out,
                        rng=random.Random(getattr(e, "uid", 0)),
                        ent_semitone=e.semitone,
                        stop_at_end=getattr(e, "stop_at_end", False),
                        ent_end_beat=e.beat + e.width)
        return out

    @staticmethod
    def _fillbots_pitch(beat_rel, duration):
        """RHRE CueEntity.getFillbotsPitch の移植(ロボット工場の注水音の音程上昇)"""
        return (0.6 / duration) * beat_rel + (
            (-0.2 * duration + 1.2) if duration <= 3 else (-0.025 * duration + 0.675))

    @staticmethod
    def sfx_gain_at(remix, beat):
        """その拍で効いている効果音全体の音量(0.0〜2.0)。設定が無ければ1.0"""
        gain = 1.0
        for v in sorted(getattr(remix, "sfx_volumes", []) or [], key=lambda x: x.get("beat", 0)):
            if v.get("beat", 0) <= beat + 1e-9:
                gain = v.get("volume", 100) / 100.0
            else:
                break
        return gain

    def _render_cue(self, total, tempo, obj, beat, dur_beats, vol, semitone, depth=0, cut_beat=None, cents=0,
                    offset=0, pad=None, benders=None):
        """1つのキューをミックスバッファに書き込む(RHRE CueEntityの再生仕様に準拠)。
        - 音は基本的に自然な速さで最後まで再生(伸縮しても音は変わらない)
        - baseBpm付き: テンポに合わせて速さを変え、エンティティ幅で打ち切り。
          useTimeStretchingがtrue(既定)ならピッチを保ったまま伸縮(SoundTouch相当)、
          falseなら再生レートを変える=ピッチも一緒に上下する(カラテ家DSの掛け声など)
        - loops: loopStart/loopEnd区間を繰り返し、幅で打ち切り
        - fillbots水入れ: 音程が幅に応じて連続的に上がる
        - introSound / endingSound も再生
        """
        cue_id = obj["_fullId"]
        path = self.db.sound_path(cue_id)
        if path is None:
            return
        start_sec = tempo.beats_to_seconds(beat) - obj.get("earliness", 0.0)
        dur_sec = tempo.beats_to_seconds(beat + dur_beats) - tempo.beats_to_seconds(beat)
        is_fillbots = re.match(r"fillbots(.+)?/water", cue_id) is not None

        # baseBpmの速度合わせには2通りある(RHRE BaseBpmRules / useTimeStretching準拠):
        #   stretch  : ピッチを保ったまま伸縮する量(ffmpeg atempo = SoundTouchのtempo相当)
        #   rate_bpm : 再生レートを変える量(ピッチも一緒に上下する。レコードの回転数を変えるのと同じ)
        # 声もの(カラテ家DSの掛け声、コーラスメンの指揮者など)は
        # データベース側で useTimeStretching:false が指定されていて、レート変更が正解。
        stretch = 1.0
        rate_bpm = 1.0
        base_bpm = obj.get("baseBpm")
        if base_bpm:
            ratio = tempo.bpm_at(beat) / base_bpm
            if obj.get("useTimeStretching", True) is False or not HAS_FFMPEG:
                # ffmpegが無い環境では、ピッチ保持の伸縮ができないのでレート変更にする。
                # RHRE本家のmacOS版もタイムストレッチを無効にしていて同じ挙動になる。
                rate_bpm = ratio
            else:
                stretch = ratio
        buf = self.decode(path, stretch=stretch)
        if buf is None or len(buf) == 0:
            return

        # 半音シフト(再生レート倍率)。ループは音源のレートで行い、最後に速度変更する。
        rate = (2 ** (semitone / 12.0) if semitone else 1.0) * rate_bpm
        # RHREfreshのランダム音程(セント)。再生レートを変える方式なので長さも少し変わる
        if cents:
            rate *= 2 ** (cents / 1200.0)
        need = int(dur_sec * SAMPLE_RATE)

        # ピッチベンダー: pitchBending対応キューが、ベンダー区間に重なっていれば音程を上下させる
        bend = None
        benders = benders if benders is not None else getattr(self, "_pitch_benders", None)
        if obj.get("pitchBending") and benders:
            for b0, b1, semi in benders:
                if semi and b0 < beat + dur_beats and beat < b1:
                    bend = (b0, b1, semi)
                    break

        if is_fillbots and need > 0:
            # 連続的に読み出し速度(=ピッチ)を上げながら再生
            spb = 60.0 / tempo.bpm_at(beat)
            t_beats = (np.arange(need) / SAMPLE_RATE) / spb
            pitch = (0.6 / dur_beats) * t_beats + (
                (-0.2 * dur_beats + 1.2) if dur_beats <= 3 else (-0.025 * dur_beats + 0.675))
            pos_src = np.clip(np.cumsum(pitch), 0, len(buf) - 1)
            idx = np.arange(len(buf))
            left = np.interp(pos_src, idx, buf[:, 0])
            right = np.interp(pos_src, idx, buf[:, 1])
            buf = np.stack([left, right], axis=1).astype(np.float32)
        elif bend is not None and need > 0:
            # ベンダー区間内では semitone+bend 半音、区間外は元の音程。
            # 切り替わりは0.05秒かけて滑らかにする(RHREのprogressTimeと同じ)。
            b0, b1, bend_semi = bend
            t_sec = np.arange(need) / SAMPLE_RATE + start_sec
            s0 = tempo.beats_to_seconds(b0)
            s1 = tempo.beats_to_seconds(b1)
            ramp = 0.05
            amt = np.clip((t_sec - s0) / ramp, 0.0, 1.0) * np.clip((s1 - t_sec) / ramp, 0.0, 1.0)
            semis = semitone + bend_semi * amt
            speeds = np.power(2.0, semis / 12.0) * rate_bpm
            pos_src = np.clip(np.cumsum(speeds), 0, len(buf) - 1)
            idx = np.arange(len(buf))
            left = np.interp(pos_src, idx, buf[:, 0])
            right = np.interp(pos_src, idx, buf[:, 1])
            buf = np.stack([left, right], axis=1).astype(np.float32)
        else:
            if obj.get("loops") and need > 0:
                # ループは音源(半音シフト前)の座標で行う。半音シフト分を見越して長めに作る。
                need_src = int(need * rate) + 8
                # RHRE本体(Beads SamplePlayer)と同じ判定にする:
                #  ・loopEndが0以下 → setLoopEndを呼ばない = 音の最後までがループ区間
                #  ・loopEndが音より少し長い → 音の最後までとみなす
                #  ・1e32のような極端な値 → 再生位置がそこまで届かないので実質ループしない
                loop_end_sec = float(obj.get("loopEnd", 0.0) or 0.0)
                if loop_end_sec <= 0:
                    loop_end = len(buf)
                elif loop_end_sec > 600:
                    loop_end = 0
                else:
                    loop_end = min(int(loop_end_sec * SAMPLE_RATE / max(stretch, 1e-6)), len(buf))
                has_valid_loop = loop_end > 0
                if has_valid_loop:
                    loop_start = int(obj.get("loopStart", 0.0) * SAMPLE_RATE / max(stretch, 1e-6))
                    loop_start = max(0, min(loop_start, loop_end - 1))
                    head = buf[:loop_end]
                    if len(head) >= need_src:
                        buf = head[:need_src]
                    else:
                        region = buf[loop_start:loop_end]
                        if len(region) < 1:
                            region = buf[max(0, loop_end - 1):loop_end]
                        reps = (need_src - len(head)) // max(len(region), 1) + 1
                        buf = np.concatenate([head] + [region] * reps)[:need_src]
                else:
                    # ループ区間が無い音は1回だけ再生(音源が尽きたら自然に減衰・無音)
                    buf = buf[:need_src]
            # 半音シフト(ループ後の波形全体をまとめて速度変更)
            if rate != 1.0:
                buf = self.resample(buf, rate)
            # ループ音・baseBpm音はエンティティの終わりで停止(RHRE onEnd準拠)
            if need > 0 and (obj.get("loops") or base_bpm):
                buf = buf[:need]

        # stopAtEnd: 指定拍で音を打ち切る(プツッと切れないよう短くフェードアウト)
        if cut_beat is not None:
            cut_len = int((tempo.beats_to_seconds(cut_beat) - start_sec) * SAMPLE_RATE)
            if cut_len < len(buf):
                cut_len = max(cut_len, 1)
                buf = buf[:cut_len].copy()
                fade = min(int(0.008 * SAMPLE_RATE), len(buf))
                if fade > 1:
                    buf[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)[:, None]

        pad = self._pad_sec if pad is None else pad
        # offset: total がタイムラインのどこから始まるか(サンプル)。再生を少しずつ作るときに使う
        pos = int((start_sec + pad) * SAMPLE_RATE) - offset
        if pos < 0:
            buf = buf[-pos:]
            pos = 0
        if pos < len(total):
            seg = buf[: len(total) - pos]
            if len(seg) > 0:
                total[pos:pos + len(seg)] += seg * vol

        if depth == 0:
            intro = obj.get("introSound")
            if intro:
                iobj = self.db.resolve(intro.replace("*", obj["_game"]))
                if iobj is not None:
                    self._render_cue(total, tempo, iobj, beat, default_duration(iobj), vol, semitone, depth + 1, cut_beat,
                                     offset=offset, pad=pad, benders=benders)
            ending = obj.get("endingSound")
            if ending:
                eobj = self.db.resolve(ending.replace("*", obj["_game"]))
                if eobj is not None:
                    self._render_cue(total, tempo, eobj, beat + dur_beats, default_duration(eobj), vol, semitone, depth + 1,
                                     offset=offset, pad=pad, benders=benders)

    def render(self, remix, from_beat=0.0):
        """リミックス全体をミックスして (numpy配列, 開始秒) を返す"""
        tempo = remix.tempo
        self._pitch_benders = self.collect_pitch_benders(remix)
        events = []
        for e in remix.entities:
            events.extend(self.expand_entity(remix, e))
        # 展開後の実際の最終音からバッファ長を決める(等間隔などがはみ出ても切れないように)
        end_beat = remix.end_beat()
        for _obj, beat, dur_beats, _vol, _st, _cut, _cents in events:
            end_beat = max(end_beat, beat + dur_beats)
        end_sec = tempo.beats_to_seconds(end_beat) + 3.0
        music = self.music_audio(remix)
        if remix.music_bytes is not None:
            if music is not None:
                trim = max(getattr(remix, "music_trim_sec", 0.0), 0.0)
                end_sec = max(end_sec, len(music) / SAMPLE_RATE - trim + remix.music_start_sec + 1.0)

        # 先頭マージン: earlinessや負の音楽開始で音が拍0より前に出ても切れないようにする
        pad_sec = 0.0
        for obj, beat, _dur, _v, _s, _cut, _cents in events:
            s = tempo.beats_to_seconds(beat) - obj.get("earliness", 0.0)
            if s < 0:
                pad_sec = max(pad_sec, -s)
        if music is not None and remix.music_start_sec < 0:
            pad_sec = max(pad_sec, -remix.music_start_sec)
        self._pad_sec = pad_sec

        total = np.zeros((int((end_sec + pad_sec) * SAMPLE_RATE) + SAMPLE_RATE, 2), dtype=np.float32)

        # 音楽
        if music is not None:
            # RHRE仕様: musicStartSec = タイムライン上で音楽が鳴り始める秒(プラスで遅く始まる)
            m = music
            # 無音カット: 音楽ファイルの先頭を読み飛ばす
            trim = max(getattr(remix, "music_trim_sec", 0.0), 0.0)
            if trim > 0:
                m = m[int(trim * SAMPLE_RATE):]
            pos0 = int((remix.music_start_sec + pad_sec) * SAMPLE_RATE)
            if pos0 < 0:
                m = m[-pos0:]
                pos0 = 0
            seg = m[: len(total) - pos0]
            # 音楽音量チェンジ
            gain = np.full(len(seg), 1.0, dtype=np.float32)
            for mv in sorted(remix.music_volumes, key=lambda x: x.get("beat", 0)):
                s = int((tempo.beats_to_seconds(mv.get("beat", 0)) + pad_sec) * SAMPLE_RATE) - pos0
                g = mv.get("volume", 100) / 100.0
                if s < len(gain):
                    gain[max(s, 0):] = g
            total[pos0:pos0 + len(seg)] += seg * gain[:, None]

        # キュー
        for obj, beat, dur_beats, vol, semitone, cut_beat, cents in events:
            # 効果音全体の音量変更(拍ごと)を掛ける
            vol = vol * self.sfx_gain_at(remix, beat)
            self._render_cue(total, tempo, obj, beat, dur_beats, vol, semitone, cut_beat=cut_beat, cents=cents)

        # クリッピング防止
        # RHRE実機と同じく全体正規化はしない(単純加算してクリップ)。
        # 正規化すると配置内容や素材ごとにプレビュー音量が変わってしまうため。
        start_sec = tempo.beats_to_seconds(from_beat) + pad_sec
        return total, start_sec

    def play(self, remix, from_beat=0.0):
        self.stop()
        total, start_sec = self.render(remix, from_beat)
        start = int(start_sec * SAMPLE_RATE)
        data = total[start:]
        if len(data) == 0:
            return False
        path = os.path.join(self.tmpdir, "preview.wav")
        pcm = (np.clip(data, -1, 1) * 32767).astype(np.int16)
        with wave.open(path, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(pcm.tobytes())
        self.play_proc = subprocess.Popen(["afplay", path])
        return True

    def preview_object(self, obj):
        """パターンを単体試聴"""
        self.stop()
        db = self.db
        tmp_remix = Remix(db)
        tmp_remix.tempo.changes = [TempoChange(0.0, 120.0)]
        tmp_remix.add(obj, 0.0)
        return self.play(tmp_remix, 0.0)

    def export_wav(self, remix, path, lead_sec=0.5):
        total, _ = self.render(remix, 0.0)
        # 書き出しは拍0の少し前から始める(先頭が詰まって聞こえるのを防ぐ)。
        # totalの先頭にはpad分(前に出た音)が入っているので、それを保ちつつ余白を足す。
        lead = np.zeros((int(lead_sec * SAMPLE_RATE), 2), dtype=np.float32)
        total = np.concatenate([lead, total])
        pcm = (np.clip(total, -1, 1) * 32767).astype(np.int16)
        with wave.open(path, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(pcm.tobytes())

    def export(self, remix, path):
        if path.lower().endswith(".wav"):
            self.export_wav(remix, path)
        else:
            tmp = os.path.join(self.tmpdir, "export.wav")
            self.export_wav(remix, tmp)
            subprocess.run([FFMPEG, "-v", "error", "-y", "-i", tmp, path], check=True)

    def export_video(self, remix, path, title="", bg_color=(10, 12, 30)):
        """YouTube用の動画(mp4)を書き出す。音に合わせて波形が動く映像+タイトル文字。"""
        wav = os.path.join(self.tmpdir, "video_audio.wav")
        self.export_wav(remix, wav)
        bg = os.path.join(self.tmpdir, "video_bg.png")
        self._make_title_image(bg, title, bg_color)
        cmd = [
            FFMPEG, "-v", "error", "-y",
            "-loop", "1", "-i", bg,
            "-i", wav,
            "-filter_complex",
            "[1:a]showwaves=s=1280x260:mode=cline:colors=0x66ccff|0xffffff:draw=full[w];"
            "[0:v][w]overlay=0:H-h-60[v]",
            "-map", "[v]", "-map", "1:a",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
            "-c:a", "aac", "-b:a", "192k", "-shortest",
            path,
        ]
        subprocess.run(cmd, check=True)

    @staticmethod
    def _make_title_image(path, title, bg_color):
        """背景+中央のタイトル文字のPNGを作る(Pillow)。無ければ単色背景だけ。"""
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            # Pillowが無い場合はffmpegの単色背景で代用するため、Noneを返せないので黒画像を書く
            import struct
            # 最低限、ffmpegがcolorソースを使えるよう画像は作らない → 呼び出し側で対応
            raise RuntimeError("Pillow_missing")
        img = Image.new("RGB", (1280, 720), tuple(bg_color))
        if title:
            draw = ImageDraw.Draw(img)
            font = None
            windir = os.environ.get("WINDIR", "C:\\Windows")
            for fp in ("/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
                       "/System/Library/Fonts/Hiragino Sans GB.ttc",
                       "/System/Library/Fonts/Supplemental/Arial.ttf",
                       os.path.join(windir, "Fonts", "YuGothB.ttc"),
                       os.path.join(windir, "Fonts", "meiryob.ttc"),
                       os.path.join(windir, "Fonts", "meiryo.ttc"),
                       os.path.join(windir, "Fonts", "arialbd.ttf"),
                       "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                       "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
                       "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc",
                       "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
                if os.path.exists(fp):
                    try:
                        font = ImageFont.truetype(fp, 72)
                        break
                    except Exception:
                        continue
            if font is not None:
                # 長いタイトルは折り返し
                lines = []
                cur = ""
                for ch in title:
                    if draw.textlength(cur + ch, font=font) > 1120:
                        lines.append(cur)
                        cur = ch
                    else:
                        cur += ch
                lines.append(cur)
                total_h = len(lines) * 90
                y = (720 - total_h) // 2
                for ln in lines:
                    w = draw.textlength(ln, font=font)
                    draw.text(((1280 - w) / 2, y), ln, font=font, fill=(240, 240, 255))
                    y += 90
        img.save(path)

    def stop(self):
        if self.play_proc and self.play_proc.poll() is None:
            self.play_proc.terminate()
        self.play_proc = None


# ---------------------------------------------------------------- 音楽の分析

def detect_leading_silence(buf, threshold_ratio=0.02):
    """先頭の無音の長さ(秒)を返す"""
    if buf is None or len(buf) == 0:
        return 0.0
    mono = np.abs(buf).max(axis=1)
    peak = float(mono.max())
    if peak <= 0:
        return 0.0
    thresh = max(peak * threshold_ratio, 1e-4)
    # 10ms窓の移動最大値で判定
    win = int(SAMPLE_RATE * 0.01)
    n = len(mono) // win
    frames = mono[: n * win].reshape(n, win).max(axis=1)
    above = np.nonzero(frames > thresh)[0]
    if len(above) == 0:
        return 0.0
    return float(above[0] * win) / SAMPLE_RATE


def detect_bpm(buf, start_sec=0.0, max_len_sec=60.0):
    """オンセットの自己相関でBPMを推定する。(bpm, 信頼度0-1) を返す"""
    if buf is None or len(buf) == 0:
        return None, 0.0
    s = int(start_sec * SAMPLE_RATE)
    seg = buf[s: s + int(max_len_sec * SAMPLE_RATE)]
    if len(seg) < SAMPLE_RATE * 5:
        return None, 0.0
    mono = seg.mean(axis=1)
    hop = 512
    n = len(mono) // hop
    frames = mono[: n * hop].reshape(n, hop)
    energy = np.sqrt((frames ** 2).mean(axis=1))
    # オンセット(エネルギーの増分)
    flux = np.maximum(np.diff(energy), 0.0)
    if flux.std() < 1e-9:
        return None, 0.0
    flux = (flux - flux.mean()) / flux.std()
    env_rate = SAMPLE_RATE / hop  # 約86Hz

    best_bpm, best_score = None, 0.0
    ac = np.correlate(flux, flux, mode="full")[len(flux) - 1:]
    ac = ac / (ac[0] + 1e-9)
    for bpm10 in range(600, 2001):  # 60.0〜200.0 BPMを0.1刻み
        bpm = bpm10 / 10.0
        lag = env_rate * 60.0 / bpm
        i = int(round(lag))
        if i < 2 or i >= len(ac) - 1:
            continue
        # 1拍・2拍・4拍後の相関の和(ビートの周期性)
        score = ac[i]
        for mult in (2, 4):
            j = int(round(lag * mult))
            if j < len(ac):
                score += ac[j] * 0.5
        # 90〜180BPMをやや優遇
        pref = np.exp(-0.5 * ((np.log2(bpm / 125.0)) / 0.6) ** 2)
        score *= 0.7 + 0.3 * pref
        if score > best_score:
            best_score, best_bpm = score, bpm
    if best_bpm is None:
        return None, 0.0
    # 整数に近ければ丸める
    if abs(best_bpm - round(best_bpm)) < 0.15:
        best_bpm = float(round(best_bpm))
    conf = float(min(max(best_score / 2.0, 0.0), 1.0))
    return best_bpm, conf


# ---------------------------------------------------------------- 対話インターフェース

HELP = """コマンド一覧(番号や拍は半角数字で入力):
検索 <ことば>      : ゲームやパターンを検索(例: 検索 カラテ / 検索 karate)
ゲーム <番号|名前>  : ゲーム内のパターン一覧を表示
試聴 <番号>        : 検索結果のパターンを単体で聴く
追加 <番号> <拍> [トラック番号] : パターンをリミックスに追加
一覧               : リミックス内のエンティティ一覧
移動 <番号> <拍> [トラック番号] : エンティティを移動
長さ <番号> <拍数>  : 伸縮可能なエンティティの長さを変更
削除 <番号>        : エンティティを削除
テンポ <BPM> [拍]  : テンポを設定(拍を省略すると開始テンポ)
テンポ一覧 / テンポ削除 <番号>
音楽 <ファイルパス> : 音楽ファイルを読み込む(mp3、ogg、wavなど)
音楽開始 <秒>      : 音楽の開始位置(秒)。マイナスで音楽を遅らせる
音量 <パーセント> [拍] : 音楽の音量変更を追加
再生 [拍]          : 再生(拍を省略すると最初から)。停止 で止める
状態               : 現在のリミックスの概要を読み上げ
保存 [ファイル名]   : .rhre3形式で保存(RHREでも開けます)
開く <ファイルパス> : .rhre3ファイルを開く
書き出し <ファイル名>: 音声ファイルに書き出し(.wav .mp3 .ogg)
ヘルプ / 終了
"""

ZEN = str.maketrans("0123456789.,-", "0123456789.,-")


def parse_num(s):
    try:
        return float(s.translate(ZEN))
    except ValueError:
        return None


class App:
    def __init__(self):
        print("RHRE Access を起動しています。効果音データベースを読み込み中...")
        self.db = SfxDatabase()
        n = self.db.load()
        self.audio = AudioEngine(self.db)
        self.remix = Remix(self.db)
        self.results = []  # 最後の検索結果
        print(f"読み込み完了。{n}ゲーム、{len(self.db.objects)}オブジェクト。")
        print("最初からテンポ120が設定されています。「ヘルプ」で操作一覧を読み上げます。")

    # ---------- 表示補助
    def obj_label(self, obj):
        game = self.db.games.get(obj["_game"], {})
        series = SERIES_JA.get(game.get("series", ""), "")
        kind = {"cue": "キュー", "pattern": "パターン", "keepTheBeat": "キープザビート",
                "randomCue": "ランダム", "equidistant": "等間隔"}.get(obj["type"], obj["type"])
        return f'{game.get("name", obj["_game"])} の {obj.get("name", "?")}({kind}、長さ{default_duration(obj):g}拍、{series})'

    def show_results(self, results):
        self.results = results
        if not results:
            print("見つかりませんでした。別のことばで検索してください。")
            return
        print(f"{len(results)}件見つかりました:")
        for i, obj in enumerate(results, 1):
            print(f"{i}: {self.obj_label(obj)}")

    def entity_label(self, i, e):
        obj = self.db.resolve(e.datamodel)
        name = obj.get("name", e.datamodel) if obj else e.datamodel
        game = self.db.games.get(obj["_game"], {}).get("name", "") if obj else ""
        return f"{i}: 拍{e.beat:g} トラック{e.track + 1} {game} の {name}(長さ{e.width:g}拍)"

    # ---------- コマンド
    def cmd_search(self, arg):
        if not arg:
            print("検索することばを続けて入力してください。例: 検索 karate")
            return
        self.show_results(self.db.search(arg))

    def cmd_game(self, arg):
        # 番号なら検索結果から、その他は名前で
        game = None
        num = parse_num(arg)
        if num is not None and self.results and 1 <= int(num) <= len(self.results):
            game = self.db.games[self.results[int(num) - 1]["_game"]]
        else:
            q = normalize(arg)
            for g in self.db.games.values():
                if q in normalize(g.get("name", "")):
                    game = g
                    break
        if game is None:
            print("ゲームが見つかりません。")
            return
        objs = [o for o in game["objects"] if o["type"] not in ("pitchBenderEntity", "musicDistortEntity")]
        print(f'{game.get("name")} のパターン一覧:')
        self.show_results(objs)

    def pick_result(self, arg):
        num = parse_num(arg)
        if num is None or not self.results or not (1 <= int(num) <= len(self.results)):
            print("検索結果の番号を指定してください。先に 検索 を実行してください。")
            return None
        return self.results[int(num) - 1]

    def cmd_preview(self, arg):
        obj = self.pick_result(arg)
        if obj is None:
            return
        print(f"試聴: {self.obj_label(obj)}")
        if not self.audio.preview_object(obj):
            print("この項目は音を持っていません。")

    def cmd_add(self, args):
        parts = args.split()
        if len(parts) < 2:
            print("使い方: 追加 <検索結果の番号> <拍> [トラック番号]")
            return
        obj = self.pick_result(parts[0])
        if obj is None:
            return
        beat = parse_num(parts[1])
        if beat is None:
            print("拍は数字で指定してください。")
            return
        track = int(parse_num(parts[2]) - 1) if len(parts) >= 3 and parse_num(parts[2]) else 0
        track = max(0, min(track, self.remix.track_count - 1))
        e = self.remix.add(obj, beat, track)
        idx = self.remix.entities.index(e) + 1
        print(f"追加しました。{self.entity_label(idx, e)}")

    def cmd_list(self):
        if not self.remix.entities:
            print("リミックスは空です。「検索」と「追加」でパターンを置いてください。")
            return
        print(f"エンティティ{len(self.remix.entities)}個:")
        for i, e in enumerate(self.remix.entities, 1):
            print(self.entity_label(i, e))

    def pick_entity(self, arg):
        num = parse_num(arg)
        if num is None or not (1 <= int(num) <= len(self.remix.entities)):
            print("エンティティ番号を指定してください。「一覧」で確認できます。")
            return None
        return self.remix.entities[int(num) - 1]

    def cmd_move(self, args):
        parts = args.split()
        if len(parts) < 2:
            print("使い方: 移動 <番号> <拍> [トラック番号]")
            return
        e = self.pick_entity(parts[0])
        if e is None:
            return
        beat = parse_num(parts[1])
        if beat is None:
            print("拍は数字で指定してください。")
            return
        e.beat = beat
        if len(parts) >= 3 and parse_num(parts[2]) is not None:
            e.track = max(0, min(int(parse_num(parts[2])) - 1, self.remix.track_count - 1))
        self.remix.entities.sort(key=lambda x: (x.beat, x.track))
        self.remix.dirty = True
        idx = self.remix.entities.index(e) + 1
        print(f"移動しました。{self.entity_label(idx, e)}")

    def cmd_resize(self, args):
        parts = args.split()
        if len(parts) < 2:
            print("使い方: 長さ <番号> <拍数>")
            return
        e = self.pick_entity(parts[0])
        if e is None:
            return
        w = parse_num(parts[1])
        if w is None or w <= 0:
            print("長さは正の数で指定してください。")
            return
        e.width = w
        self.remix.dirty = True
        print(f"長さを{w:g}拍にしました。")

    def cmd_delete(self, arg):
        e = self.pick_entity(arg)
        if e is None:
            return
        obj = self.db.resolve(e.datamodel)
        self.remix.entities.remove(e)
        self.remix.dirty = True
        print(f'削除しました: {obj.get("name", "?") if obj else e.datamodel}')

    def cmd_tempo(self, args):
        parts = args.split()
        if not parts:
            print("使い方: テンポ <BPM> [拍]")
            return
        bpm = parse_num(parts[0])
        if bpm is None or bpm <= 0:
            print("BPMは正の数で指定してください。")
            return
        beat = parse_num(parts[1]) if len(parts) >= 2 else 0.0
        beat = beat if beat is not None else 0.0
        for t in self.remix.tempo.changes:
            if abs(t.beat - beat) < 1e-6:
                t.bpm = bpm
                break
        else:
            self.remix.tempo.changes.append(TempoChange(beat, bpm))
        self.remix.tempo.sort()
        self.remix.dirty = True
        print(f"拍{beat:g}からテンポ{bpm:g}にしました。")

    def cmd_tempo_list(self):
        for i, t in enumerate(self.remix.tempo.changes, 1):
            print(f"{i}: 拍{t.beat:g} から BPM {t.bpm:g}")

    def cmd_tempo_delete(self, arg):
        num = parse_num(arg)
        ch = self.remix.tempo.changes
        if num is None or not (1 <= int(num) <= len(ch)):
            print("テンポ一覧の番号を指定してください。")
            return
        if len(ch) == 1:
            print("最後のテンポは削除できません。")
            return
        t = ch.pop(int(num) - 1)
        self.remix.dirty = True
        print(f"拍{t.beat:g}のテンポ変更を削除しました。")

    def cmd_music(self, arg):
        path = os.path.expanduser(arg.strip().strip('"').strip("'"))
        if not os.path.isfile(path):
            print("ファイルが見つかりません: " + path)
            return
        with open(path, "rb") as f:
            self.remix.music_bytes = f.read()
        self.remix.music_name = os.path.basename(path)
        self.remix.dirty = True
        buf = self.audio.decode(self.remix.music_bytes, self.remix.music_name)
        if buf is None:
            print("警告: この音楽ファイルをデコードできませんでした。")
        else:
            print(f"音楽を読み込みました: {self.remix.music_name}({len(buf) / SAMPLE_RATE:.1f}秒)")

    def cmd_music_start(self, arg):
        v = parse_num(arg)
        if v is None:
            print("秒数を数字で指定してください。例: 音楽開始 1.5")
            return
        self.remix.music_start_sec = v
        self.remix.dirty = True
        print(f"音楽開始位置を{v:g}秒にしました。")

    def cmd_volume(self, args):
        parts = args.split()
        if not parts:
            print("使い方: 音量 <パーセント> [拍]")
            return
        vol = parse_num(parts[0])
        beat = parse_num(parts[1]) if len(parts) >= 2 else 0.0
        if vol is None:
            print("パーセントを数字で指定してください。")
            return
        self.remix.music_volumes = [m for m in self.remix.music_volumes
                                    if abs(m.get("beat", 0) - beat) > 1e-6]
        self.remix.music_volumes.append({"beat": beat or 0.0, "width": 0.0, "volume": int(vol)})
        self.remix.dirty = True
        print(f"拍{beat or 0:g}から音楽音量{int(vol)}%にしました。")

    def cmd_play(self, arg):
        beat = parse_num(arg) if arg else self.remix.playback_start
        beat = beat if beat is not None else 0.0
        if not self.remix.entities and self.remix.music_bytes is None:
            print("リミックスが空です。")
            return
        print(f"拍{beat:g}から再生します。ミックス中...")
        if self.audio.play(self.remix, beat):
            print("再生中。「停止」で止まります。")
        else:
            print("再生できる音がありません。")

    def cmd_status(self):
        r = self.remix
        end = r.end_beat()
        sec = r.tempo.beats_to_seconds(end)
        print(f"エンティティ{len(r.entities)}個。長さ{end:g}拍(約{sec:.1f}秒)。")
        print(f"開始テンポ{r.tempo.changes[0].bpm:g}、テンポ変更{len(r.tempo.changes)}箇所。")
        print(f'音楽: {r.music_name or "なし"}(開始位置{r.music_start_sec:g}秒)')
        print(f'ファイル: {r.file_path or "未保存"}{"(未保存の変更あり)" if r.dirty else ""}')

    def cmd_save(self, arg):
        path = arg.strip() or self.remix.file_path
        if not path:
            print("ファイル名を指定してください。例: 保存 マイリミックス")
            return
        path = os.path.expanduser(path)
        if not path.lower().endswith(".rhre3"):
            path += ".rhre3"
        if not os.path.isabs(path):
            path = os.path.join(os.path.expanduser("~/Documents"), path)
        try:
            self.remix.save(path)
            print("保存しました: " + path)
        except Exception as ex:
            print("保存に失敗しました: " + str(ex))

    def cmd_open(self, arg):
        path = os.path.expanduser(arg.strip().strip('"').strip("'"))
        if not os.path.isfile(path):
            print("ファイルが見つかりません: " + path)
            return
        try:
            missing = self.remix.load(path)
        except Exception as ex:
            print("読み込みに失敗しました: " + str(ex))
            return
        print(f"開きました。エンティティ{len(self.remix.entities)}個。")
        if missing:
            print(f"注意: {len(missing)}個のエンティティが見つからずスキップされました。")

    def cmd_export(self, arg):
        if not arg.strip():
            print("使い方: 書き出し <ファイル名>(.wav .mp3 .ogg など)")
            return
        path = os.path.expanduser(arg.strip())
        if "." not in os.path.basename(path):
            path += ".wav"
        if not os.path.isabs(path):
            path = os.path.join(os.path.expanduser("~/Documents"), path)
        print("書き出し中...")
        try:
            self.audio.export(self.remix, path)
            print("書き出しました: " + path)
        except Exception as ex:
            print("書き出しに失敗しました: " + str(ex))

    # ---------- メインループ
    def run(self):
        aliases = {
            "s": "検索", "search": "検索", "けんさく": "検索",
            "g": "ゲーム", "game": "ゲーム",
            "p": "再生", "play": "再生", "さいせい": "再生",
            "stop": "停止", "ていし": "停止",
            "a": "追加", "add": "追加", "ついか": "追加",
            "l": "一覧", "list": "一覧", "いちらん": "一覧",
            "d": "削除", "del": "削除", "さくじょ": "削除",
            "m": "移動", "move": "移動", "いどう": "移動",
            "t": "テンポ", "tempo": "テンポ",
            "h": "ヘルプ", "help": "ヘルプ", "?": "ヘルプ",
            "q": "終了", "quit": "終了", "exit": "終了",
            "listen": "試聴", "しちょう": "試聴",
        }
        while True:
            try:
                line = input("コマンド> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            cmd, _, arg = line.partition(" ")
            cmd = aliases.get(cmd.lower(), cmd)
            arg = arg.strip()
            if cmd == "終了":
                if self.remix.dirty:
                    ans = input("未保存の変更があります。保存せずに終了しますか?(はい/いいえ)> ")
                    if ans.strip() not in ("はい", "y", "yes"):
                        continue
                break
            elif cmd == "ヘルプ":
                print(HELP)
            elif cmd == "検索":
                self.cmd_search(arg)
            elif cmd == "ゲーム":
                self.cmd_game(arg)
            elif cmd == "試聴":
                self.cmd_preview(arg)
            elif cmd == "追加":
                self.cmd_add(arg)
            elif cmd == "一覧":
                self.cmd_list()
            elif cmd == "移動":
                self.cmd_move(arg)
            elif cmd == "長さ":
                self.cmd_resize(arg)
            elif cmd == "削除":
                self.cmd_delete(arg)
            elif cmd == "テンポ一覧":
                self.cmd_tempo_list()
            elif cmd == "テンポ削除":
                self.cmd_tempo_delete(arg)
            elif cmd == "テンポ":
                self.cmd_tempo(arg)
            elif cmd == "音楽開始":
                self.cmd_music_start(arg)
            elif cmd == "音楽":
                self.cmd_music(arg)
            elif cmd == "音量":
                self.cmd_volume(arg)
            elif cmd == "再生":
                self.cmd_play(arg)
            elif cmd == "停止":
                self.audio.stop()
                print("停止しました。")
            elif cmd == "状態":
                self.cmd_status()
            elif cmd == "保存":
                self.cmd_save(arg)
            elif cmd == "開く":
                self.cmd_open(arg)
            elif cmd == "書き出し":
                self.cmd_export(arg)
            else:
                print("わからないコマンドです。「ヘルプ」で一覧を読み上げます。")
        self.audio.stop()
        shutil.rmtree(self.audio.tmpdir, ignore_errors=True)
        print("RHRE Accessを終了しました。")


if __name__ == "__main__":
    App().run()
