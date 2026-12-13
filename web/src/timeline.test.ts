import { describe, expect, it } from "vitest";
import type { ForgeEvent } from "./api";
import { afterWakeWord, build } from "./timeline";

let seq = 0;
const ev = (kind: string, data: Record<string, any> = {}): ForgeEvent => ({ seq: ++seq, session: "s", kind, data, ts: 0 });

describe("timeline", () => {
  it("streams text, then the final answer replaces it", () => {
    const t = build([
      ev("user_message", { text: "hi" }),
      ev("status", { status: "running" }),
      ev("thinking", { on: true }),
      ev("text", { chunk: "Hel" }),
      ev("text", { chunk: "lo" }),
      ev("tool", { name: "bash", input: "{}", result: "ok", depth: 0 }),
      ev("text", { chunk: "Done" }),
      ev("assistant_message", { text: "Hello. Done" }),
      ev("turn_end", { status: "idle", tokens: 5 }),
      ev("status", { status: "idle" }),
    ]);
    expect(t.items.map((i) => i.kind)).toEqual(["user", "tool", "assistant"]);
    const last = t.items[2];
    expect(last.kind === "assistant" && last.text).toBe("Hello. Done");
    expect(t.status).toBe("idle");
    expect(t.thinking).toBe(false);
    expect(t.lastAnswer?.text).toBe("Hello. Done");
  });

  it("ignores events it has already seen", () => {
    const a = ev("user_message", { text: "once" });
    const t = build([a, a]);
    expect(t.items).toHaveLength(1);
  });

  it("shows errors and stops", () => {
    const t = build([ev("user_message", { text: "x" }), ev("error", { message: "stopped: budget" }), ev("cancelled")]);
    expect(t.items.slice(1).map((i) => i.kind === "note" && i.tone)).toEqual(["error", "info"]);
  });
});

describe("wake word", () => {
  it("finds the command after the word", () => {
    expect(afterWakeWord("Jarvis, what's on my budget?", "jarvis")).toBe("what's on my budget?");
    expect(afterWakeWord("Hey Jarvis turn it up", "jarvis")).toBe("turn it up");
    expect(afterWakeWord("Okay computer play music", "okay computer")).toBe("play music");
  });
  it("returns empty for the word alone and null when absent", () => {
    expect(afterWakeWord("Jarvis.", "jarvis")).toBe("");
    expect(afterWakeWord("I was talking about jarvis earlier today", "jarvis")).toBeNull();
    expect(afterWakeWord("hello there", "jarvis")).toBeNull();
  });
});

import { speakable } from "./voice";

describe("speakable", () => {
  it("drops code and markdown", () => {
    expect(speakable("**Done.** See `app.py`:\n```py\nprint(1)\n```\n[docs](http://x)")).toBe("Done. See app.py: (code on screen) docs");
  });
  it("cuts long answers at a sentence", () => {
    const long = "This is a sentence. ".repeat(80);
    const out = speakable(long, 100);
    expect(out.endsWith("The rest is on screen.")).toBe(true);
    expect(out.length).toBeLessThan(140);
  });
});
