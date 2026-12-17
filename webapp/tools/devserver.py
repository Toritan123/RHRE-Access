#!/usr/bin/env python3
"""ブラウザ版(webapp/)を手元で確かめるための静的サーバー。

  python3 webapp/tools/devserver.py [ポート]     (既定 8790。Mac版の 8765 とは別)

http://127.0.0.1:8790/ でブラウザ版を開ける。
http://127.0.0.1:8790/?db=local なら、効果音を GitHub ではなく手元の
~/.rhre3/sfx/<ブランチ>(RHRE Access や RHRE が入れたデータベース)から読む。
手元のファイルは読むだけで、書き換えない。

  --scratch フォルダ   Python版との比べ合わせ用。/__scratch/<名前> でそのフォルダのファイルを読み書きできる
                       (書き出したWAVをページから送って、Python で数値を比べるため)
"""
import json
import os
import sys
import urllib.parse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

WEBAPP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SFX_PARENT = os.path.expanduser("~/.rhre3/sfx")
BRANCHES = ("master", "dev")
_index_cache = {}
SCRATCH = None


def local_index(branch):
    if branch in _index_cache:
        return _index_cache[branch]
    root = os.path.join(SFX_PARENT, branch)
    version = -1
    try:
        with open(os.path.join(root, "current.json"), encoding="utf-8") as f:
            version = json.load(f).get("v", -1)
    except (OSError, ValueError):
        pass
    paths = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in filenames:
            if fn.startswith("."):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                paths[rel] = os.path.getsize(full)
            except OSError:
                pass
    data = json.dumps({"version": version, "commit": "local-" + branch, "paths": paths}).encode("utf-8")
    _index_cache[branch] = data
    return data


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _scratch_path(self, path):
        if not SCRATCH or not path.startswith("/__scratch/"):
            return None
        name = path[len("/__scratch/"):]
        full = os.path.realpath(os.path.join(SCRATCH, name))
        return full if full.startswith(os.path.realpath(SCRATCH) + os.sep) else None

    def do_POST(self):
        path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
        full = self._scratch_path(path)
        if not full:
            self.send_error(404)
            return
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with open(full, "wb") as f:
            f.write(body)
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
        full = self._scratch_path(path)
        if full:
            if not os.path.isfile(full):
                self.send_error(404)
                return
            with open(full, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/__localdb/"):
            parts = path[len("/__localdb/"):].split("/", 1)
            branch = parts[0]
            if branch not in BRANCHES or len(parts) < 2:
                self.send_error(404)
                return
            if parts[1] == "index.json":
                body = local_index(branch)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            root = os.path.realpath(os.path.join(SFX_PARENT, branch))
            full = os.path.realpath(os.path.join(root, parts[1]))
            if not full.startswith(root + os.sep) or not os.path.isfile(full):
                self.send_error(404)
                return
            with open(full, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


def main():
    global SCRATCH
    args = sys.argv[1:]
    if "--scratch" in args:
        i = args.index("--scratch")
        SCRATCH = os.path.abspath(args[i + 1])
        del args[i:i + 2]
    port = int(args[0]) if args else 8790
    if port == 8765:
        sys.exit("8765 は Mac版の RHRE Access が使うので、別のポートにしてください")
    ThreadingHTTPServer.request_queue_size = 128      # ブラウザは一度にたくさん取りに来るので
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(Handler, directory=WEBAPP))
    print(f"http://127.0.0.1:{port}/ (手元のデータベースを使うときは ?db=local)")
    server.serve_forever()


if __name__ == "__main__":
    main()
