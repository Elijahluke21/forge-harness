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

  async start(): Promise<void> {
    this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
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
        this.stream?.getTracks().forEach((t) => t.stop());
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

let current: HTMLAudioElement | null = null;

export async function say(text: string, voice: string): Promise<void> {
  const words = speakable(text);
  if (!words) return;
  const audio = await api.speak(words, voice);
  stopSpeaking();
  const url = URL.createObjectURL(audio);
  current = new Audio(url);
  await new Promise<void>((resolve) => {
    if (!current) return resolve();
    current.onended = current.onerror = () => resolve();
    current.play().catch(() => resolve());
  });
  URL.revokeObjectURL(url);
  current = null;
}

export function stopSpeaking(): void {
  current?.pause();
  current = null;
}
