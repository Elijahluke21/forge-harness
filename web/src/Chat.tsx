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

function ItemView({ item }: { item: Item }) {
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
  }
}

export function Chat({ timeline, empty }: { timeline: Timeline; empty: React.ReactNode }) {
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // braces matter: newer browsers return a promise from scrollIntoView,
    // and React would take it for a cleanup function
    end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [timeline.items.length, timeline.lastSeq]);
  if (!timeline.items.length) return <div className="chat">{empty}</div>;
  return (
    <div className="chat">
      {timeline.items.map((it) => (
        <ItemView key={`${it.kind}-${it.seq}`} item={it} />
      ))}
      {timeline.status === "running" && (
        <div className="working">
          <span className="orb small" /> {timeline.thinking ? "Thinking" : "Working"}
        </div>
      )}
      <div ref={end} />
    </div>
  );
}
