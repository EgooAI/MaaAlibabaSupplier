"""Async translation jobs on a dedicated queue.

Jobs run without the account lock, and the epoch captured at submission only
cancels a job that has not started. Pending texts are chunked and share one
conversation context and short-hash table. An empty submission returns a
completed snapshot without entering the queue.
"""

from __future__ import annotations

import time
from typing import Any

from loguru import logger

from backend.app.shared.agent.translation import assign_short_hashes, clean_texts, translate_texts_to_crm
from backend.app.shared.backend.account_context import account_lock, get_account_context
from backend.app.shared.crm.message_markdown import TranscriptLine
from backend.app.shared.crm.translation_cache import translation_cached
from backend.app.task_queue import TaskSnapshot, TaskStatus, get_translation_queue
from backend.app.shared.utils.log_context import bind_log_context, log_event

# Each LLM call carries at most this many texts; larger submissions are chunked.
TRANSLATION_CHUNK_SIZE = 50


def submit_translation_job(
    texts: list[str],
    *,
    force: bool,
    expected_epoch: str | None,
    conversation_id: int | None = None,
) -> TaskSnapshot:
    """Queue one translation job covering *texts*, with full *conversation_id* context.

    Trims, drops empties and dedupes while preserving order. Empty submissions
    return an already-completed snapshot so callers can treat it uniformly.
    """
    ordered = clean_texts(texts)
    if not ordered:
        return _completed_snapshot("没有需要翻译的内容")

    def _run() -> tuple[bool, str]:
        if not _epoch_matches(expected_epoch):
            log_event("translation.cancelled")
            return False, "账号已切换，翻译任务已取消"
        pending = [text for text in ordered if force or not translation_cached(text)]
        if not pending:
            return True, "没有需要翻译的内容"
        conversation = _conversation_context(conversation_id, expected_epoch)
        annotate = assign_short_hashes(pending)
        failed = 0
        for start in range(0, len(pending), TRANSLATION_CHUNK_SIZE):
            chunk = pending[start : start + TRANSLATION_CHUNK_SIZE]
            log_event("translation.chunk_started", count=len(chunk))
            try:
                outcome = translate_texts_to_crm(
                    chunk, force=force, conversation=conversation, annotate=annotate
                )
                # Agent 遗漏条目按协议违约计为失败，可通过重试补齐。
                failed += outcome.omitted
                log_event("translation.chunk_completed", count=len(chunk) - outcome.omitted)
            except Exception:
                # Partial success: chunks already written stay in the cache.
                logger.exception("translation chunk failed ({} texts)", len(chunk))
                failed += len(chunk)
        if failed:
            return False, f"{failed}/{len(pending)} 条翻译失败，可重试"
        return True, f"已翻译 {len(pending)} 条"

    with bind_log_context(account_epoch=expected_epoch):
        return get_translation_queue().enqueue(_run, description="Translation texts")


def translation_job(task_id: str) -> TaskSnapshot | None:
    """Latest snapshot of a translation job, or None if unknown/evicted."""
    if not task_id:
        return None
    return get_translation_queue().get(task_id)


def _conversation_context(conversation_id: int | None, expected_epoch: str | None) -> list[TranscriptLine] | None:
    """Full raw transcript rows for LLM context; None when unavailable (job still runs)."""
    if conversation_id is None:
        return None
    from backend.app.shared.crm.message_markdown import TRANSLATION_OPTIONS, transcript_lines
    from backend.app.shared.crm.sync import CRMAdapter
    from backend.app.shared.crm.views import CrmResolver

    try:
        with account_lock:
            context = get_account_context()
            if not context.self_ali_id or (expected_epoch and context.epoch != expected_epoch):
                return None
            conv: Any = CRMAdapter().get_conversation_detail(context.self_ali_id, conversation_id)
        if conv is None or not conv.messages:
            return None
        return transcript_lines(
            conv.messages,
            resolver=CrmResolver(context.self_ali_id),
            options=TRANSLATION_OPTIONS,
            limit=None,
        )
    except Exception:
        # Context is an accelerator, not a precondition: translate without it.
        logger.exception("failed to load translation context for conversation {}", conversation_id)
        return None


def _epoch_matches(expected: str | None) -> bool:
    if not expected:
        return True
    with account_lock:
        return get_account_context().epoch == expected


def _completed_snapshot(message: str) -> TaskSnapshot:
    now = time.time()
    return TaskSnapshot(
        task_id="",
        description="Translation texts",
        status=TaskStatus.SUCCEEDED,
        message=message,
        result=(True, message),
        created_at=now,
        started_at=now,
        completed_at=now,
    )


__all__ = ["TRANSLATION_CHUNK_SIZE", "submit_translation_job", "translation_job"]
