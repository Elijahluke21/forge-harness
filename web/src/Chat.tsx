import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Item, Timeline } from "./timeline";

function Diff({ text }: { text: string }) {
  return (
    <pre className="diff">
      {text.split("\n").map((line, i) => {
        const cls = line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : line.startsWith("@@") ? "hunk" : "";
        return (
          <span key={i} className={cls}>
            {line}
            {"\n"}
          </span>
        );
      })}
    </pre>
  );
}

function prettyInput(raw: string): string {
  try {
    const v = JSON.parse(raw);
    if (v && typeof v === "object") {
      if ("command" in v) return String(v.command);
      if ("path" in v) return String(v.path);
    }
  } catch {
    /* already text */
  }
  return raw;
}

function ToolRow({ item }: { item: Extract<Item, { kind: "tool" }> }) {
  const [open, setOpen] = useState(false);
  const isEdit = item.name === "edit_file" || item.name === "write_file";
  const [head, ...rest] = item.result.split("\n");
  const failed = /^\[(error|denied|cancelled|needs approval)\]/.test(item.result.trim());
  return (
    <div className={`tool depth${Math.min(item.depth, 3)} ${failed ? "failed" : ""}`}>
      <button className="tool-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="tool-icon">{failed ? "!" : "⚙"}</span>
        <span className="tool-name">{item.name}</span>
        <span className="tool-arg">{prettyInput(item.input)}</span>
        <span className="chev">{open ? "▾" : "▸"}</span>
      </button>
      {open && (isEdit && rest.length ? <><div className="tool-sum">{head}</div><Diff text={rest.join("\n")} /></> : <pre className="tool-out">{item.result}</pre>)}
    </div>
  );
}

const APPROVAL_DONE: Record<string, string> = {
  allowed: "You allowed this.",
  denied: "You said no, so it didn't run.",
  timeout: "Nobody answered in time, so it didn't run.",
  closed: "The turn ended before this was answered.",
};

function ApprovalCard({ item, onAnswer }: { item: Extract<Item, { kind: "approval" }>; onAnswer?: (id: string, allow: boolean) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const waiting = item.state === "waiting";
  const answer = async (allow: boolean) => {
    if (!onAnswer) return;
    setBusy(true);
    try {
      await onAnswer(item.id, allow);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className={`approval ${item.state}`} role={waiting ? "alertdialog" : undefined}>
      <div className="approval-head">{waiting ? "Jarvis needs your OK" : "Approval"}</div>
      <div className="approval-why">This step {item.reason}.</div>
      <pre className="approval-what">{item.tool}: {prettyInput(item.input)}</pre>
      {waiting ? (
        <div className="approval-actions">
          <button className="ghost" disabled={busy} onClick={() => answer(false)}>Don't run it</button>
          <button disabled={busy} onClick={() => answer(true)}>Allow</button>
        </div>
      ) : (
        <div className="approval-done">{APPROVAL_DONE[item.state]}</div>
      )}
    </div>
  );
}

function ItemView({ item, onApprove }: { item: Item; onApprove?: (id: string, allow: boolean) => Promise<void> }) {
  switch (item.kind) {
    case "user":
      return <div className="msg user">{item.text}</div>;
    case "assistant":
      return (
        <div className={`msg assistant ${item.streaming ? "streaming" : ""}`}>
          <Markdown remarkPlugins={[remarkGfm]}>{item.text}</Markdown>
        </div>
      );
    case "tool":
      return <ToolRow item={item} />;
    case "agent":
      if (item.phase !== "start" && item.phase !== "end" && item.phase !== "done") return null;
      return (
        <div className={`agent depth${Math.min(item.depth, 3)}`}>
          {item.phase === "start" ? "⬡" : "✓"} {item.role || "agent"}
          <span className="agent-task">{item.phase === "start" ? item.task : item.status ?? "done"}</span>
        </div>
      );
    case "note":
      return <div className={`note ${item.tone}`}>{item.text}</div>;
    case "approval":
      return <ApprovalCard item={item} onAnswer={onApprove} />;
  }
}

export function Chat({ timeline, empty, onApprove }: {
  timeline: Timeline; empty: React.ReactNode; onApprove?: (id: string, allow: boolean) => Promise<void>;
}) {
  // Follow new output only while the reader is at the bottom: scrolling up to
  // read stops the follow, scrolling back down (or sending a message) resumes it.
  const box = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const onScroll = () => {
    const el = box.current;
    if (el) follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };
  const last = timeline.items[timeline.items.length - 1];
  useEffect(() => {
    if (last?.kind === "user") follow.current = true;
    const el = box.current;
    if (el && follow.current) el.scrollTop = el.scrollHeight;
  }, [timeline.items.length, timeline.lastSeq, last?.kind]);
  if (!timeline.items.length) return <div className="chat">{empty}</div>;
  return (
    <div className="chat" ref={box} onScroll={onScroll}>
      {timeline.items.map((it) => (
        <ItemView key={`${it.kind}-${it.seq}`} item={it} onApprove={onApprove} />
      ))}
      {timeline.status === "running" && (
        <div className="working">
          <span className="orb small" /> {timeline.thinking ? "Thinking" : "Working"}
        </div>
      )}
    </div>
  );
}
