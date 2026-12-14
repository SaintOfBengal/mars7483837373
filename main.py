"""MarsAi Mini App backend — downloaders inside the app.

Deploy free on Railway: New Project -> Deploy from GitHub repo
(this folder) -> it reads railway.json / requirements.txt.
Set env BOT_TOKEN to your bot token so only real Telegram
Mini App users can call it (initData HMAC check). Without
BOT_TOKEN it still runs but accepts anyone — set it.
"""
import hashlib
import hmac
import os
import re
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
import yt_dlp

app = FastAPI(title="MarsAi Backend")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"],
    allow_methods=["*"], allow_headers=["*"])

OUT = Path("/tmp/marsai-downloads")
OUT.mkdir(parents=True, exist_ok=True)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()


def _valid_init_data(init_data: str) -> bool:
    if not BOT_TOKEN:
        return True  # dev mode; set BOT_TOKEN in production
    if not init_data:
        return False
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    got = pairs.pop("hash", "")
    check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(),
                      hashlib.sha256).digest()
    calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(calc, got)


class DownloadReq(BaseModel):
    url: str
    initData: str = ""


@app.get("/")
def health():
    return {"ok": True, "service": "MarsAi Backend"}


@app.post("/download")
def download(req: DownloadReq):
    if not _valid_init_data(req.initData):
        raise HTTPException(401, "Open this from the MarsAi app.")
    url = req.url.strip()
    if not re.match(r"https?://", url):
        raise HTTPException(400, "Paste a valid link.")
    job = uuid.uuid4().hex[:12]
    opts = {
        "outtmpl": str(OUT / f"{job}.%(ext)s"),
        "format": "bv*[height<=720]+ba/b[height<=720]/b",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "max_filesize": 200 * 1024 * 1024,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = Path(ydl.prepare_filename(info))
            if not path.exists():
                found = list(OUT.glob(job + ".*"))
                if not found:
                    raise HTTPException(500, "Download produced no file.")
                path = found[0]
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Download failed: {str(e)[:180]}")
    return {"title": info.get("title") or "Download",
            "file": f"/file/{path.name}"}


@app.get("/file/{name}")
def file(name: str):
    path = OUT / Path(name).name
    if not path.exists():
        raise HTTPException(404, "File expired — download again.")
    return FileResponse(path, filename=path.name)
