"use client";

import { Button, Select, Spin } from "antd";
import Link from "next/link";
import { useState } from "react";
import { TimeText } from "@/components/TimeText";
import { PromptEditorField } from "@/features/agent/components/PromptEditorField";
import { ToolCallCard } from "@/features/agent/timeline/ToolCallCard";
import type { SuggestionRun } from "@/types/suggestions";
import type { useSuggestions } from "./useSuggestions";

type Workspace = ReturnType<typeof useSuggestions>;

export function SuggestionAgentSelect({ workspace, disabled }: { workspace: Workspace; disabled: boolean }) {
  return <Select size="small" aria-label="建议 Agent" variant="borderless" className="max-w-40 min-w-24"
    placeholder="选择 Agent" value={workspace.agentId || undefined} loading={workspace.loading} disabled={disabled}
    onOpenChange={(visible) => { if (visible) void workspace.loadAgents(); }}
    onChange={workspace.selectAgent}
    options={workspace.catalog?.agents.map((agent) => ({ value: agent.apid, label: agent.name, disabled: !agent.enabled }))} />;
}

type Confirmation = { refresh: boolean };

export function SuggestionPanel({ workspace: w, canUseAi, blocked }: { workspace: Workspace; canUseAi: boolean; blocked: boolean }) {
  const { selected, draft, current } = w;
  const [confirmation, setConfirmation] = useState<Confirmation>();
  const runnable = canUseAi && Boolean(selected?.enabled && draft?.tools.includes("reply_customer") && draft.prompt.trim());
  const waiting = Boolean(w.pending || w.submitting);
  const canGenerate = runnable && !waiting && !blocked;

  function confirmGenerate() {
    if (!confirmation || !canGenerate) return;
    const { refresh } = confirmation;
    setConfirmation(undefined);
    void w.generate(refresh);
  }

  return <section aria-label="AI 建议与调试" className="flex min-h-0 flex-1 flex-col text-sm">
    <div className="app-scroll min-h-0 flex-1 space-y-3 overflow-y-auto p-3 sm:p-4">
      {w.loading ? <div role="status"><Spin size="small" /> 正在读取 Agent 与运行记录</div> : null}
      {w.error ? <div role="alert" className="flex flex-wrap items-center gap-2 text-amber-700">{w.error}
        {w.pending ? <Button size="small" disabled={blocked || w.submitting} onClick={() => void w.recover()}>恢复原请求</Button>
          : !w.catalog ? <Button size="small" onClick={() => void w.show()}>重新加载</Button> : null}
      </div> : null}
      {w.notice ? <p role="status" className="text-xs text-slate-500">{w.notice}</p> : null}
      {!selected && w.catalog?.agents.length ? <p className="rounded-lg border border-blue-100 bg-blue-50/60 p-2 text-xs leading-5 text-slate-600">
        先在上方选择一个回复 Agent。确认生成后才会发起一次模型调用。
      </p> : null}
      {w.current ? <div className="text-xs text-slate-500">
        本轮：{w.current.agentName} · {w.current.pinned.kind === "draft" ? "未保存提示词" : "已保存提示词"}
        <div>基于 {w.current.context.messageCount} 条消息 · 截至 <TimeText value={w.current.context.lastMessageAt} /></div>
      </div> : null}
      {w.newMessages ? <div className="rounded-lg border border-amber-200 bg-amber-50/60 p-2 text-xs leading-5 text-amber-800">
        会话有新消息
        <Button size="small" type="link" disabled={!runnable || waiting || blocked} onClick={() => setConfirmation({ refresh: true })}>更新上下文并测试</Button>
      </div> : null}
      {current ? <RunResult run={current} workspace={w} disabled={blocked} emphasis /> : null}
      {w.editing && draft && selected ? <div className="space-y-3 rounded-lg border border-slate-200 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
          <span>{w.dirty ? "未保存修改 · 可直接试用" : "与已保存配置一致"}</span>
          <Link href="/agent/regular-agents" className="text-blue-600">模型、工具与历史版本在 Agent 设置中调整</Link>
        </div>
        <PromptEditorField value={draft.prompt} onChange={(prompt) => w.changeDraft({ ...draft, prompt })} initialMode="edit" minRows={6} maxRows={14} />
      </div> : null}
      {!w.loading && w.catalog && !w.catalog.agents.length ? <div className="rounded-lg border border-dashed border-slate-200 p-3 text-xs leading-5 text-slate-500">
        暂无已启用且具备回复能力的 Agent，请先创建回复 Agent。
        <div className="pt-2"><Button size="small" disabled={blocked || w.saving} loading={w.saving} onClick={() => void w.save(true)}>创建回复 Agent</Button></div>
      </div> : null}
      {waiting ? <div role="status" className="flex items-center gap-2 text-slate-500"><Spin size="small" />正在生成建议，可继续修改提示词</div> : null}
      {current?.status === "failed" ? <p role="alert" className="text-amber-700">{current.error}</p> : null}
      {w.runs[1] && (w.runs[1].legacy || w.runs[1].result) ? <details><summary className="cursor-pointer text-slate-500">对比上一轮 · {w.runs[1].agentName}</summary>
        <RunResult run={w.runs[1]} workspace={w} disabled={blocked} />
      </details> : null}
    </div>
    <footer className="border-t border-slate-100 bg-white p-3">
      {confirmation ? <div className="space-y-2 rounded-lg border border-blue-200 bg-blue-50/60 p-3">
        <div className="space-y-1 text-xs leading-5 text-slate-600">
          <div>Agent：{selected?.name} · Level {draft?.level}</div>
          <div>上下文：{confirmation.refresh ? `刷新为最新会话（${w.conversationMessageCount} 条消息）` : current ? `复用上一轮上下文（${current.context.messageCount} 条消息）` : `新上下文（${w.conversationMessageCount} 条消息）`}</div>
          {w.dirty ? <div>使用未保存的提示词</div> : null}
        </div>
        <div className="flex gap-2">
          <Button size="small" onClick={() => setConfirmation(undefined)}>取消</Button>
          <Button size="small" type="primary" loading={waiting} disabled={!canGenerate} onClick={confirmGenerate}>确认生成</Button>
        </div>
      </div> : <div className="flex flex-wrap items-center gap-2">
        <Button type="primary" disabled={!canGenerate} onClick={() => setConfirmation({ refresh: false })}>
          {w.editing ? "试用修改" : current ? "重新生成" : "生成建议"}
        </Button>
        <Button disabled={!selected || blocked} onClick={() => w.setEditing(!w.editing)}>{w.editing ? "收起提示词" : "编辑提示词"}</Button>
        {w.editing ? <Button disabled={blocked || !w.dirty || w.saving} loading={w.saving} onClick={() => void w.save()}>保存提示词</Button> : null}
        {!selected ? <span className="text-xs text-slate-500">{w.catalog?.agents.length ? "请先选择 Agent" : "先创建回复 Agent"}</span> : null}
      </div>}
    </footer>
  </section>;
}

function RunResult({ run, workspace: w, disabled, emphasis = false }: { run: SuggestionRun; workspace: Workspace; disabled: boolean; emphasis?: boolean }) {
  if (run.legacy) return <p className="text-xs text-slate-500">旧版运行仅供只读参考，不展示旧版候选回复。请重新生成，可复用本轮上下文。</p>;
  const result = run.result;
  if (!result) return null;
  const { reply } = result;
  return <div className="space-y-3">
    <article className="space-y-2 rounded-xl border border-blue-100 bg-blue-50/50 p-3">
      <div className="whitespace-pre-wrap break-words">{reply.content}</div>
      {reply.zh && reply.zh !== reply.content ? <p className="whitespace-pre-wrap text-xs text-slate-500">中文参考：{reply.zh}</p> : null}
      <Button type={emphasis ? "primary" : "default"} size="small" disabled={disabled || w.adopting || run.status !== "completed"} onClick={() => void w.adopt(run)}>插入回复</Button>
    </article>
    <details>
      <summary className="cursor-pointer text-xs text-slate-500">建议理由与运行详情</summary>
      {result.reasoning ? <p className="my-2 whitespace-pre-wrap text-xs text-slate-500">建议理由：{result.reasoning}</p> : null}
      <details><summary className="cursor-pointer text-xs">本轮提示词快照</summary><pre className="my-2 whitespace-pre-wrap break-words text-xs">{run.pinned.prompt}</pre></details>
      {result.toolCalls.map((call, index) => <ToolCallCard key={call.callId ?? index} call={call} simulated />)}
    </details>
  </div>;
}
