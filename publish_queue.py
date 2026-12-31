"""Publish queue for the ZakAI bot.

The bot never touches the cloud browser. It only turns an incoming Telegram
video into a queue record that a dedicated publishing agent picks up later.

Backends (pick with --backend):
  telegram : the queue *is* a private Telegram chat. The video is posted there
             with a JSON caption; the publishing agent reads the chat, downloads
             the file and replies with status:"done". No public link, no extra
             account. Default.
  catbox   : upload the file to catbox.moe and append a JSONL line to a queue
             file. Needs the owner to have chosen catbox explicitly (public
             link, may not be deletable).
  hf       : upload the file to a Hugging Face dataset repo and append the JSONL
             line there. Needs a token with write scope.

Only stdlib is used so this runs on the Render image as is.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# Telegram Bot API limits.
TG_MAX_UPLOAD = 50 * 1024 * 1024      # bot upload ceiling
TG_MAX_CAPTION = 1024                  # caption characters
TG_API = "https://api.telegram.org"

# Refuse anything we cannot hand to the publishing agent intact.
MAX_FILE_BYTES = TG_MAX_UPLOAD

QUEUE_STATUSES = ("pending", "claimed", "done", "failed")


class QueueError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean(text: str | None, limit: int = 900) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_entry(
    file_path: str | Path,
    title: str,
    desc: str = "",
    channel: str = "",
    source: str = "telegram",
    file_url: str = "",
) -> dict:
    """The one queue record shape every backend writes."""
    path = Path(file_path)
    if not path.is_file():
        raise QueueError(f"file not found: {path}")
    size = path.stat().st_size
    if size == 0:
        raise QueueError("file is empty")
    if size > MAX_FILE_BYTES:
        raise QueueError(
            f"file is {size / 1048576:.1f} MB, over the {MAX_FILE_BYTES // 1048576} MB ceiling"
        )
    if not (title or "").strip():
        raise QueueError("title is required")
    return {
        "file_url": file_url,
        "file_name": path.name,
        "bytes": size,
        "title": _clean(title, 200),
        "desc": _clean(desc),
        "channel": _clean(channel, 120),
        "source": _clean(source, 40),
        "requested_at": _now(),
        "status": "pending",
    }


def entry_caption(entry: dict) -> str:
    """Compact JSON caption for the Telegram backend."""
    payload = {k: entry[k] for k in ("title", "desc", "channel", "source", "requested_at", "status")}
    text = json.dumps(payload, ensure_ascii=False)
    if len(text) <= TG_MAX_CAPTION:
        return text
    payload["desc"] = _clean(payload["desc"], 300)
    text = json.dumps(payload, ensure_ascii=False)
    return text[:TG_MAX_CAPTION]


def _multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    boundary = f"----zakai{int(time.time() * 1000)}"
    out = bytearray()
    for key, value in fields.items():
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode()
    for key, (filename, data, ctype) in files.items():
        out += (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"{key}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode()
        out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def _post(url: str, body: bytes, content_type: str, timeout: int = 300) -> bytes:
    req = urllib.request.Request(url, data=body, headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:400].decode("utf-8", "replace")
        raise QueueError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise QueueError(f"network error: {exc.reason}") from exc


def _post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 60) -> dict:
    body = json.dumps(payload).encode()
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:400].decode("utf-8", "replace")
        raise QueueError(f"HTTP {exc.code}: {detail}") from exc
    return json.loads(raw or b"{}")


# ---------------------------------------------------------------- telegram


def enqueue_telegram(entry: dict, file_path: str | Path, token: str, chat_id: str) -> dict:
    """Post the video plus its JSON caption to the queue chat."""
    if not token or not chat_id:
        raise QueueError("telegram backend needs token and chat_id")
    path = Path(file_path)
    data = path.read_bytes()
    fields = {"chat_id": str(chat_id), "caption": entry_caption(entry), "supports_streaming": "true"}
    body, ctype = _multipart(fields, {"video": (path.name, data, "video/mp4")})
    raw = _post(f"{TG_API}/bot{token}/sendVideo", body, ctype)
    resp = json.loads(raw or b"{}")
    if not resp.get("ok"):
        raise QueueError(f"telegram refused: {resp.get('description')}")
    msg = resp["result"]
    out = dict(entry)
    out["queue_ref"] = f"telegram:{chat_id}:{msg['message_id']}"
    out["message_id"] = msg["message_id"]
    return out


def mark_done_telegram(token: str, chat_id: str, message_id: int, link: str) -> dict:
    """Reply on the queue message so the record carries its own result."""
    payload = {
        "chat_id": str(chat_id),
        "reply_to_message_id": int(message_id),
        "text": json.dumps({"status": "done", "url": link, "at": _now()}, ensure_ascii=False),
        "allow_sending_without_reply": True,
    }
    return _post_json(f"{TG_API}/bot{token}/sendMessage", payload)


# ------------------------------------------------------------------ catbox


def enqueue_catbox(entry: dict, file_path: str | Path, queue_file: str | Path) -> dict:
    """Upload to catbox.moe, then append the record to a local JSONL queue file.

    The caller is responsible for having the owner's explicit choice of catbox:
    the link is public and the copy may not be deletable.
    """
    path = Path(file_path)
    body, ctype = _multipart({"reqtype": "fileupload"}, {"fileToUpload": (path.name, path.read_bytes(), "video/mp4")})
    url = _post("https://catbox.moe/user/api.php", body, ctype, timeout=600).decode().strip()
    if not url.startswith("http"):
        raise QueueError(f"catbox refused: {url[:200]}")
    out = dict(entry)
    out["file_url"] = url
    out["queue_ref"] = f"catbox:{url}"
    _append_jsonl(queue_file, out)
    return out


# ---------------------------------------------------------------------- hf


def enqueue_hf(entry: dict, file_path: str | Path, repo: str, token: str, queue_file: str = "queue.jsonl") -> dict:
    """Upload the video into an HF dataset repo and append the record there.

    Needs a token with write scope on `repo`. The public file URL is derived
    from the repo id, so the publishing agent can fetch it with a plain GET.
    """
    if not token:
        raise QueueError("hf backend needs a token with write scope")
    path = Path(file_path)
    target = f"videos/{int(time.time())}_{path.name}"
    url = (
        f"https://huggingface.co/datasets/{repo}/resolve/main/{urllib.parse.quote(target)}"
    )
    _hf_upload(repo, target, path.read_bytes(), token)
    out = dict(entry)
    out["file_url"] = url
    out["queue_ref"] = f"hf:{repo}:{target}"
    _hf_append_line(repo, queue_file, out, token)
    return out


def _hf_upload(repo: str, target: str, data: bytes, token: str) -> None:
    url = f"https://huggingface.co/api/datasets/{repo}/upload/main/{urllib.parse.quote(target)}"
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"},
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        raise QueueError(f"hf upload HTTP {exc.code}: {exc.read()[:300].decode('utf-8', 'replace')}") from exc


def _hf_append_line(repo: str, queue_file: str, entry: dict, token: str) -> None:
    """Append one JSONL line, keeping whatever is already in the queue file."""
    url = f"https://huggingface.co/datasets/{repo}/resolve/main/{urllib.parse.quote(queue_file)}"
    existing = ""
    try:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            existing = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise QueueError(f"hf queue read HTTP {exc.code}") from exc
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    _hf_upload(repo, queue_file, (existing + line).encode("utf-8"), token)


def _append_jsonl(queue_file: str | Path, entry: dict) -> None:
    path = Path(queue_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ------------------------------------------------------- http queue (app.py)

# The publishing agent cannot read a Telegram channel through the Bot API:
# there is no "chat history" method, and getUpdates is unavailable while the
# live bot holds a webhook (409 Conflict) and is consumed by whoever polls it.
# So the bot also serves the queue over its own HTTP API, and proxies the video
# bytes so the publishing agent never needs the bot token.

def tg_get_file(token: str, file_id: str) -> str:
    """Resolve a Telegram file_id to its downloadable file_path."""
    if not token or not file_id:
        raise QueueError("getFile needs token and file_id")
    req = urllib.request.Request(f"{TG_API}/bot{token}/getFile?file_id={urllib.parse.quote(file_id)}")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raise QueueError(f"getFile HTTP {exc.code}: {exc.read()[:200].decode('utf-8', 'replace')}") from exc
    if not data.get("ok"):
        raise QueueError(f"getFile refused: {data.get('description')}")
    return data["result"]["file_path"]


def tg_file_url(token: str, file_path: str) -> str:
    return f"{TG_API}/file/bot{token}/{file_path}"


def tg_stream(token: str, file_id: str, chunk: int = 65536):
    """Yield the video bytes for a file_id, for the bot's proxy route."""
    url = tg_file_url(token, tg_get_file(token, file_id))
    with urllib.request.urlopen(url, timeout=300) as resp:
        while True:
            block = resp.read(chunk)
            if not block:
                break
            yield block


def store_add(entry: dict, path) -> dict:
    """Append to the on-disk queue and return the stored record with an id."""
    items = store_list(path)
    rec = dict(entry)
    rec["id"] = f"q{int(time.time() * 1000)}"
    rec["status"] = "pending"
    items.append(rec)
    _store_write(path, items)
    return rec


def store_list(path, status=None) -> list:
    p = Path(path)
    if not p.exists():
        return []
    try:
        items = json.loads(p.read_text(encoding="utf-8") or "[]")
    except json.JSONDecodeError:
        return []
    if status:
        items = [i for i in items if i.get("status") == status]
    return items


def store_mark(path, item_id: str, status: str, url: str = "") -> dict:
    if status not in QUEUE_STATUSES:
        raise QueueError(f"unknown status {status}")
    items = store_list(path)
    for item in items:
        if item.get("id") == item_id:
            item["status"] = status
            item["updated_at"] = _now()
            if url:
                item["published_url"] = url
            _store_write(path, items)
            return item
    raise QueueError(f"no queue item {item_id}")


def _store_write(path, items: list) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


# -------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Queue a video for the publishing agent.")
    ap.add_argument("--file", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--desc", default="")
    ap.add_argument("--channel", default="")
    ap.add_argument("--backend", choices=("telegram", "catbox", "hf"), default="telegram")
    ap.add_argument("--token", default=os.environ.get("TG_BOT_TOKEN", ""))
    ap.add_argument("--chat-id", default=os.environ.get("PUBLISH_QUEUE_CHAT", ""))
    ap.add_argument("--queue-file", default=os.environ.get("PUBLISH_QUEUE_FILE", "queue.jsonl"))
    ap.add_argument("--repo", default=os.environ.get("PUBLISH_QUEUE_REPO", ""))
    ap.add_argument("--hf-token", default=os.environ.get("HF_TOKEN", ""))
    args = ap.parse_args(argv)

    entry = build_entry(args.file, args.title, args.desc, args.channel)
    if args.backend == "telegram":
        out = enqueue_telegram(entry, args.file, args.token, args.chat_id)
    elif args.backend == "catbox":
        out = enqueue_catbox(entry, args.file, args.queue_file)
    else:
        out = enqueue_hf(entry, args.file, args.repo, args.hf_token, args.queue_file)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
