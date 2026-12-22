// Microphone and speaker. Everything goes through the engine to the Orin's
// whisper (stt) and Kokoro (tts); nothing is sent to an outside service.
import { api } from "./api";

function pickType(): string {
  const types = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"];
  return types.find((t) => typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported(t)) ?? "";
}

export function micAvailable(): string | null {
  if (!window.isSecureContext) return "The microphone needs a secure page: open Forge through https (Tailscale Serve) or on localhost.";
  if (!navigator.mediaDevices?.getUserMedia) return "This browser can't use the microphone.";
  if (typeof MediaRecorder === "undefined") return "This browser can't record audio.";
  return null;
}

/** Push to talk: start() then stop() gives the recording. */
export class PushToTalk {
  private rec?: MediaRecorder;
  private chunks: Blob[] = [];
  private stream?: MediaStream;
  private borrowed = false;

  /**
   * `shared` is the listening mic's stream when listening is on. Phones give
   * a page one live mic at a time, so asking for a second one would cut the
   * first; recording from the same stream keeps both working.
   */
  async start(shared?: MediaStream): Promise<void> {
    const live = shared?.getAudioTracks().some((t) => t.readyState === "live");
    this.borrowed = !!live;
    this.stream = live && shared ? shared : await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    const type = pickType();
    this.rec = new MediaRecorder(this.stream, type ? { mimeType: type } : undefined);
    this.chunks = [];
    this.rec.ondataavailable = (e) => e.data.size && this.chunks.push(e.data);
    this.rec.start();
  }

  stop(): Promise<Blob> {
    return new Promise((resolve) => {
      if (!this.rec) return resolve(new Blob());
      this.rec.onstop = () => {
        if (!this.borrowed) this.stream?.getTracks().forEach((t) => t.stop());
        resolve(new Blob(this.chunks, { type: this.rec?.mimeType || "audio/webm" }));
      };
      this.rec.stop();
    });
  }
}

/**
 * Hands-free listening: a simple voice detector cuts the mic into
 * utterances; each one is transcribed on the Orin and checked for the
 * wake word by the caller.
 */
export class HandsFree {
  paused = false;
  level = 0;
  private stream?: MediaStream;
  private ctx?: AudioContext;
  private timer?: number;
  private rec?: MediaRecorder;
  private chunks: Blob[] = [];
  private speechSince = 0;
  private silenceSince = 0;
  private startedAt = 0;
  private floor = 0.01;

  /** The open mic, for push to talk to share while listening is on. */
  get micStream(): MediaStream | undefined {
    return this.stream;
  }

  constructor(private onUtterance: (audio: Blob) => void, private onLevel?: (level: number, recording: boolean) => void) {}

  async start(): Promise<void> {
    this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    this.ctx = new AudioContext();
    const source = this.ctx.createMediaStreamSource(this.stream);
    const analyser = this.ctx.createAnalyser();
    analyser.fftSize = 1024;
    source.connect(analyser);
    const buf = new Float32Array(analyser.fftSize);
    this.timer = window.setInterval(() => {
      analyser.getFloatTimeDomainData(buf);
      let sum = 0;
      for (const v of buf) sum += v * v;
      const rms = Math.sqrt(sum / buf.length);
      this.level = rms;
      this.tick(rms, performance.now());
      this.onLevel?.(rms, !!this.rec);
    }, 50);
  }

  private tick(rms: number, now: number): void {
    if (this.paused) {
      if (this.rec) this.finish(false);
      return;
    }
    const threshold = Math.max(0.015, this.floor * 3);
    const loud = rms > threshold;
    if (!this.rec) {
      if (!loud) {
        this.floor = this.floor * 0.95 + rms * 0.05; // learn the room's noise
        this.speechSince = 0;
        return;
      }
      if (!this.speechSince) this.speechSince = now;
      if (now - this.speechSince > 120) this.begin(now);
      return;
    }
    if (loud) this.silenceSince = 0;
    else if (!this.silenceSince) this.silenceSince = now;
    if ((this.silenceSince && now - this.silenceSince > 900) || now - this.startedAt > 15000) this.finish(true);
  }

  private begin(now: number): void {
    if (!this.stream) return;
    const type = pickType();
    this.rec = new MediaRecorder(this.stream, type ? { mimeType: type } : undefined);
    this.chunks = [];
    this.rec.ondataavailable = (e) => e.data.size && this.chunks.push(e.data);
    this.rec.start();
    this.startedAt = now;
    this.silenceSince = 0;
  }

  private finish(keep: boolean): void {
    const rec = this.rec;
    if (!rec) return;
    this.rec = undefined;
    this.speechSince = 0;
    const long = performance.now() - this.startedAt > 450;
    rec.onstop = () => {
      if (keep && long) this.onUtterance(new Blob(this.chunks, { type: rec.mimeType || "audio/webm" }));
    };
    rec.stop();
  }

  stop(): void {
    window.clearInterval(this.timer);
    this.rec?.stop();
    this.rec = undefined;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.ctx?.close();
  }
}

/** What's worth saying out loud: no code blocks, links or markdown marks, and not too long. */
export function speakable(markdown: string, max = 700): string {
  let s = markdown
    .replace(/```[\s\S]*?```/g, " (code on screen) ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^#+\s*/gm, "")
    .replace(/[*_~>|]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  if (s.length > max) {
    const cut = s.slice(0, max);
    const end = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("? "), cut.lastIndexOf("! "));
    s = (end > max / 2 ? cut.slice(0, end + 1) : cut) + " The rest is on screen.";
  }
  return s;
}

/** Thrown when the browser won't play sound until the person taps the page. */
export class SpeechBlocked extends Error {
  constructor() {
    super("The browser blocked the answer's audio");
  }
}

// One speaker for the whole app. Phones (iOS Safari above all) only let a
// page play sound from an element or audio context that was started inside
// a tap. A fresh `new Audio()` for each answer plays outside any tap, so the
// first answer could be heard and later ones were silently dropped. So the
// app calls unlockAudio() at the start of every tap that can lead to an
// answer (mic, send, listening, approvals), and every answer then plays
// through this same element and context.
const SILENCE = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";
let player: HTMLAudioElement | null = null;
let ctx: AudioContext | null = null;
let source: AudioBufferSourceNode | null = null;
let gen = 0;          // bumps on every say() and stop, so a stale one ends quietly
let active = false;   // something is being said right now

function element(): HTMLAudioElement {
  if (!player) {
    player = new Audio();
    player.preload = "auto";
    player.setAttribute("playsinline", "");
  }
  return player;
}

function context(): AudioContext | null {
  if (ctx && ctx.state !== "closed") return ctx;
  const AC = window.AudioContext ?? (window as any).webkitAudioContext;
  if (!AC) return null;
  try {
    ctx = new AC();
  } catch {
    ctx = null;
  }
  return ctx;
}

/** Call synchronously at the start of a tap handler, before any await. */
export function unlockAudio(): void {
  const c = context();
  if (c && c.state !== "running") c.resume().catch(() => {});
  if (c) {
    // A silent blip started inside the tap keeps the context allowed.
    try {
      const b = c.createBuffer(1, 1, 22050);
      const s = c.createBufferSource();
      s.buffer = b;
      s.connect(c.destination);
      s.start(0);
    } catch { /* not fatal */ }
  }
  const el = element();
  if (!el.dataset.unlocked && !active) {
    el.src = SILENCE;
    el.play().then(() => { el.dataset.unlocked = "1"; }).catch(() => {});
  }
}

async function playWithContext(data: ArrayBuffer, mine: number): Promise<boolean> {
  const c = context();
  if (!c || c.state !== "running") return false;
  let buf: AudioBuffer;
  try {
    buf = await c.decodeAudioData(data.slice(0));
  } catch {
    return false;   // a format this browser's decoder won't take: use the element
  }
  if (mine !== gen) return true;
  await new Promise<void>((resolve) => {
    const s = c.createBufferSource();
    s.buffer = buf;
    s.connect(c.destination);
    s.onended = () => resolve();
    source = s;
    s.start(0);
  });
  if (mine === gen) source = null;
  return true;
}

async function playWithElement(blob: Blob, mine: number): Promise<void> {
  const el = element();
  const url = URL.createObjectURL(blob);
  try {
    el.src = url;
    await new Promise<void>((resolve, reject) => {
      el.onended = el.onerror = () => resolve();
      el.onpause = () => resolve();
      el.play().catch((e) => reject(e));
    });
  } catch (e: any) {
    if (mine === gen && e?.name === "NotAllowedError") throw new SpeechBlocked();
  } finally {
    el.onended = el.onerror = el.onpause = null;
    URL.revokeObjectURL(url);
  }
}

export async function say(text: string, voice: string): Promise<void> {
  const words = speakable(text);
  if (!words) return;
  const audio = await api.speak(words, voice);
  stopSpeaking();
  const mine = ++gen;
  active = true;
  const data = await audio.arrayBuffer();
  if (mine !== gen) return;
  try {
    if (await playWithContext(data, mine)) return;
    await playWithElement(new Blob([data], { type: audio.type || "audio/mpeg" }), mine);
  } finally {
    if (mine === gen) active = false;
  }
}

export function stopSpeaking(): void {
  gen++;
  active = false;
  try { source?.stop(); } catch { /* already ended */ }
  source = null;
  if (player && !player.paused) player.pause();
}
