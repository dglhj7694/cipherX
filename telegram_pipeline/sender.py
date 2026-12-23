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

def send_daily_once(token: str, chat_id: str, text: str, csv_path: Path, market_date: str) -> None:
    """An ambiguous Telegram timeout must not trigger a blind duplicate POST."""
    if not text.strip() or len(text.encode("utf-16-le")) > 8192 or csv_path.stat().st_size == 0:
        raise ValueError("Invalid daily summary or CSV")
    with csv_path.open("rb") as document:
        for method, data, files in (
            ("sendMessage", {"chat_id": chat_id, "text": text}, None),
            ("sendDocument", {"chat_id": chat_id, "caption": f"미국 {market_date} 장마감 통합 CSV"},
             {"document": (csv_path.name, document, "text/csv")}),
        ):
            try:
                response = requests.post(_telegram_api(token, method), data=data, files=files, timeout=60)
                payload = response.json()
            except (requests.RequestException, ValueError):
                raise RuntimeError(f"{method} delivery uncertain. Check Telegram before retry.") from None
            if not (response.ok and payload.get("ok") and payload.get("result", {}).get("message_id")):
                raise RuntimeError(f"Telegram rejected {method}, HTTP {response.status_code}")
            print(f"[DAILY] Telegram accepted {method}")
