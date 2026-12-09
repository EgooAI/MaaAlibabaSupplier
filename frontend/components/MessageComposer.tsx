"use client";

import { ExpandAltOutlined, SendOutlined, ShrinkOutlined, ToolOutlined } from "@ant-design/icons";
import { Button, Dropdown, Input, Tooltip } from "antd";
import type { MenuProps } from "antd";
import { useMemo, useRef, useState, type ComponentRef, type ReactNode } from "react";

export type MessageComposerTool = {
  key: string;
  label: string;
  disabled?: boolean;
};

type MessageComposerProps = {
  value: string;
  onChange: (value: string) => void;
  tools?: MessageComposerTool[];
  onToolClick?: (key: string) => void;
  placeholder?: string;
  sendLabel?: string;
  loading?: boolean;
  disabled?: boolean;
  sendDisabled?: boolean;
  onSend: () => void;
  onFill?: () => void;
  compact?: boolean;
  footer?: ReactNode;
  hasAttachment?: boolean;
};

const fillKey = "__fill";

export function MessageComposer({
  value,
  onChange,
  tools = [],
  onToolClick,
  placeholder = "输入消息...",
  sendLabel = "发送",
  loading = false,
  disabled = false,
  sendDisabled = false,
  onSend,
  onFill,
  compact = false,
  footer,
  hasAttachment = false,
}: MessageComposerProps) {
  const [expanded, setExpanded] = useState(false);
  const textareaRef = useRef<ComponentRef<typeof Input.TextArea>>(null);
  const expandLabel = expanded ? "收起长文本编辑" : "展开编辑长文本";
  const canSend = !disabled && !sendDisabled && !loading && (hasAttachment || Boolean(value.trim()));
  const menuItems: MenuProps["items"] = useMemo(() => {
    const items: NonNullable<MenuProps["items"]> = tools.map((tool) => ({
      key: tool.key, label: tool.label, disabled: tool.disabled,
    }));
    if (onFill) items.push({ type: "divider" }, { key: fillKey, label: "仅填入客户端", disabled: !canSend });
    return items;
  }, [tools, onFill, canSend]);
  const sendButton = (
    <Button
      type="primary"
      aria-label={sendLabel}
      className={compact ? "!rounded-full" : undefined}
      icon={<SendOutlined />}
      onClick={onSend}
      loading={loading}
      disabled={!canSend}
    >
      {compact ? <span className="max-sm:!hidden">{sendLabel}</span> : sendLabel}
    </Button>
  );

  return (
    <div className="w-full">
      <div className={`flex w-full flex-col ${compact ? "overflow-hidden rounded-xl border border-slate-200 bg-white transition-colors [&:has(textarea:focus)]:border-blue-400" : ""}`}>
        <Input.TextArea
          ref={textareaRef}
          autoSize={compact && expanded ? false : { minRows: compact ? 1 : 3, maxRows: compact ? 6 : 8 }}
          variant={compact ? "borderless" : "outlined"}
          className={compact ? "min-w-0 focus:!outline-none" : "!rounded-b-none"}
          style={compact && expanded ? { height: "min(50dvh, 400px)", resize: "none" } : undefined}
          aria-label="消息内容"
          value={value}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={(event) => {
            if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && canSend) {
              event.preventDefault();
              onSend();
            }
          }}
          placeholder={placeholder}
          disabled={disabled}
        />
        <div className={compact ? "flex items-center gap-1 px-2 pb-2" : "flex justify-between rounded-b-lg border border-t-0 border-slate-200 bg-slate-50 p-3"}>
          <div className={compact ? "flex min-w-0 flex-1 flex-nowrap items-center gap-1 overflow-x-auto" : "flex min-w-0 flex-wrap items-center gap-1"}>
            {footer}
            {tools.length || onFill ? (
              <Dropdown
                menu={{
                  items: menuItems,
                  onClick: ({ key }) => { if (key === fillKey) onFill?.(); else onToolClick?.(key); },
                }}
                trigger={["click"]}
              >
                <Button type={compact ? "text" : "default"} size={compact ? "small" : "middle"} icon={<ToolOutlined />}>{compact ? "更多" : "工具栏"}</Button>
              </Dropdown>
            ) : null}
          </div>
          <div className={compact ? "flex shrink-0 items-center gap-1" : "ml-auto flex shrink-0 items-center gap-3"}>
            {compact ? <span className="hidden text-[11px] text-slate-400 2xl:inline">Ctrl / ⌘ + Enter</span> : null}
            {compact ? (
              <Tooltip title={expandLabel}>
                <Button
                  type="text"
                  size="small"
                  aria-label={expandLabel}
                  aria-expanded={expanded}
                  icon={expanded ? <ShrinkOutlined /> : <ExpandAltOutlined />}
                  className="max-sm:!hidden"
                  disabled={disabled}
                  onClick={() => {
                    setExpanded((open) => !open);
                    textareaRef.current?.focus({ preventScroll: true });
                  }}
                />
              </Tooltip>
            ) : null}
            {sendButton}
          </div>
        </div>
      </div>
    </div>
  );
}
