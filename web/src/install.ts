// Whether to suggest adding Jarvis to the iPhone home screen. iOS Safari has
// no install prompt of its own, so the app says how, once, until dismissed.

const KEY = "forge.installHintDismissed";

export type Env = { userAgent: string; maxTouchPoints: number; standalone: boolean; dismissed: boolean };

export function isAppleMobile(userAgent: string, maxTouchPoints: number): boolean {
  if (/iPhone|iPad|iPod/.test(userAgent)) return true;
  // iPadOS reports itself as a Mac, but Macs have no touch screen.
  return /Macintosh/.test(userAgent) && maxTouchPoints > 1;
}

export function shouldShowInstallHint(env: Env): boolean {
  return isAppleMobile(env.userAgent, env.maxTouchPoints) && !env.standalone && !env.dismissed;
}

export function currentEnv(): Env {
  const nav = navigator as Navigator & { standalone?: boolean };
  const standalone = nav.standalone === true || window.matchMedia?.("(display-mode: standalone)").matches === true;
  return {
    userAgent: navigator.userAgent,
    maxTouchPoints: navigator.maxTouchPoints ?? 0,
    standalone,
    dismissed: localStorage.getItem(KEY) === "1",
  };
}

export function dismissInstallHint(): void {
  localStorage.setItem(KEY, "1");
}
