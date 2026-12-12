"""
キーボードと見える画面の両方で使う編集機能。

- 複数のエンティティのコピーと貼り付け(RHREと同じ形式なので、RHREfreshとの間でも貼り付けられる)
- カスタムパターン(保存したパターン)。RHREfresh・RHRE3の保存パターンもそのまま読める
- 拍子(RHREと同じ数え方)とメトロノームの音
"""
import json
import math
import os
import uuid as uuidlib

import numpy as np

from remixvoice import RemixEntity, SAMPLE_RATE, default_duration, app_data_dir

KNOWN_ENTITY_KEYS = {"type", "beat", "track", "width", "height", "datamodel", "semitone", "volume", "stopAtEnd"}


# ---------------------------------------------------------------- エンティティ ⇔ RHREの形式
def entity_to_node(e, beat_base=0.0, track_base=0):
    node = dict(getattr(e, "extra", {}) or {})
    node.update({"type": "model", "beat": round(e.beat - beat_base, 6), "track": e.track - track_base,
                 "width": e.width, "height": e.height, "datamodel": e.datamodel})
    if e.semitone:
        node["semitone"] = e.semitone
    if e.volume != 100:
        node["volume"] = e.volume
    if getattr(e, "stop_at_end", False):
        node["stopAtEnd"] = True
    return node


def node_to_entity(db, node, beat, track):
    obj = db.resolve(node.get("datamodel", ""))
    dm = obj["_fullId"] if obj else node.get("datamodel", "")
    width = node.get("width")
    if width is None:
        width = default_duration(obj) if obj else 1.0
    return RemixEntity(dm, beat, track, float(width), int(node.get("height", 1) or 1),
                       int(node.get("semitone", 0) or 0), int(node.get("volume", 100) or 100),
                       bool(node.get("stopAtEnd", False)),
                       extra={k: v for k, v in node.items() if k not in KNOWN_ENTITY_KEYS})


def entities_to_clip(entities):
    """RHREのコピーと同じ形: 先頭の拍と一番上のトラックを0にしたエンティティのJSON配列"""
    if not entities:
        return "[]"
    b0 = min(e.beat for e in entities)
    t0 = min(e.track for e in entities)
    return json.dumps([entity_to_node(e, b0, t0) for e in sorted(entities, key=lambda x: (x.beat, x.track))],
                      ensure_ascii=False)


def clip_to_nodes(text):
    """貼り付けられた文字列をエンティティの一覧に。RHREのパターンでなければ None"""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, list) or not data:
        return None
    nodes = [n for n in data if isinstance(n, dict) and n.get("datamodel") and n.get("type", "model") == "model"]
    return nodes or None


def nodes_span(db, nodes):
    """パターン全体の長さ(拍)とトラック数"""
    end = 0.0
    tracks = 1
    for n in nodes:
        end = max(end, float(n.get("beat", 0)) + float(n.get("width", 1) or 1))
        tracks = max(tracks, int(n.get("track", 0)) + 1)
    return end, tracks


def place_nodes(remix, db, nodes, beat, prefer_track=None):
    """カーソルの拍にパターンを置く。重ならない一番上のトラックを探す(無理なら一番上)。
    prefer_track があり、そこから置けるならそのトラックから置く"""
    _, tracks = nodes_span(db, nodes)

    def fits(t0):
        if t0 + tracks > remix.track_count:
            return False
        for n in nodes:
            nb = beat + float(n.get("beat", 0))
            nw = float(n.get("width", 1) or 1)
            nt = t0 + int(n.get("track", 0))
            for e in remix.entities:
                if e.track == nt and e.beat < nb + nw and nb < e.beat + e.width:
                    return False
        return True

    if prefer_track is not None and 0 <= prefer_track < remix.track_count and fits(prefer_track):
        base = prefer_track
    else:
        base = next((t for t in range(remix.track_count) if fits(t)), 0)
    added = []
    for n in nodes:
        t = min(base + int(n.get("track", 0)), remix.track_count - 1)
        e = node_to_entity(db, n, round(beat + float(n.get("beat", 0)), 6), t)
        remix.entities.append(e)
        added.append(e)
    remix.entities.sort(key=lambda x: (x.beat, x.track))
    remix.dirty = True
    return added


# ---------------------------------------------------------------- カスタムパターン
OWN_PATTERN_DIR = os.path.join(app_data_dir("RemixVoice"), "storedPatterns")
PATTERN_SOURCES = [
    ("own", OWN_PATTERN_DIR, "RemixVoice"),
    ("rhrefresh", os.path.expanduser("~/.rhrefresh/storedPatterns"), "RHREfresh"),
    # RHREfresh 4.0.1 からの置き場所(Mac、Windows、Linux)
    ("rhrefresh4", os.path.expanduser("~/Library/Application Support/RHREfresh/storedPatterns"), "RHREfresh"),
    ("rhrefresh4w", os.path.expanduser("~/AppData/Roaming/RHREfresh/storedPatterns"), "RHREfresh"),
    ("rhrefresh4l", os.path.expanduser("~/.config/RHREfresh/storedPatterns"), "RHREfresh"),
    ("rhre3", os.path.expanduser("~/.rhre3/storedPatterns"), "RHRE"),
]
STORED_GAME_ID = "__stored__"


def list_patterns(db):
    """保存したパターンの一覧。同じuuidはRemixVoice→RHREfresh→RHREの順に先のものを使う"""
    seen = set()
    out = []
    for src, folder, label in PATTERN_SOURCES:
        if not os.path.isdir(folder):
            continue
        for fn in sorted(os.listdir(folder)):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(folder, fn), encoding="utf-8") as f:
                    p = json.load(f)
                nodes = clip_to_nodes(p.get("data", ""))
            except (OSError, ValueError, AttributeError):
                continue
            if not nodes or p.get("uuid") in seen:
                continue
            seen.add(p.get("uuid"))
            end, tracks = nodes_span(db, nodes)
            out.append({"id": f"stored:{src}:{p.get('uuid')}", "name": p.get("name") or "名前なし",
                        "source": label, "own": src == "own", "nodes": nodes,
                        "dur": round(end, 3), "count": len(nodes), "tracks": tracks,
                        "file": os.path.join(folder, fn)})
    out.sort(key=lambda p: (not p["own"], p["name"].lower()))
    return out


def get_pattern(db, pid):
    return next((p for p in list_patterns(db) if p["id"] == pid), None)


def save_pattern(name, entities):
    os.makedirs(OWN_PATTERN_DIR, exist_ok=True)
    uid = str(uuidlib.uuid4())
    data = {"uuid": uid, "name": (name or "名前なし")[:40], "data": entities_to_clip(entities)}
    with open(os.path.join(OWN_PATTERN_DIR, uid + ".json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return f"stored:own:{uid}"


def delete_pattern(db, pid):
    p = get_pattern(db, pid)
    if not p or not p["own"]:
        return False
    os.remove(p["file"])
    return True


def rename_pattern(db, pid, name):
    p = get_pattern(db, pid)
    if not p or not p["own"]:
        return False
    with open(p["file"], encoding="utf-8") as f:
        data = json.load(f)
    data["name"] = (name or "名前なし")[:40]
    with open(p["file"], "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return True


# ---------------------------------------------------------------- 拍子
def sorted_signatures(sigs):
    return sorted((s for s in sigs if isinstance(s, dict)), key=lambda s: float(s.get("beat", 0)))


def renumber_signatures(sigs):
    """RHREと同じ「何小節目から始まるか」を付け直す"""
    out = []
    for s in sorted_signatures(sigs):
        s = dict(s)
        s["divisions"] = max(1, int(s.get("divisions", 4)))
        s["beatUnit"] = int(s.get("beatUnit", 4)) or 4
        if not out:
            s["measure"] = 1
        else:
            measure, part = measure_at(out, float(s["beat"]))
            s["measure"] = measure + (0 if part == 0 else 1)
        out.append(s)
    return out


def measure_at(sigs, beat):
    """(小節番号, 小節の中の何拍目[0から]) 。拍子が無いところは (-1, -1)"""
    cur = None
    for s in sorted_signatures(sigs):
        if float(s.get("beat", 0)) <= beat + 1e-9:
            cur = s
    if cur is None or beat < 0:
        return -1, -1
    frac = 4.0 / (int(cur.get("beatUnit", 4)) or 4)
    per = max(1, int(cur.get("divisions", 4)))
    diff = beat - float(cur.get("beat", 0))
    return int(diff / (frac * per) + 1e-9) + int(cur.get("measure", 1)), int(diff / frac + 1e-9) % per


# ---------------------------------------------------------------- メトロノーム
def _click(freq, length=0.035, gain=0.5):
    n = int(length * SAMPLE_RATE)
    t = np.arange(n) / SAMPLE_RATE
    wave = np.sin(2 * np.pi * freq * t) * np.exp(-t * 90) * gain
    return np.stack([wave, wave], axis=1).astype(np.float32)


CLICK_NORMAL = _click(1100)
CLICK_ACCENT = _click(1650, gain=0.6)


def metronome_ticks(sigs, start_beat, end_beat):
    """[(拍, 小節の頭か)]。RHREと同じく、拍子があればその音符単位ごと、無ければ1拍ごと"""
    ticks = []
    sigs = sorted_signatures(sigs)
    b = math.ceil(start_beat - 1e-9)
    if sigs:
        # 拍子ごとの区間で音符単位に刻む
        bounds = [float(s["beat"]) for s in sigs] + [end_beat]
        if start_beat < bounds[0]:
            for x in range(math.ceil(start_beat - 1e-9), math.ceil(min(bounds[0], end_beat) - 1e-9)):
                ticks.append((float(x), False))
        for i, s in enumerate(sigs):
            frac = 4.0 / (int(s.get("beatUnit", 4)) or 4)
            seg_start, seg_end = bounds[i], bounds[i + 1]
            k = max(0, math.ceil((start_beat - seg_start) / frac - 1e-9))
            while seg_start + k * frac < min(seg_end, end_beat) - 1e-9:
                beat = seg_start + k * frac
                _, part = measure_at(sigs, beat)
                ticks.append((beat, part == 0))
                k += 1
    else:
        while b < end_beat:
            ticks.append((float(b), False))
            b += 1
    return ticks


def add_metronome(buf, tempo, sigs, from_beat, offset_sec):
    """buf(from_beatの時刻が offset_sec にある)にメトロノームの音を足す"""
    total_sec = len(buf) / SAMPLE_RATE
    start_sec = tempo.beats_to_seconds(from_beat)
    # 終わりの拍を秒から逆算(テンポ変化に対応するため少しずつ進める)
    end_beat = from_beat
    while tempo.beats_to_seconds(end_beat) - start_sec + offset_sec < total_sec and end_beat < from_beat + 20000:
        end_beat += 1
    for beat, accent in metronome_ticks(sigs, from_beat, end_beat):
        pos = int((tempo.beats_to_seconds(beat) - start_sec + offset_sec) * SAMPLE_RATE)
        click = CLICK_ACCENT if accent else CLICK_NORMAL
        if 0 <= pos < len(buf):
            n = min(len(click), len(buf) - pos)
            buf[pos:pos + n] += click[:n]
    return buf
