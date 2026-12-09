"use client";

import { useEffect, useRef, useState } from "react";
import { COMPOSE_TRANSLATION_MAX_CHARS } from "@/domain/contract.generated";
import { AccountChangedError, useAccountBackend } from "@/features/account/AccountProvider";
import { backendErrorMessage } from "@/services/errors";

type Applied = { previous: string; translation: string };

/**
 * Translates the current draft into the buyer's language.
 *
 * Repeated translations undo back to the draft that existed before the first
 * one. A result that arrives after the conversation changed is discarded.
 */
export function useComposeTranslation(conversationId: string, draft: string, onDraftChange: (value: string) => void) {
  const backend = useAccountBackend();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();
  const [applied, setApplied] = useState<Applied>();
  const alive = useRef(true);
  const draftRef = useRef(draft);
  useEffect(() => { draftRef.current = draft; }, [draft]);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const text = draft.trim();
  const tooLong = text.length > COMPOSE_TRANSLATION_MAX_CHARS;

  async function translate() {
    if (!text || tooLong || loading) return;
    setLoading(true);
    setError(undefined);
    try {
      const { translation } = await backend.composeTranslation(conversationId, text);
      if (!alive.current) return;
      setApplied((current) => ({
        previous: current && draftRef.current === current.translation ? current.previous : draftRef.current,
        translation,
      }));
      onDraftChange(translation);
    } catch (reason) {
      if (alive.current && !(reason instanceof AccountChangedError)) setError(backendErrorMessage(reason, "翻译失败，请重试"));
    } finally {
      if (alive.current) setLoading(false);
    }
  }

  function undo() {
    if (!applied) return;
    onDraftChange(applied.previous);
    setApplied(undefined);
  }

  return {
    translate,
    undo,
    loading,
    error,
    tooLong,
    maxChars: COMPOSE_TRANSLATION_MAX_CHARS,
    applied: applied && draft === applied.translation ? applied : undefined,
  };
}
