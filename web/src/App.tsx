import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, getToken, setToken, stream, type Meta, type VoiceSettings } from "./api";
import { Chat } from "./Chat";
import { loadPrefs, savePrefs, type Prefs } from "./settings";
import { afterWakeWord, apply, build, empty, type Timeline } from "./timeline";
import { HandsFree, micAvailable, PushToTalk, say, stopSpeaking } from "./voice";

type Gate = "loading" | "token" | "ready" | "down";

const ACCENTS: Record<string, string> = { b: "British", a: "American" };

/** "bm_george" -> "George · British male" */
function voiceLabel(id: string): string {
  const m = /^([ab])([mf])_(\w+)$/.exec(id);
  if (!m) return id;
  const name = m[3].charAt(0).toUpperCase() + m[3].slice(1);
  return `${name} · ${ACCENTS[m[1]]} ${m[2] === "m" ? "male" : "female"}`;
}

function TokenScreen({ onDone, wrong }: { onDone: () => void; wrong: boolean }) {
  const [value, setValue] = useState("");
  return (
    <div className="gate">
      <div className="orb big" />
      <h1>Jarvis</h1>
      <p>Enter the access token you set as FORGE_SERVER_TOKEN on the engine.</p>
      {wrong && <p className="error-text">That token didn't work.</p>}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          setToken(value.trim());
          onDone();
        }}
      >
        <input type="password" autoFocus value={value} onChange={(e) => setValue(e.target.value)} placeholder="Access token" />
        <button type="submit" disabled={!value.trim()}>Connect</button>
      </form>
    </div>
  );
}

function SettingsPanel({ prefs, setPrefs, voice, info, onClose, onSignOut }: {
  prefs: Prefs; setPrefs: (p: Prefs) => void; voice?: VoiceSettings; info?: Record<string, any>;
  onClose: () => void; onSignOut: () => void;
}) {
  const voices = voice?.voices ?? [prefs.voice];
  return (
    <div className="sheet-bg" onClick={onClose}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        <h2>Settings</h2>
        <label>Voice
          <select value={prefs.voice} onChange={(e) => setPrefs({ ...prefs, voice: e.target.value })}>
            {voices.map((v) => <option key={v} value={v}>{voiceLabel(v)}</option>)}
          </select>
        </label>
        <button className="ghost" onClick={() => say("Good evening. All systems are ready.", prefs.voice).catch(() => {})}>Play a sample</button>
        <label>Wake word
          <input value={prefs.wakeWord} onChange={(e) => setPrefs({ ...prefs, wakeWord: e.target.value })} />
        </label>
        <label className="row"><input type="checkbox" checked={prefs.autoSpeak} onChange={(e) => setPrefs({ ...prefs, autoSpeak: e.target.checked })} /> Read every answer aloud</label>
        <p className="hint">Answers to spoken questions are always read aloud. Hands-free listening starts from the ear button.</p>
        {info && (
          <div className="info">
            <div>Models: {Object.entries(info.models ?? {}).map(([job, m]) => `${job} ${m}`).join(" · ") || info.model}</div>
            <div>Requests at a time: {info.max_concurrent_requests} · waiting now: {info.waiting_requests}</div>
          </div>
        )}
        <div className="sheet-actions">
          <button className="ghost" onClick={onSignOut}>Forget token</button>
          <button onClick={onClose}>Done</button>
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const [gate, setGate] = useState<Gate>("loading");
  const [wrongToken, setWrongToken] = useState(false);
  const [sessions, setSessions] = useState<Meta[]>([]);
  const [current, setCurrent] = useState<string | null>(null);
  const [timeline, setTimeline] = useState<Timeline>(empty);
  const [draft, setDraft] = useState("");
  const [prefs, setPrefsState] = useState<Prefs>(() => loadPrefs());
  const [voice, setVoice] = useState<VoiceSettings>();
  const [info, setInfo] = useState<Record<string, any>>();
  const [showSettings, setShowSettings] = useState(false);
  const [showList, setShowList] = useState(false);
  const [recording, setRecording] = useState(false);
  const [listening, setListening] = useState(false);
  const [heard, setHeard] = useState("");
  const [notice, setNotice] = useState("");
  const ptt = useRef<PushToTalk | null>(null);
  const hands = useRef<HandsFree | null>(null);
  const spokenTurn = useRef(false);
  const lastSpoken = useRef(0);
  const currentRef = useRef<string | null>(null);
  currentRef.current = current;

  const setPrefs = (p: Prefs) => {
    setPrefsState(p);
    savePrefs(p);
  };

  const refreshSessions = useCallback(async () => {
    setSessions(await api.sessions());
  }, []);

  const connect = useCallback(async () => {
    try {
      await api.health();
    } catch {
      setGate("down");
      return;
    }
    try {
      await refreshSessions();
      setGate("ready");
      setWrongToken(false);
      api.voice().then((v) => {
        setVoice(v);
        if (!localStorage.getItem("forge.prefs")) setPrefs(loadPrefs({ voice: v.voice, wakeWord: v.wake_word }));
      }).catch(() => {});
      api.info().then(setInfo).catch(() => {});
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        setWrongToken(!!getToken());
        setGate("token");
      } else setGate("down");
    }
  }, [refreshSessions]);

  useEffect(() => {
    connect();
  }, [connect]);

  // Load a session, then follow it live.
  useEffect(() => {
    if (!current) {
      setTimeline(empty);
      return;
    }
    let stop: (() => void) | undefined;
    let alive = true;
    api.events(current).then((events) => {
      if (!alive) return;
      const t = build(events);
      lastSpoken.current = t.lastAnswer?.seq ?? 0;   // don't read old answers aloud
      setTimeline(t);
      stop = stream(current, t.lastSeq, (e) => {
        setTimeline((prev) => apply(prev, e));
        if (e.kind === "turn_end") refreshSessions().catch(() => {});
      });
    }).catch((e) => setNotice(String(e.message ?? e)));
    return () => {
      alive = false;
      stop?.();
    };
  }, [current, refreshSessions]);

  // Speak answers: always after a spoken question, or every answer if chosen.
  useEffect(() => {
    const a = timeline.lastAnswer;
    if (!a || a.seq <= lastSpoken.current) return;
    lastSpoken.current = a.seq;
    if (!(prefs.autoSpeak || spokenTurn.current)) return;
    spokenTurn.current = false;
    if (hands.current) hands.current.paused = true;
    say(a.text, prefs.voice)
      .catch(() => setNotice("I couldn't reach the voice service."))
      .finally(() => {
        if (hands.current) hands.current.paused = false;
      });
  }, [timeline.lastAnswer, prefs.autoSpeak, prefs.voice]);

  const send = useCallback(async (text: string, spoken = false) => {
    const words = text.trim();
    if (!words) return;
    setNotice("");
    let sid = currentRef.current;
    try {
      if (!sid) {
        sid = (await api.create()).id;
        currentRef.current = sid;
        setCurrent(sid);
        await refreshSessions();
      }
      spokenTurn.current = spoken;
      await api.send(sid, words);
      setDraft("");
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setNotice("Still working on the last message. Stop it first or wait.");
      else setNotice(e instanceof Error ? e.message : String(e));
    }
  }, [refreshSessions]);

  const togglePtt = async () => {
    const blocked = micAvailable();
    if (blocked) return setNotice(blocked);
    if (!recording) {
      stopSpeaking();
      ptt.current = new PushToTalk();
      try {
        await ptt.current.start();
        setRecording(true);
      } catch {
        setNotice("The microphone is blocked for this page.");
      }
      return;
    }
    setRecording(false);
    const audio = await ptt.current!.stop();
    try {
      const text = await api.transcribe(audio);
      if (text) await send(text, true);
      else setNotice("I didn't catch that.");
    } catch (e) {
      setNotice(e instanceof Error ? e.message : String(e));
    }
  };

  const awaitingCommand = useRef(false);
  const toggleHandsFree = async () => {
    if (hands.current) {
      hands.current.stop();
      hands.current = null;
      setListening(false);
      return;
    }
    const blocked = micAvailable();
    if (blocked) return setNotice(blocked);
    const hf = new HandsFree(async (audio) => {
      let text = "";
      try {
        text = await api.transcribe(audio);
      } catch {
        return;
      }
      if (!text) return;
      const wake = loadPrefs().wakeWord;
      const cmd = awaitingCommand.current ? text : afterWakeWord(text, wake);
      if (cmd === null) return;
      if (cmd === "") {
        awaitingCommand.current = true;   // "Jarvis." ... then the request
        setHeard(`Listening…`);
        return;
      }
      awaitingCommand.current = false;
      setHeard(cmd);
      await send(cmd, true);
    });
    try {
      await hf.start();
      hands.current = hf;
      setListening(true);
    } catch {
      setNotice("The microphone is blocked for this page.");
    }
  };

  useEffect(() => () => hands.current?.stop(), []);

  if (gate === "loading") return <div className="gate"><div className="orb big pulse" /></div>;
  if (gate === "down") return (
    <div className="gate">
      <div className="orb big dim" />
      <h1>Can't reach the engine</h1>
      <p>Check that <code>forge serve</code> is running and this device is on Tailscale.</p>
      <button onClick={connect}>Try again</button>
    </div>
  );
  if (gate === "token") return <TokenScreen wrong={wrongToken} onDone={connect} />;

  const running = timeline.status === "running";
  const title = sessions.find((s) => s.id === current)?.title ?? "New chat";

  return (
    <div className={`app ${showList ? "list-open" : ""}`}>
      <aside className="sidebar">
        <div className="brand"><span className="orb small" /> Jarvis</div>
        <button className="new" onClick={() => { setCurrent(null); setShowList(false); }}>+ New chat</button>
        <nav>
          {sessions.map((s) => (
            <button key={s.id} className={`session ${s.id === current ? "active" : ""}`}
              onClick={() => { setCurrent(s.id); setShowList(false); }}>
              <span className={`dot ${s.status}`} />
              <span className="session-title">{s.title}</span>
            </button>
          ))}
        </nav>
        <button className="ghost settings-btn" onClick={() => setShowSettings(true)}>Settings</button>
      </aside>

      <main>
        <header>
          <button className="ghost menu" onClick={() => setShowList(!showList)} aria-label="Chats">☰</button>
          <div className="title" title={title}>{title}</div>
          <button className={`ghost ear ${listening ? "on" : ""}`} onClick={toggleHandsFree}
            title={listening ? "Stop listening" : `Listen for “${prefs.wakeWord}”`}>
            {listening ? "◉" : "◎"}
          </button>
        </header>

        <Chat timeline={timeline} empty={
          <div className="welcome">
            <div className={`orb big ${listening ? "pulse" : ""}`} />
            <h1>How can I help?</h1>
            <p>Type below, hold the mic to talk, or turn on listening and say “{prefs.wakeWord}”.</p>
          </div>
        } />

        {(notice || (listening && heard)) && (
          <div className={`notice ${notice ? "warn" : ""}`} onClick={() => { setNotice(""); setHeard(""); }}>
            {notice || `Heard: ${heard}`}
          </div>
        )}

        <form className="composer" onSubmit={(e) => { e.preventDefault(); send(draft); }}>
          <textarea
            rows={1}
            value={draft}
            placeholder={running ? "Working… you can type the next message" : "Message Jarvis"}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                if (!running) send(draft);
              }
            }}
          />
          <button type="button" className={`mic ${recording ? "rec" : ""}`} onClick={togglePtt}
            aria-label={recording ? "Stop and send" : "Talk"}>{recording ? "■" : "🎙"}</button>
          {running
            ? <button type="button" className="stop" onClick={() => current && api.cancel(current)}>Stop</button>
            : <button type="submit" disabled={!draft.trim()}>Send</button>}
        </form>
      </main>

      {showSettings && (
        <SettingsPanel prefs={prefs} setPrefs={setPrefs} voice={voice} info={info}
          onClose={() => setShowSettings(false)}
          onSignOut={() => { setToken(""); setShowSettings(false); setGate("token"); }} />
      )}
    </div>
  );
}
