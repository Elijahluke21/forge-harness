// Turns a session's events into what the chat shows. Pure, so it is tested.
import type { ForgeEvent } from "./api";

export type Item =
  | { kind: "user"; seq: number; text: string }
  | { kind: "assistant"; seq: number; text: string; streaming: boolean }
  | { kind: "tool"; seq: number; name: string; input: string; result: string; depth: number }
  | { kind: "agent"; seq: number; phase: string; role: string; task: string; depth: number; status?: string }
  | { kind: "note"; seq: number; text: string; tone: "info" | "error" }
  | { kind: "approval"; seq: number; id: string; tool: string; reason: string; input: string; state: ApprovalState };

export type ApprovalState = "waiting" | "allowed" | "denied" | "timeout" | "closed";

export type Timeline = {
  items: Item[];
  status: string;
  thinking: boolean;
  lastSeq: number;
  lastAnswer?: { seq: number; text: string };
};

export const empty: Timeline = { items: [], status: "idle", thinking: false, lastSeq: 0 };

function openAssistant(items: Item[]): Extract<Item, { kind: "assistant" }> | undefined {
  const last = items[items.length - 1];
  return last && last.kind === "assistant" && last.streaming ? last : undefined;
}

export function apply(t: Timeline, e: ForgeEvent): Timeline {
  if (e.seq <= t.lastSeq) return t;
  const items = t.items.slice();
  let { status, thinking, lastAnswer } = t;
  const d = e.data ?? {};

  switch (e.kind) {
    case "user_message":
      items.push({ kind: "user", seq: e.seq, text: d.text ?? "" });
      break;
    case "status":
      status = d.status ?? status;
      if (status !== "running") thinking = false;
      break;
    case "thinking":
      thinking = !!d.on;
      break;
    case "text": {
      const open = openAssistant(items);
      if (open) items[items.length - 1] = { ...open, text: open.text + (d.chunk ?? "") };
      else items.push({ kind: "assistant", seq: e.seq, text: d.chunk ?? "", streaming: true });
      break;
    }
    case "tool":
      if (d.name === "__compact__") break;
      items.push({ kind: "tool", seq: e.seq, name: d.name, input: d.input ?? "", result: d.result ?? "", depth: d.depth ?? 0 });
      break;
    case "agent":
      items.push({ kind: "agent", seq: e.seq, phase: d.phase, role: d.role ?? "", task: d.task ?? "", depth: d.depth ?? 1, status: d.status });
      break;
    case "compacted":
      items.push({ kind: "note", seq: e.seq, text: "Older messages were summarised to make room.", tone: "info" });
      break;
    case "assistant_message": {
      // The final answer replaces whatever streamed for this turn, since tool
      // calls can interleave with streamed text.
      for (let i = items.length - 1; i >= 0; i--) {
        const it = items[i];
        if (it.kind === "user") break;
        if (it.kind === "assistant" && it.streaming) items.splice(i, 1);
      }
      const text = d.text ?? "";
      items.push({ kind: "assistant", seq: e.seq, text, streaming: false });
      lastAnswer = { seq: e.seq, text };
      break;
    }
    case "approval_needed":
      items.push({ kind: "approval", seq: e.seq, id: d.id, tool: d.tool ?? "", reason: d.reason ?? "",
        input: d.input ?? "", state: "waiting" });
      break;
    case "approval_resolved":
      for (let i = items.length - 1; i >= 0; i--) {
        const it = items[i];
        if (it.kind === "approval" && it.id === d.id) {
          items[i] = { ...it, state: d.by === "timeout" ? "timeout" : d.allow ? "allowed" : "denied" };
          break;
        }
      }
      break;
    case "mode":
      items.push({ kind: "note", seq: e.seq, text: `Mode set to ${MODE_NAMES[d.mode] ?? d.mode}.`, tone: "info" });
      break;
    case "cancelled":
      closeWaiting(items);
      items.push({ kind: "note", seq: e.seq, text: "Stopped.", tone: "info" });
      break;
    case "error":
      items.push({ kind: "note", seq: e.seq, text: d.message ?? "Something went wrong.", tone: "error" });
      break;
    case "turn_end":
      thinking = false;
      closeWaiting(items);
      for (let i = 0; i < items.length; i++) {
        const it = items[i];
        if (it.kind === "assistant" && it.streaming) items[i] = { ...it, streaming: false };
      }
      break;
  }
  return { items, status, thinking, lastSeq: e.seq, lastAnswer };
}

export const MODE_NAMES: Record<string, string> = {
  full: "Full access (asks only for admin steps)",
  ask: "Ask before changes",
  read: "Read only",
};

function closeWaiting(items: Item[]): void {
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    if (it.kind === "approval" && it.state === "waiting") items[i] = { ...it, state: "closed" };
  }
}

/** Approvals still waiting for an answer, oldest first. */
export function waitingApprovals(t: Timeline): Extract<Item, { kind: "approval" }>[] {
  return t.items.filter((it): it is Extract<Item, { kind: "approval" }> => it.kind === "approval" && it.state === "waiting");
}

export function build(events: ForgeEvent[], start: Timeline = empty): Timeline {
  return events.reduce(apply, start);
}

/** Wake-word check on a transcript: returns the command after the word, "" for the word alone, null if absent. */
export function afterWakeWord(transcript: string, wake: string): string | null {
  const norm = (s: string) => s.toLowerCase().replace(/[^\p{L}\p{N}\s']/gu, " ").replace(/\s+/g, " ").trim();
  const words = norm(transcript).split(" ");
  const target = norm(wake).split(" ").filter(Boolean);
  if (!target.length) return null;
  for (let i = 0; i + target.length <= Math.min(words.length, target.length + 2); i++) {
    if (target.every((w, j) => words[i + j] === w)) {
      // keep the original wording after the wake word
      const raw = transcript.trim().split(/\s+/);
      return raw.slice(i + target.length).join(" ").replace(/^[,.!?;:\s]+/, "").trim();
    }
  }
  return null;
}
