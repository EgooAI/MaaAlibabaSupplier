"use client";

import { MessageComposer } from "@/components/MessageComposer";
import { BulbOutlined, TranslationOutlined } from "@ant-design/icons";
import { Button } from "antd";
import type { ReactNode } from "react";
import { useAccount } from "@/features/account/AccountProvider";
import { useComposeTranslation } from "./useComposeTranslation";

type ChatToolKey = "intent-analysis" | "stage-analysis";

export type ChatComposerProps = {
  conversationId: string;
  value: string;
  onChange: (value: string) => void;
  onOpenSuggestions: () => void;
  onOpenIntentAnalysis: () => void;
  onOpenStageAnalysis: () => void;
  loading: boolean;
  onSend: () => void;
  onFill?: () => void;
  sendDisabled?: boolean;
  hasAttachment?: boolean;
  imageTools?: ReactNode;
};

export function ChatComposer({
  conversationId,
  value,
  onChange,
  onOpenSuggestions,
  onOpenIntentAnalysis,
  onOpenStageAnalysis,
  loading,
  onSend,
  onFill,
  sendDisabled,
  hasAttachment,
  imageTools,
}: ChatComposerProps) {
  const { snapshot, blocked } = useAccount();
  const canOperate = !blocked && Boolean(snapshot?.capabilities.operate_client);
  const canUseAi = !blocked && Boolean(snapshot?.capabilities.use_ai);
  const translation = useComposeTranslation(conversationId, value, onChange);
  const tools: Array<{ key: ChatToolKey; label: string }> = [
    { key: "intent-analysis", label: "客户意图分析" },
    { key: "stage-analysis", label: "客户所处阶段分析" },
  ];

  function handleToolClick(key: string) {
    if (!canUseAi) return;
    const toolKey = key as ChatToolKey;
    if (toolKey === "intent-analysis") onOpenIntentAnalysis();
    if (toolKey === "stage-analysis") onOpenStageAnalysis();
  }

  return (
    <>
      {translation.tooLong ? (
        <div role="status" className="px-1 pb-1 text-[11px] leading-4 text-amber-700">草稿超过 {translation.maxChars} 字，请精简后再翻译</div>
      ) : null}
      {translation.error ? <div role="alert" className="px-1 pb-1 text-[11px] leading-4 text-amber-700">{translation.error}</div> : null}
      {translation.applied ? (
        <div role="status" className="flex items-center gap-1 px-1 pb-1 text-[11px] leading-4 text-slate-500">
          已替换为客户语言
          <Button type="link" size="small" className="!h-auto !p-0 text-[11px]" onClick={translation.undo}>撤销</Button>
        </div>
      ) : null}
      <MessageComposer
        compact
        footer={<>
          {imageTools}
          <Button type="text" size="small" icon={<BulbOutlined />} disabled={!canUseAi} onClick={onOpenSuggestions}>AI 建议</Button>
          <Button
            type="text"
            size="small"
            aria-label="翻译草稿"
            icon={<TranslationOutlined />}
            disabled={!canUseAi || !value.trim() || translation.tooLong}
            loading={translation.loading}
            onClick={() => void translation.translate()}
          ><span className="max-sm:!hidden">翻译</span></Button>
        </>}
        value={value}
        onChange={onChange}
        tools={tools.map((tool) => ({ ...tool, disabled: !canUseAi }))}
        sendDisabled={!canOperate || sendDisabled}
        hasAttachment={hasAttachment}
        sendLabel={hasAttachment ? "发送图片" : "发送"}
        onToolClick={handleToolClick}
        placeholder="输入卖家回复…"
        loading={loading}
        onSend={onSend}
        onFill={onFill}
      />
    </>
  );
}
