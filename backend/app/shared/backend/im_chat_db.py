from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.app.shared.crm.identities import canonical_ali_id
from backend.app.shared.crm.views import CARD_CONTENT_TYPE, coerce_epoch


@dataclass(frozen=True)
class MessageRow:
    table_name: str
    cid: str
    mid: str
    sender_id: str | None
    created_at: Any
    user_content_type: int | None
    content_label: str | None
    content: bytes | None = None
    is_system: bool = False
    is_auto_reply: bool = False
    biz_id: str = ""


@dataclass(frozen=True)
class ContactConv:
    contact_ali_id: str
    messages: list[MessageRow]
    last_created_at: Any
    last_content_label: str | None


_SYSTEM_MSG_RE = re.compile(r'\\?"systemMessage\\?"\s*:\s*true')
_AUTO_REPLY_RE = re.compile(r'\\?"autoReply\\?"\s*:\s*true')


def _basic_message_info(extension: str | None) -> dict[str, Any]:
    if not extension:
        return {}

    try:
        outer = json.loads(extension)
    except (TypeError, ValueError):
        return {}
    if not isinstance(outer, dict):
        return {}

    basic = outer.get("basicMessageInfo")
    if isinstance(basic, dict):
        return basic
    if not isinstance(basic, str):
        return {}

    try:
        parsed = json.loads(basic)
    except ValueError:
        return {}

    return parsed if isinstance(parsed, dict) else {}


def _message_flag(basic: dict, extension: str, key: str, pattern: re.Pattern) -> bool:
    return basic[key] is True if key in basic else bool(pattern.search(extension))


def open_readonly(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite db not found: {db_path}")
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def list_msg_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        r"SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'msg\_%' ESCAPE '\' ORDER BY name"
    ).fetchall()
    return [str(row["name"]) for row in rows]


def _contact_ali_id_from_cid(cid: str, self_ali_id: str) -> str:
    main = cid.split("#")[0]
    parts = main.split("-")
    if len(parts) != 2:
        return ""
    self_key = canonical_ali_id(self_ali_id)
    if not self_key:
        return ""
    first, second = parts
    first_key, second_key = canonical_ali_id(first), canonical_ali_id(second)
    if first_key == self_key and second_key != self_key:
        return second
    return first if second_key == self_key and first_key != self_key else ""


def build_conversations(conn: sqlite3.Connection, self_ali_id: str) -> list[ContactConv]:
    from collections import defaultdict

    groups: dict[str, list[MessageRow]] = defaultdict(list)
    for table in list_msg_tables(conn):
        quoted_table = '"' + table.replace('"', '""') + '"'
        for row in conn.execute(
            f"SELECT cid, mid, sender_id, created_at, user_content_type, content_label, extension, content "
            f"FROM {quoted_table} "
            f"ORDER BY created_at ASC"
        ):
            contact = _contact_ali_id_from_cid(str(row["cid"]), self_ali_id)
            if not contact:
                continue
            extension = row["extension"] or ""
            basic = _basic_message_info(extension)
            biz_id = basic.get("bizId") if row["user_content_type"] == CARD_CONTENT_TYPE else None
            groups[contact].append(MessageRow(
                table_name=table,
                cid=str(row["cid"]),
                mid=str(row["mid"]),
                sender_id=row["sender_id"],
                created_at=row["created_at"],
                user_content_type=row["user_content_type"],
                content_label=row["content_label"],
                content=row["content"],
                is_system=_message_flag(basic, extension, "systemMessage", _SYSTEM_MSG_RE),
                is_auto_reply=_message_flag(basic, extension, "autoReply", _AUTO_REPLY_RE),
                biz_id=str(biz_id).strip() if isinstance(biz_id, (str, int)) and not isinstance(biz_id, bool) else "",
            ))

    for messages in groups.values():
        messages.sort(key=lambda message: coerce_epoch(message.created_at))
    conversations = [
        ContactConv(
            contact_ali_id=contact_ali_id,
            messages=messages,
            last_created_at=messages[-1].created_at,
            last_content_label=messages[-1].content_label,
        )
        for contact_ali_id, messages in groups.items()
        if messages
    ]
    conversations.sort(key=lambda conv: coerce_epoch(conv.last_created_at), reverse=True)
    return conversations
