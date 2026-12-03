"""Instagram tools for the trip: list the posts shared in the group chat and the
shared collection, then download, transcribe and OCR each one. No browser needed.

Needs a checkout of igtriage (for its transcription/OCR helpers and its venv, which
has requests, yt-dlp, faster-whisper and RapidOCR) and ffmpeg. igtriage is found at
../igtriage or $IGTRIAGE_DIR; ffmpeg on PATH or in $FFMPEG_DIR.

  PY=../igtriage/.venv/Scripts/python.exe      # bin/python on Linux/macOS
  $PY -I tools/ig.py sync                 # everything: find new posts, analyze them
  $PY -I tools/ig.py chat                 # list post codes shared in the chat
  $PY -I tools/ig.py collection           # list post codes in the shared collection
  $PY -I tools/ig.py analyze CODE [CODE]  # download + transcript + OCR + comments
  $PY -I tools/ig.py sheet CODE           # contact sheet of a post's frames (to eyeball)

Defaults (chat thread, collection, cookies) are below and can be overridden with flags.

Cookies: must be for the Instagram account that is IN the chat (igtriage's
cookies are a different account). One-time setup, and again whenever Instagram
logs the session out:
  1. In Chrome on instagram.com: DevTools > Application > Cookies > instagram.com,
     copy the values of `sessionid` and `csrftoken`.
  2. Put them in the project's .env:   IG_SESSIONID=...   IG_CSRFTOKEN=...
  3. $PY -I tools/ig.py cookies        (writes .secrets/ig_cookies.txt)

Output per post, in media/<code>/:
  info.json       creator, caption, date, type, source (chat/collection)
  comments.txt    top comments (hidden place names often show up here)
  transcript.txt  speech (faster-whisper)
  ocr.txt         on-screen text, frame every --frame-step seconds (RapidOCR)
  frames/         the frames, <code>_NNN.jpg
media/index.json lists every known code with its source and creator.
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import pathlib
import random
import re
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
IGTRIAGE = pathlib.Path(os.environ.get("IGTRIAGE_DIR", ROOT.parent / "igtriage"))
sys.path.insert(0, str(IGTRIAGE))
MEDIA = ROOT / "media"
INDEX = MEDIA / "index.json"
BASE = "https://www.instagram.com"

DEFAULTS = {
    "thread": "1164875092858238",          # "Canada Circle Jerk" group chat
    "collection": "1141503165366155",      # shared "canada" collection
    "cookies": str(ROOT / ".secrets" / "ig_cookies.txt"),
}
ENV = ROOT / ".env"
# Chat history query, captured once from instagram.com's own request (Dec 2026).
# If Instagram changes it, the error says so: re-capture doc_id/variables from the
# /api/graphql request the chat page sends when you scroll up.
CHAT_DOC_ID = "29008944932098151"
CHAT_QUERY_NAME = "IGDMessageListOffMsysQuery"
CHAT_VARS = {"before": None, "first": 20, "last": None, "newer_than_message_id": None,
             "older_than_message_id": None,
             "__relay_internal__pv__IGDInitialMessagePageCountrelayprovider": 20}
POST_CODE = re.compile(r'instagram\.com\\?/(?:p|reel|reels)\\?/([A-Za-z0-9_-]{8,})')
SHORTCODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------- session

class NotData(Exception):
    """Instagram answered with its web page instead of JSON."""


class Insta:
    def __init__(self, cookies: str, delay: float):
        import requests
        jar = http.cookiejar.MozillaCookieJar(cookies)
        jar.load(ignore_discard=True, ignore_expires=True)
        self.s = requests.Session()
        for c in jar:
            self.s.cookies.set_cookie(c)
        csrf = self.s.cookies.get("csrftoken", domain=".instagram.com") or ""
        self.s.headers.update({
            "User-Agent": UA, "Accept": "*/*", "X-IG-App-ID": "936619743392459",
            "X-CSRFToken": csrf, "X-Requested-With": "XMLHttpRequest",
            "X-ASBD-ID": "359341", "X-IG-WWW-Claim": "0", "Referer": f"{BASE}/",
        })
        self.cookies_path = cookies
        self.delay = delay
        self._last = 0.0

    def _pace(self) -> None:
        wait = self.delay + random.random() - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def request(self, method: str, path: str, **kw):
        backoff = 30
        for attempt in range(4):
            self._pace()
            r = self.s.request(method, BASE + path, timeout=60, **kw)
            if r.status_code == 429 or "wait a few minutes" in r.text[:2000].lower():
                log(f"  rate limited; waiting {backoff}s (try {attempt + 1}/4)")
                time.sleep(backoff)
                backoff *= 2
                continue
            if "json" not in r.headers.get("content-type", ""):
                raise NotData(
                    f"{path} returned a web page (HTTP {r.status_code}), not data. The cookies in "
                    f"{self.cookies_path} are stale or belong to an account without access. "
                    "Refresh them (see the top of this file) or pass --cookies.")
            return r
        raise SystemExit("Instagram kept rate limiting; try again later.")

    def get(self, path: str, **params) -> dict:
        return self.request("GET", path, params=params).json()

    def page_tokens(self, path: str) -> tuple[str, str]:
        self._pace()
        html = self.s.get(BASE + path, timeout=60).text
        dtsg = re.search(r'"DTSGInitialData",\[\],\{"token":"([^"]+)"', html)
        lsd = re.search(r'"LSD",\[\],\{"token":"([^"]+)"', html)
        if not (dtsg and lsd):
            raise NotData(f"no page tokens on {path}: cookies stale or not logged in ({self.cookies_path})")
        return dtsg.group(1), lsd.group(1)


# ---------------------------------------------------------------- listing

def chat_codes(ig: Insta, thread: str) -> list[str]:
    """Every post/reel code shared in a DM thread, newest first."""
    dtsg, lsd = ig.page_tokens(f"/direct/t/{thread}/")
    codes: list[str] = []
    after = None
    for _ in range(200):
        variables = {**CHAT_VARS, "after": after, "id": thread}
        r = ig.request("POST", "/api/graphql", data={
            "fb_dtsg": dtsg, "lsd": lsd, "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": CHAT_QUERY_NAME, "server_timestamps": "true",
            "doc_id": CHAT_DOC_ID, "variables": json.dumps(variables)},
            headers={"X-FB-LSD": lsd, "X-FB-Friendly-Name": CHAT_QUERY_NAME})
        text = r.text
        if '"errors"' in text[:200]:
            raise SystemExit(f"chat query rejected; re-capture CHAT_DOC_ID/CHAT_VARS: {text[:300]}")
        codes += POST_CODE.findall(text)
        info = (re.findall(r'"page_info":\{[^}]*\}', text) or [""])[-1]
        cursor = re.search(r'"end_cursor":"([^"]+)"', info)
        if '"has_next_page":true' not in info or not cursor:
            break
        after = cursor.group(1)
    return list(dict.fromkeys(codes))


def collection_codes(ig: Insta, collection: str) -> list[str]:
    codes: list[str] = []
    cursor = None
    for _ in range(100):
        data = ig.get(f"/api/v1/feed/collection/{collection}/posts/", **({"max_id": cursor} if cursor else {}))
        for it in data.get("items", []):
            code = (it.get("media") or it).get("code")
            if code:
                codes.append(code)
        cursor = data.get("next_max_id")
        if not (cursor and data.get("more_available", True)):
            break
    return list(dict.fromkeys(codes))


# ---------------------------------------------------------------- analysis

def code_to_pk(code: str) -> int:
    pk = 0
    for ch in code[:11]:
        pk = pk * 64 + SHORTCODE_ALPHABET.index(ch)
    return pk


def fetch_meta(ig: Insta, code: str, outdir: pathlib.Path, n_comments: int) -> dict:
    """Caption, creator, images and comments via the web API."""
    pk = code_to_pk(code)
    item = ig.get(f"/api/v1/media/{pk}/info/")["items"][0]
    meta = {
        "code": code, "url": f"{BASE}/p/{code}/",
        "username": (item.get("user") or {}).get("username"),
        "caption": ((item.get("caption") or {}) or {}).get("text"),
        "taken_at": item.get("taken_at"), "media_type": item.get("media_type"),
    }
    pieces = item.get("carousel_media") or [item]
    meta["images"] = [((p.get("image_versions2") or {}).get("candidates") or [{}])[0].get("url")
                      for p in pieces if p.get("media_type") == 1]
    try:
        lines = fetch_comments(ig, pk, n_comments)
    except NotData:
        log(f"  {code}: comments unavailable with these cookies")
        return meta
    (outdir / "comments.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return meta


def fetch_comments(ig: Insta, pk: int, n_comments: int) -> list[str]:
    lines, cursor = [], None
    while len(lines) < n_comments:
        params = {"can_support_threading": "true", **({"min_id": cursor} if cursor else {})}
        data = ig.get(f"/api/v1/media/{pk}/comments/", **params)
        for c in data.get("comments", []):
            lines.append(f"@{(c.get('user') or {}).get('username')} ({c.get('comment_like_count', 0)} likes): {c.get('text', '')}")
        cursor = data.get("next_min_id")
        if not cursor:
            break
    return lines[:n_comments]


def download(ig: Insta, code: str, outdir: pathlib.Path, meta: dict, cookies: str) -> list[pathlib.Path]:
    files = sorted(p for p in outdir.glob(f"{code}_*") if p.suffix.lower() in VIDEO_EXTS | IMAGE_EXTS)
    if files:
        return files
    for i, url in enumerate(u for u in meta.get("images", []) if u):
        dest = outdir / f"{code}_img{i + 1:02d}.jpg"
        ig._pace()
        dest.write_bytes(ig.s.get(url, timeout=60).content)
    if meta.get("media_type") != 1:  # videos and carousels with videos
        import yt_dlp
        opts = {"quiet": True, "no_warnings": True, "noplaylist": False, "socket_timeout": 60,
                "outtmpl": str(outdir / f"{code}_%(autonumber)s.%(ext)s"), "cookiefile": cookies}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([f"{BASE}/p/{code}/"])
        except Exception as exc:  # image-only posts make yt-dlp fail; that's fine
            log(f"  yt-dlp: {str(exc)[:120]}")
    for part in outdir.glob("*.part"):
        part.unlink()
    return sorted(p for p in outdir.glob(f"{code}_*") if p.suffix.lower() in VIDEO_EXTS | IMAGE_EXTS)


def analyze(ig: Insta, code: str, args, source: str | None = None) -> None:
    import ig_extract as ix  # igtriage: whisper, OCR, ffmpeg helpers
    outdir = MEDIA / code
    frames = outdir / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    info_path = outdir / "info.json"
    meta = json.loads(info_path.read_text(encoding="utf-8")) if info_path.exists() else {}
    if args.force or not (outdir / "comments.txt").exists() or "username" not in meta:
        try:
            meta = {**meta, **fetch_meta(ig, code, outdir, args.comments)}
        except NotData as exc:
            log(f"  {code}: no API metadata ({exc}); using yt-dlp only")
    if source:
        meta["sources"] = sorted(set(meta.get("sources", [])) | {source})
    info_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    if (outdir / "ocr.txt").exists() and not args.force:
        log(f"{code}: already analyzed (use --force to redo)")
        return
    files = download(ig, code, outdir, meta, args.cookies)
    if not files:
        raise RuntimeError("nothing downloaded")
    transcripts, frame_lines = [], []
    for f in files:
        if f.suffix.lower() in VIDEO_EXTS:
            duration, has_audio = ix.probe(f)
            if has_audio:
                wav = outdir / f"{f.stem}.wav"
                ix.extract_audio(f, wav)
                text, secs = ix.transcribe(wav, args)
                wav.unlink(missing_ok=True)
                transcripts.append(f"[{f.name}, {secs:.0f}s speech]\n{text}")
            t, i = 0.3, 0
            while t < duration:
                frame = frames / f"{f.stem}_{i:03d}.jpg"
                ix.extract_frame(f, t, frame)
                frame_lines.append(ix.ocr_image(frame))
                t += args.frame_step
                i += 1
        else:
            frame_lines.append(ix.ocr_image(f))
    onscreen, _p, _s = ix.merge_ocr(frame_lines)
    (outdir / "transcript.txt").write_text("\n\n".join(transcripts) + "\n", encoding="utf-8")
    (outdir / "ocr.txt").write_text(onscreen + "\n", encoding="utf-8")
    log(f"{code}: {len(files)} file(s), {len(frame_lines)} frames read")


def sheet(code: str, cols: int) -> pathlib.Path:
    """One image with all of a post's frames, for a quick look."""
    frames = sorted((MEDIA / code / "frames").glob("*.jpg"))
    if not frames:
        raise SystemExit(f"no frames for {code}; run analyze first")
    out = MEDIA / code / "sheet.jpg"
    rows = -(-len(frames) // cols)
    pattern = str(frames[0].parent / (frames[0].stem.rsplit("_", 1)[0] + "_%03d.jpg"))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", pattern,
                    "-vf", f"scale=240:-1,tile={cols}x{rows}", "-frames:v", "1", str(out)], check=True)
    return out


# ---------------------------------------------------------------- index + CLI

def write_cookies(out: pathlib.Path) -> None:
    """Build a Netscape cookies file from IG_SESSIONID / IG_CSRFTOKEN in .env."""
    if not ENV.exists():
        raise SystemExit(f"create {ENV} with IG_SESSIONID=... and IG_CSRFTOKEN=... (see --help)")
    env = dict(line.split("=", 1) for line in ENV.read_text(encoding="utf-8").splitlines()
               if "=" in line and not line.lstrip().startswith("#"))
    sid = env.get("IG_SESSIONID", "").strip().strip('"')
    csrf = env.get("IG_CSRFTOKEN", "").strip().strip('"')
    if not (sid and csrf):
        raise SystemExit(f"{ENV} needs both IG_SESSIONID and IG_CSRFTOKEN")
    import urllib.parse
    uid = re.split(":", urllib.parse.unquote(sid))[0]
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = [("sessionid", sid), ("csrftoken", csrf), ("ds_user_id", uid)]
    lines = ["# Netscape HTTP Cookie File"]
    lines += ["\t".join([".instagram.com", "TRUE", "/", "TRUE", "1893456000", k, v]) for k, v in rows]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {out} for account id {uid}")


def load_index() -> dict:
    return json.loads(INDEX.read_text(encoding="utf-8")) if INDEX.exists() else {}


def save_index(index: dict) -> None:
    MEDIA.mkdir(exist_ok=True)
    INDEX.write_text(json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    if os.environ.get("FFMPEG_DIR"):
        os.environ["PATH"] = os.environ["FFMPEG_DIR"] + os.pathsep + os.environ["PATH"]
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cookies", default=DEFAULTS["cookies"])
    p.add_argument("--delay", type=float, default=2.0, help="seconds between Instagram requests")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chat"); c.add_argument("--thread", default=DEFAULTS["thread"])
    c = sub.add_parser("collection"); c.add_argument("--id", default=DEFAULTS["collection"])
    for name in ("analyze", "sync"):
        c = sub.add_parser(name)
        if name == "analyze":
            c.add_argument("codes", nargs="+")
        else:
            c.add_argument("--thread", default=DEFAULTS["thread"])
            c.add_argument("--id", default=DEFAULTS["collection"])
            c.add_argument("--skip-collection", action="store_true")
        c.add_argument("--force", action="store_true", help="redo posts already analyzed")
        c.add_argument("--comments", type=int, default=60)
        c.add_argument("--frame-step", type=float, default=2.0)
        c.add_argument("--model", default="small")
        c.add_argument("--device", default="cpu")
        c.add_argument("--compute-type", default="int8")
    c = sub.add_parser("sheet"); c.add_argument("code"); c.add_argument("--cols", type=int, default=6)
    sub.add_parser("cookies", help="write the cookies file from IG_SESSIONID/IG_CSRFTOKEN in .env")
    args = p.parse_args()

    if args.cmd == "cookies":
        write_cookies(pathlib.Path(args.cookies))
        return

    if args.cmd == "sheet":
        print(sheet(args.code, args.cols))
        return
    if not pathlib.Path(args.cookies).exists():
        raise SystemExit(f"no cookies at {args.cookies}: run the one-time setup in --help")
    ig = Insta(args.cookies, args.delay)
    try:
        if args.cmd == "chat":
            print(" ".join(chat_codes(ig, args.thread)))
        elif args.cmd == "collection":
            print(" ".join(collection_codes(ig, args.id)))
        else:
            import ig_extract as ix
            ix.require_tools()
            index = load_index()
            if args.cmd == "analyze":
                todo = {code: None for code in args.codes}
            else:
                todo = {code: "chat" for code in chat_codes(ig, args.thread)}
                if not args.skip_collection:
                    for code in collection_codes(ig, args.id):
                        todo.setdefault(code, "collection")
                new = [c for c in todo if c not in index]
                log(f"{len(todo)} posts found, {len(new)} new: {' '.join(new) or '-'}")
            failed = []
            for code, source in todo.items():
                try:
                    analyze(ig, code, args, source)
                    meta = json.loads((MEDIA / code / "info.json").read_text(encoding="utf-8"))
                    index[code] = {"sources": meta.get("sources", []), "username": meta.get("username"),
                                   "caption": (meta.get("caption") or "").split("\n")[0][:120]}
                    save_index(index)
                except Exception as exc:
                    log(f"{code}: FAILED {str(exc)[:200]}")
                    failed.append(code)
            log(f"done; failed: {failed or 'none'}")
    except NotData as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    main()
