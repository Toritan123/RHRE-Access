#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RHRE Access を Windows・Linux で起動する(Mac はアプリ版を使う)。

初回は必要な部品(numpy、soundfile、Pillow)を専用の場所に入れてから起動する。
すでに動いていれば、その画面をブラウザで開くだけにする。
使い方: python3 start.py [開く.rhre3]
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "app") if os.path.isdir(os.path.join(HERE, "app")) else HERE
NEEDED = ["numpy", "soundfile", "Pillow"]


def data_dir():
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/RHRE Access")
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~/AppData/Roaming"), "RHRE Access")
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "RHRE Access")


SUPPORT = data_dir()
VENV = os.path.join(SUPPORT, "venv")
VPY = os.path.join(VENV, "Scripts", "python.exe") if os.name == "nt" else os.path.join(VENV, "bin", "python3")
URL_FILE = os.path.join(SUPPORT, "url.txt")
LOG = os.path.join(SUPPORT, "log.txt")


def ui_lang():
    try:
        with open(os.path.join(SUPPORT, "settings.json"), encoding="utf-8") as f:
            lang = json.load(f).get("ui_lang")
        if lang in ("ja", "en"):
            return lang
    except Exception:
        pass
    try:
        if os.name == "nt":
            import ctypes
            return "ja" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x11 else "en"
        for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
            v = os.environ.get(var)
            if v:
                return "ja" if v.lower().startswith("ja") else "en"
    except Exception:
        pass
    return "en"


LANG = ui_lang()


def say(ja, en):
    print(ja if LANG == "ja" else en, flush=True)


def finish(code):
    # ダブルクリックで開いたウインドウがすぐ閉じて、案内を読めなくならないようにする
    if code and sys.stdin and sys.stdin.isatty():
        try:
            input("Enter")
        except Exception:
            pass
    sys.exit(code)


def running_url():
    try:
        with open(URL_FILE, encoding="utf-8") as f:
            url = f.read().strip()
        if url:
            urllib.request.urlopen(url, timeout=3).close()
            return url
    except Exception:
        pass
    return None


def has_parts(py):
    return subprocess.run([py, "-c", "import numpy, soundfile, PIL"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def setup():
    if os.path.exists(VPY) and has_parts(VPY):
        return
    say("RHRE Accessの初回準備をします。必要な部品をインターネットから取ってきます。1分から3分ほどかかります。",
        "Getting RHRE Access ready for the first time. It downloads the parts it needs; this takes 1 to 3 minutes.")
    os.makedirs(SUPPORT, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as log:
        log.write("=== setup %s ===\n" % time.ctime())
        log.flush()
        ok = True
        if not os.path.exists(VPY):
            ok = subprocess.run([sys.executable, "-m", "venv", VENV], stdout=log, stderr=log).returncode == 0
        if ok:
            subprocess.run([VPY, "-m", "pip", "install", "--upgrade", "pip"], stdout=log, stderr=log)
            ok = subprocess.run([VPY, "-m", "pip", "install"] + NEEDED, stdout=log, stderr=log).returncode == 0
    if not (ok and os.path.exists(VPY) and has_parts(VPY)):
        if not os.path.exists(VPY) and sys.platform.startswith("linux"):
            say("準備に失敗しました。Pythonのvenvが入っていないかもしれません。Debian・Ubuntuなら次を実行してから、もう一度起動してください。\n    sudo apt install python3-venv",
                "Setup failed. Python's venv may be missing. On Debian or Ubuntu run the following, then start RHRE Access again.\n    sudo apt install python3-venv")
        else:
            say("準備に失敗しました。インターネットにつながっているか確かめて、もう一度起動してください。",
                "Setup failed. Check your internet connection and start RHRE Access again.")
        say("詳しい記録: " + LOG, "Log: " + LOG)
        finish(1)
    say("準備ができました。", "Ready.")


def main():
    if sys.version_info < (3, 8):
        say("RHRE AccessにはPython 3.8以降が必要です。", "RHRE Access needs Python 3.8 or later.")
        finish(1)
    url = running_url()
    if url:
        webbrowser.open(url)
        return
    setup()
    env = dict(os.environ, RHRE_ACCESS_APP="1", PYTHONUNBUFFERED="1")
    if len(sys.argv) > 1:
        env["RHRE_ACCESS_OPEN"] = os.path.abspath(sys.argv[1])
    try:
        os.remove(URL_FILE)
    except OSError:
        pass
    say("RHRE Accessを起動しています…", "Starting RHRE Access…")
    log = open(LOG, "a", encoding="utf-8")
    log.write("=== start %s ===\n" % time.ctime())
    log.flush()
    kw = {}
    if os.name == "nt":
        # このウインドウを閉じてもRHRE Accessは動き続ける(画面を閉じると自分で終わる)
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    subprocess.Popen([VPY, "server.py", "--no-browser"], cwd=APP, env=env,
                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, **kw)
    for _ in range(180):
        url = running_url()
        if url:
            webbrowser.open(url)
            say("ブラウザで開きました: " + url, "Opened in your browser: " + url)
            return
        time.sleep(0.5)
    say("起動に時間がかかりすぎました。もう一度起動してください。記録: " + LOG,
        "RHRE Access took too long to start. Please start it again. Log: " + LOG)
    finish(1)


if __name__ == "__main__":
    main()
