from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Iterable

import requests


def _telegram_api(token: str, method: str) -> str:
    return f"https://api.telegram.org/bot{token}/{method}"


def _telegram_send_message_payload(chat_id: str, text: str) -> bytes:
    payload = {
        "chat_id": str(chat_id or "").strip(),
        "text": str(text or ""),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def split_telegram_message_text(text: str, *, chunk_size: int = 3500) -> list[str]:
    raw = str(text or "")
    limit = max(1, int(chunk_size))
    if len(raw) <= limit:
        return [raw]

    def _split_long_block(block: str) -> list[str]:
        chunks: list[str] = []
        current: list[str] = []
        current_len = 0
        for line in block.splitlines():
            line_len = len(line) + 1
            if line_len > limit:
                if current:
                    chunks.append("\n".join(current))
                    current = []
                    current_len = 0
                start = 0
                while start < len(line):
                    end = min(start + limit, len(line))
                    chunks.append(line[start:end])
                    start = end
                continue
            if current and current_len + line_len > limit:
                chunks.append("\n".join(current))
                current = [line]
                current_len = line_len
            else:
                current.append(line)
                current_len += line_len
        if current:
            chunks.append("\n".join(current))
        return chunks

    blocks = [block for block in raw.split("\n\n") if block.strip()]
    chunks: list[str] = []
    current = ""
    for block in blocks:
        if len(block) > limit:
            if current.strip():
                chunks.append(current)
                current = ""
            chunks.extend(_split_long_block(block))
            continue
        candidate = f"{current}\n\n{block}".strip() if current.strip() else block
        if current.strip() and len(candidate) > limit:
            chunks.append(current)
            current = block
        else:
            current = candidate
    if current.strip():
        chunks.append(current)
    return chunks or [raw]


def send_telegram_message(token: str, chat_id: str, text: str, *, chunk_size: int = 3500) -> None:
    chunks = split_telegram_message_text(text, chunk_size=chunk_size)
    for chunk_idx, chunk in enumerate(chunks, start=1):
        if not str(chunk or "").strip():
            continue
        success = False
        last_error = ""
        for attempt in range(1, 4):
            try:
                response = requests.post(
                    _telegram_api(token, "sendMessage"),
                    data=_telegram_send_message_payload(chat_id, chunk),
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    timeout=30,
                )
                response.raise_for_status()
                payload = response.json()
                if payload.get("ok"):
                    success = True
                    break
                last_error = f"Payload not ok: {payload}"
            except Exception as exc:
                last_error = str(exc)
            if attempt < 3:
                time.sleep(2)
        if not success:
            print(f"[ERROR] Failed to send Telegram message chunk {chunk_idx}/{len(chunks)} after 3 attempts. Last error: {last_error}")


def send_telegram_messages(token: str, chat_id: str, texts: Iterable[str], *, chunk_size: int = 3500) -> None:
    for index, text in enumerate(list(texts or []), start=1):
        if not str(text or "").strip():
            continue
        print(f"[SCAN] Sending Telegram message {index}...")
        send_telegram_message(token, chat_id, str(text), chunk_size=chunk_size)


def send_telegram_document(token: str, chat_id: str, file_path: Path, caption: str = "") -> None:
    success = False
    last_error = ""
    for attempt in range(1, 4):
        try:
            with file_path.open("rb") as handle:
                response = requests.post(
                    _telegram_api(token, "sendDocument"),
                    data={"chat_id": chat_id, "caption": caption},
                    files={"document": (file_path.name, handle, "text/csv")},
                    timeout=60,
                )
            response.raise_for_status()
            payload = response.json()
            if payload.get("ok"):
                success = True
                break
            last_error = f"Payload not ok: {payload}"
        except Exception as exc:
            last_error = str(exc)
        if attempt < 3:
            time.sleep(2)
    if not success:
        print(f"[ERROR] Failed to send Telegram document {file_path.name} after 3 attempts. Last error: {last_error}")


def _daily_post(token: str, method: str, data: dict, files=None) -> dict:
    """Retry only a failed connection setup or explicit rate-limit rejection."""
    for attempt in range(1, 4):
        started = time.monotonic()
        print(f"[DAILY] {method} attempt={attempt}", flush=True)
        try:
            response = requests.post(
                _telegram_api(token, method), data=data, files=files,
                timeout=300 if files else 60, allow_redirects=False,
            )
            payload = response.json()
        except requests.ConnectTimeout:
            if attempt == 3:
                raise RuntimeError(f"{method} connection timed out before sending") from None
            time.sleep(attempt * 2)
            continue
        except (requests.RequestException, ValueError) as exc:
            # Do not print the exception text, which may contain the bot URL.
            raise RuntimeError(
                f"{method} delivery uncertain ({type(exc).__name__}, "
                f"{time.monotonic() - started:.1f}s). Check Telegram before retry."
            ) from None
        if not isinstance(payload, dict):
            raise RuntimeError(f"{method} delivery uncertain (unexpected response)")
        if response.status_code == 429 and payload.get("ok") is False and attempt < 3:
            delay = (payload.get("parameters") or {}).get("retry_after")
            if isinstance(delay, int) and 1 <= delay <= 120:
                time.sleep(delay)
                continue
        if payload.get("ok") is False:
            raise RuntimeError(f"Telegram rejected {method}, HTTP {response.status_code}")
        receipt = payload.get("result")
        if not (response.ok and payload.get("ok") is True and isinstance(receipt, dict)
                and receipt.get("message_id")):
            raise RuntimeError(f"{method} delivery uncertain (missing receipt, HTTP {response.status_code})")
        return receipt
    raise RuntimeError(f"{method} retries exhausted")


def send_daily_csv(token: str, chat_id: str, csv_path: Path, market_date: str) -> None:
    """Deliver only the original attachment, including for confirmed missing files."""
    content = csv_path.read_bytes()
    if not content or not token or not chat_id:
        raise ValueError("Missing daily CSV or Telegram configuration")
    # Immutable bytes allow another complete upload after a rejected request.
    receipt = _daily_post(
        token, "sendDocument",
        {"chat_id": chat_id, "caption": f"미국 {market_date} 장마감 통합 CSV"},
        {"document": (csv_path.name, content, "text/csv")},
    )
    document = receipt.get("document") or {}
    if not document.get("file_id") or document.get("file_size", len(content)) != len(content):
        raise RuntimeError("sendDocument delivery uncertain (missing or inconsistent document receipt)")
    print(f"[DAILY] Telegram accepted sendDocument bytes={len(content)}", flush=True)


def split_daily_report(text: str, market_date: str, section: int) -> list[str]:
    """Paginate complete text within Telegram's UTF-16 character limit."""
    if len(text.encode("utf-16-le")) <= 8192:
        return [text]
    chunks = []
    offset = 0
    while offset < len(text):
        end = offset
        units = 0
        while end < len(text):
            width = 2 if ord(text[end]) > 0xffff else 1
            if units + width > 3900:
                break
            units += width
            end += 1
        if end < len(text):
            # Prefer complete lines; long ticker lists split on a word boundary.
            midpoint = offset + (end - offset) // 2
            newline = text.rfind("\n", midpoint, end)
            space = text.rfind(" ", midpoint, end)
            cut = newline if newline >= midpoint else space
            if cut >= midpoint:
                end = cut + 1
        chunks.append(text[offset:end])
        offset = end
    return [f"{market_date} · {section}/3 · 연속 {i}/{len(chunks)}\n{chunk}"
            for i, chunk in enumerate(chunks, 1)]


def send_daily_once(token: str, chat_id: str, messages: Iterable[str], csv_path: Path, market_date: str) -> None:
    """Validate all parts before the first POST. Never restart an accepted sequence."""
    parts = list(messages) if not isinstance(messages, str) else []
    if (len(parts) != 3 or not token or not chat_id or csv_path.stat().st_size == 0
            or any(not isinstance(t, str) or not t.strip() for t in parts)):
        raise ValueError("Invalid daily message bundle or CSV")
    pages = [page for i, text in enumerate(parts, 1) for page in split_daily_report(text, market_date, i)]
    if any(len(page.encode("utf-16-le")) > 8192 for page in pages):
        raise ValueError("Telegram pagination preflight failed")
    print(f"[DAILY] Telegram text pages={len(pages)}", flush=True)
    for index, text in enumerate(pages, 1):
        print(f"[DAILY] Sending part {index}/{len(pages)}", flush=True)
        _daily_post(token, "sendMessage", {"chat_id": chat_id, "text": text})
        print(f"[DAILY] Telegram accepted sendMessage {index}/{len(pages)}", flush=True)
        time.sleep(1.1)
    send_daily_csv(token, chat_id, csv_path, market_date)
