// Talks to `forge serve`. The token lives in this browser only.

export type Meta = {
  id: string;
  title: string;
  status: string;
  created: number;
  updated: number;
  workspace?: string;
  user?: string;
};

export type ForgeEvent = {
  seq: number;
  session: string;
  kind: string;
  data: Record<string, any>;
  ts: number;
};

export type VoiceSettings = {
  stt_model: string;
  tts_model: string;
  voice: string;
  voices: string[];
  wake_word: string;
};

const TOKEN_KEY = "forge.token";

export function getToken(): string {
  return localStorage.getItem(TOKEN_KEY) ?? "";
}

export function setToken(token: string): void {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function call<T>(method: string, path: string, body?: unknown, raw?: Blob): Promise<T> {
  const headers: Record<string, string> = {};
  const token = getToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;
  let payload: BodyInit | undefined;
  if (raw) {
    payload = raw;
    headers["Content-Type"] = raw.type || "audio/webm";
  } else if (body !== undefined) {
    payload = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, { method, headers, body: payload });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* not json */
    }
    throw new ApiError(res.status, detail);
  }
  const type = res.headers.get("content-type") ?? "";
  return (type.includes("json") ? res.json() : res.blob()) as Promise<T>;
}

export const api = {
  health: () => call<{ ok: boolean; version: string }>("GET", "/api/health"),
  info: () => call<Record<string, any>>("GET", "/api/info"),
  sessions: async () => (await call<{ sessions: Meta[] }>("GET", "/api/sessions")).sessions,
  create: (title = "") => call<Meta>("POST", "/api/sessions", { title }),
  rename: (id: string, title: string) => call<Meta>("PATCH", `/api/sessions/${id}`, { title }),
  events: async (id: string, after = 0) =>
    (await call<{ events: ForgeEvent[] }>("GET", `/api/sessions/${id}/events?after=${after}`)).events,
  send: (id: string, text: string) => call<{ accepted: boolean; after: number }>("POST", `/api/sessions/${id}/messages`, { text }),
  cancel: (id: string) => call<{ cancelled: boolean }>("POST", `/api/sessions/${id}/cancel`),
  voice: () => call<VoiceSettings>("GET", "/api/voice"),
  transcribe: async (audio: Blob) => (await call<{ text: string }>("POST", "/api/voice/transcribe", undefined, audio)).text,
  speak: (text: string, voice?: string) => call<Blob>("POST", "/api/voice/speak", { text, voice }),
};

/** Live events for a session; returns a function that stops listening. */
export function stream(id: string, after: number, onEvent: (e: ForgeEvent) => void, onDown?: () => void): () => void {
  const token = getToken();
  const qs = new URLSearchParams({ after: String(after) });
  if (token) qs.set("token", token);
  const source = new EventSource(`/api/sessions/${id}/stream?${qs}`);
  const kinds = ["session_created", "user_message", "status", "text", "thinking", "tool", "agent",
    "compacted", "assistant_message", "cancelled", "error", "turn_end"];
  const handler = (msg: MessageEvent) => {
    try {
      onEvent(JSON.parse(msg.data));
    } catch {
      /* ignore a bad frame */
    }
  };
  kinds.forEach((k) => source.addEventListener(k, handler));
  source.onerror = () => onDown?.();
  return () => source.close();
}
