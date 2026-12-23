// Talks to `forge serve`. The token lives in this browser only.

export type Meta = {
  id: string;
  title: string;
  status: string;
  created: number;
  updated: number;
  workspace?: string;
  user?: string;
  project?: string;
  mode?: string;
  unattended?: boolean;
  job?: string;
};

export type Attachment = { path: string; name: string; size: number; type: string };

export type Project = { name: string; path: string; has_instructions: boolean; updated: number };

export type ScoreRun = { project: string; stamp: string; started: number; finished: number; passed: number; total: number };

export type Scorecard = {
  exists: boolean; questions: number; error: string; running: boolean; file: string;
  latest: ScoreRun | null; history: ScoreRun[];
};

export type Job = {
  id: string;
  name: string;
  schedule: string;
  when: string;
  prompt: string;
  project: string;
  enabled: boolean;
  kind?: "chat" | "scorecard";
  next_run: number | null;
  last_run: number | null;
  last_status: string | null;
  last_session: string | null;
};

export type JobInput = Partial<Pick<Job, "name" | "schedule" | "prompt" | "project" | "enabled" | "kind">>;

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

/** Who Jarvis is talking to, and what they've written about themselves. */
export interface Profile {
  name: string;
  text: string;
  max_chars: number;
}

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
    headers["Content-Type"] = raw.type || (raw instanceof File ? "application/octet-stream" : "audio/webm");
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
  create: (opts: { title?: string; project?: string; mode?: string } = {}) => call<Meta>("POST", "/api/sessions", opts),
  rename: (id: string, title: string) => call<Meta>("PATCH", `/api/sessions/${id}`, { title }),
  setMode: (id: string, mode: string) => call<Meta>("PATCH", `/api/sessions/${id}`, { mode }),
  approve: (id: string, approval: string, allow: boolean) =>
    call<{ ok: boolean }>("POST", `/api/sessions/${id}/approvals/${approval}`, { allow }),
  projects: () => call<{ projects: Project[]; templates: string[]; projects_dir: string }>("GET", "/api/projects"),
  createProject: (name: string, template: string) => call<Project>("POST", "/api/projects", { name, template }),
  instructions: async (name: string) =>
    (await call<{ text: string }>("GET", `/api/projects/${encodeURIComponent(name)}/instructions`)).text,
  saveInstructions: (name: string, text: string) =>
    call<Project>("PUT", `/api/projects/${encodeURIComponent(name)}/instructions`, { text }),
  scorecard: (name: string) => call<Scorecard>("GET", `/api/projects/${encodeURIComponent(name)}/scorecard`),
  runScorecard: (name: string) =>
    call<{ started: boolean; questions: number }>("POST", `/api/projects/${encodeURIComponent(name)}/scorecard/run`),
  jobs: () => call<{ jobs: Job[]; timezone: string; enabled: boolean }>("GET", "/api/jobs"),
  createJob: (job: JobInput) => call<Job>("POST", "/api/jobs", job),
  updateJob: (id: string, job: JobInput) => call<Job>("PATCH", `/api/jobs/${id}`, job),
  deleteJob: (id: string) => call<{ deleted: boolean }>("DELETE", `/api/jobs/${id}`),
  runJob: (id: string) => call<{ started: boolean; session: string | null }>("POST", `/api/jobs/${id}/run`),
  events: async (id: string, after = 0) =>
    (await call<{ events: ForgeEvent[] }>("GET", `/api/sessions/${id}/events?after=${after}`)).events,
  upload: (id: string, file: File) =>
    call<Attachment>("POST", `/api/sessions/${id}/files?name=${encodeURIComponent(file.name)}`, undefined, file),
  send: (id: string, text: string, files: string[] = []) =>
    call<{ accepted: boolean; after: number }>("POST", `/api/sessions/${id}/messages`, files.length ? { text, files } : { text }),
  cancel: (id: string) => call<{ cancelled: boolean }>("POST", `/api/sessions/${id}/cancel`),
  profile: () => call<Profile>("GET", "/api/profile"),
  saveProfile: (text: string) => call<Profile>("PUT", "/api/profile", { text }),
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
    "compacted", "assistant_message", "cancelled", "error", "turn_end", "approval_needed",
    "approval_resolved", "mode"];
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
