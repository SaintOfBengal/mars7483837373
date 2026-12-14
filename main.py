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

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
import requests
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
    title = info.get("title") or "Download"
    sent = _send_to_user(req.initData, path.read_bytes(), path.name,
                         f"⬇️ {title[:900]}\n\nVia MarsAi App 🚀")
    return {"title": title, "file": f"/file/{path.name}", "sent": sent}


@app.get("/file/{name}")
def file(name: str):
    path = OUT / Path(name).name
    if not path.exists():
        raise HTTPException(404, "File expired — download again.")
    return FileResponse(path, filename=path.name)


GROQ_KEY = os.environ.get("GROQ_KEY", "").strip()
_rate = {}


def _user_id(init_data: str) -> str:
    try:
        import json as _json
        pairs = dict(parse_qsl(init_data or "", keep_blank_values=True))
        return str(_json.loads(pairs.get("user", "{}")).get("id", "anon"))
    except Exception:
        return "anon"


def _rate_ok(uid: str, limit: int = 20) -> bool:
    now = time.time()
    hits = [t for t in _rate.get(uid, []) if now - t < 60]
    if len(hits) >= limit:
        return False
    hits.append(now)
    _rate[uid] = hits
    return True


class AiReq(BaseModel):
    messages: list
    initData: str = ""


@app.post("/ai")
def ai(req: AiReq):
    """AI Chat proxy — the Groq key lives only in Render env,
    never in the public app code. Users need no key."""
    if not _valid_init_data(req.initData):
        raise HTTPException(401, "Open this from the MarsAi app.")
    if not GROQ_KEY:
        raise HTTPException(503, "AI is being set up — try again soon.")
    if not _rate_ok(_user_id(req.initData)):
        raise HTTPException(429, "Slow down a little — try again in a minute.")
    msgs = [m for m in req.messages
            if isinstance(m, dict) and m.get("role") in ("system", "user", "assistant")
            and isinstance(m.get("content"), str)][:14]
    for m in msgs:
        m["content"] = m["content"][:4000]
    r = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {GROQ_KEY}"},
        json={"model": "openai/gpt-oss-120b", "messages": msgs,
              "temperature": 0.7, "max_tokens": 1200},
        timeout=60)
    if r.status_code != 200:
        raise HTTPException(502, "AI is busy right now — try again.")
    return {"reply": r.json()["choices"][0]["message"]["content"]}


@app.post("/transcribe")
async def transcribe(file: UploadFile = File(...), initData: str = Form("")):
    if not _valid_init_data(initData):
        raise HTTPException(401, "Open this from the MarsAi app.")
    if not GROQ_KEY:
        raise HTTPException(503, "Speech is being set up — try again soon.")
    if not _rate_ok(_user_id(initData), limit=10):
        raise HTTPException(429, "Slow down a little — try again in a minute.")
    data = await file.read()
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(400, "Audio too large (max 25 MB).")
    r = requests.post(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {GROQ_KEY}"},
        files={"file": (file.filename or "audio.webm", data)},
        data={"model": "whisper-large-v3-turbo"},
        timeout=120)
    if r.status_code != 200:
        raise HTTPException(502, "Transcription failed — try again.")
    return {"text": r.json().get("text", "")}


# ---- deliver files into the user's bot chat ----
def _send_to_user(init_data: str, data: bytes, filename: str,
                  caption: str = "") -> bool:
    """Send a file to the Mini App user through the bot, so every
    result lands in their bot inbox instead of a browser download."""
    uid = _user_id(init_data)
    if not BOT_TOKEN or uid == "anon" or len(data) > 49 * 1024 * 1024:
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument",
            data={"chat_id": uid, "caption": caption[:1000]},
            files={"document": (filename, data)}, timeout=120)
        return r.status_code == 200
    except Exception:
        return False


@app.post("/send-file")
async def send_file(file: UploadFile = File(...),
                    initData: str = Form(""), caption: str = Form("")):
    if not _valid_init_data(initData):
        raise HTTPException(401, "Open this from the MarsAi app.")
    data = await file.read()
    if len(data) > 49 * 1024 * 1024:
        raise HTTPException(400, "File too large for Telegram (max 49 MB).")
    ok = _send_to_user(initData, data, file.filename or "marsai-file",
                       caption or "📁 From MarsAi App 🚀")
    if not ok:
        raise HTTPException(502, "Could not send to your bot chat — "
                                 "open the bot and press Start first.")
    return {"ok": True, "sent": True}


# ---- temp mail via mail.tm, server-side (no CORS, no dead API) ----
_mail_tokens = {}


class MailReq(BaseModel):
    initData: str = ""
    address: str = ""


@app.post("/mail/new")
def mail_new(req: MailReq):
    if not _valid_init_data(req.initData):
        raise HTTPException(401, "Open this from the MarsAi app.")
    base = "https://api.mail.tm"
    dom = requests.get(base + "/domains", timeout=20).json()
    domain = dom["hydra:member"][0]["domain"]
    address = f"mars{uuid.uuid4().hex[:10]}@{domain}"
    password = uuid.uuid4().hex
    r = requests.post(base + "/accounts", timeout=20,
                      json={"address": address, "password": password})
    if r.status_code not in (200, 201):
        raise HTTPException(502, "Could not create inbox — retry.")
    tok = requests.post(base + "/token", timeout=20,
                        json={"address": address, "password": password})
    _mail_tokens[address] = tok.json().get("token", "")
    return {"address": address}


@app.post("/mail/inbox")
def mail_inbox(req: MailReq):
    if not _valid_init_data(req.initData):
        raise HTTPException(401, "Open this from the MarsAi app.")
    token = _mail_tokens.get(req.address, "")
    if not token:
        raise HTTPException(404, "Inbox expired — generate a new email.")
    r = requests.get("https://api.mail.tm/messages", timeout=20,
                     headers={"Authorization": f"Bearer {token}"})
    msgs = r.json().get("hydra:member", []) if r.status_code == 200 else []
    return {"messages": [{
        "id": m.get("id"), "subject": m.get("subject") or "(no subject)",
        "from": (m.get("from") or {}).get("address", ""),
        "intro": m.get("intro", "")} for m in msgs]}


@app.post("/mail/read")
def mail_read(req: MailReq, mid: str = ""):
    if not _valid_init_data(req.initData):
        raise HTTPException(401, "Open this from the MarsAi app.")
    token = _mail_tokens.get(req.address, "")
    if not token:
        raise HTTPException(404, "Inbox expired — generate a new email.")
    r = requests.get(f"https://api.mail.tm/messages/{mid}", timeout=20,
                     headers={"Authorization": f"Bearer {token}"})
    if r.status_code != 200:
        raise HTTPException(502, "Could not open message.")
    m = r.json()
    return {"subject": m.get("subject") or "(no subject)",
            "from": (m.get("from") or {}).get("address", ""),
            "text": m.get("text") or m.get("intro") or ""}
