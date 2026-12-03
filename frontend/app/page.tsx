"use client";

import "@livekit/components-styles";

import {
  BarVisualizer,
  DisconnectButton,
  LiveKitRoom,
  RoomAudioRenderer,
  StartAudio,
  TrackToggle,
  useConnectionState,
  useLocalParticipant,
  useTranscriptions,
  useVoiceAssistant,
} from "@livekit/components-react";
import { ConnectionState, MediaDeviceFailure, Track } from "livekit-client";
import {
  CalendarClock,
  CalendarDays,
  CalendarX,
  CircleAlert,
  Clock,
  Headset,
  Languages,
  LoaderCircle,
  MessageCircle,
  Phone,
  PhoneOff,
  Pill,
  ShieldCheck,
  Stethoscope,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { createSession, type SessionDetails } from "@/lib/api";

const LANGUAGES = [
  { id: "auto", label: "Auto" },
  { id: "en", label: "English" },
  { id: "hi", label: "हिन्दी" },
];

const CAN_ASK = [
  { Icon: CalendarDays, title: "Book an appointment", text: "Find the right doctor and a free slot" },
  { Icon: CalendarClock, title: "Reschedule", text: "Move an existing booking" },
  { Icon: CalendarX, title: "Cancel", text: "Cancel after a quick check" },
  { Icon: Clock, title: "Timings and fees", text: "Clinic hours, doctors, fees, services" },
  { Icon: Headset, title: "Talk to a human", text: "Front desk or a callback" },
];

const TRY_SAYING = [
  "I need to see a skin doctor tomorrow morning.",
  "What are Dr. Mehta's fees?",
  "I want to move my appointment. My number is 98765 43210.",
  "मुझे कल बच्चों के डॉक्टर से मिलना है।",
  "Do you have parking?",
  "Please cancel my appointment.",
];

const STATE_LABEL: Record<string, string> = {
  connecting: "Connecting…",
  "pre-connect-buffering": "Connecting…",
  initializing: "Connecting…",
  idle: "Ready",
  listening: "Listening",
  thinking: "Thinking…",
  speaking: "Asha speaking",
  disconnected: "Call ended",
  failed: "Connection failed",
};

export default function CallPage() {
  const [language, setLanguage] = useState("auto");
  const [session, setSession] = useState<SessionDetails | null>(null);
  const [lastRoom, setLastRoom] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const start = useCallback(async () => {
    setError(null);
    setStarting(true);
    try {
      setSession(await createSession(language));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setStarting(false);
    }
  }, [language]);

  const end = useCallback(() => {
    setSession((s) => {
      if (s) setLastRoom(s.room_name);
      return null;
    });
  }, []);

  return (
    <div className="call-layout">
      <section className="card call-card" aria-label="Call Asha">
        {!session ? (
          <div className="call-idle">
            <span className="eyebrow">
              <Stethoscope size={14} aria-hidden /> AI receptionist · English &amp; हिन्दी
            </span>
            <h1>Talk to Asha</h1>
            <p className="muted lead">
              Our AI receptionist books, reschedules and cancels appointments, and answers questions about doctors,
              timings and fees. English and Hindi.
            </p>
            <div className="segmented" role="radiogroup" aria-label="Call language">
              {LANGUAGES.map((l) => (
                <button
                  key={l.id}
                  role="radio"
                  aria-checked={language === l.id}
                  className={language === l.id ? "active" : ""}
                  onClick={() => setLanguage(l.id)}
                >
                  {l.id === "auto" && <Languages size={14} aria-hidden style={{ marginRight: 6, verticalAlign: -2 }} />}
                  {l.label}
                </button>
              ))}
            </div>
            <button className="start-call" onClick={start} disabled={starting} aria-busy={starting}>
              {starting ? <LoaderCircle size={34} className="spin" aria-hidden /> : <Phone size={34} aria-hidden />}
              <span>{starting ? "Connecting…" : "Start call"}</span>
            </button>
            {error && (
              <p className="error" role="alert">
                <CircleAlert size={16} aria-hidden /> {error}
              </p>
            )}
            {lastRoom && (
              <p className="muted small">
                Call ended.{" "}
                <Link href={`/dashboard?call=${encodeURIComponent(lastRoom)}`}>See its latency and cost</Link>
              </p>
            )}
            <p className="muted small notice-line">
              <ShieldCheck size={14} className="icon-muted" aria-hidden /> Uses your microphone. Calls are limited to 10
              minutes.
            </p>
          </div>
        ) : (
          <LiveKitRoom
            serverUrl={session.server_url}
            token={session.participant_token}
            connect
            audio
            video={false}
            onDisconnected={end}
            onMediaDeviceFailure={(f) => {
              setError(
                f === MediaDeviceFailure.PermissionDenied
                  ? "Microphone permission was denied. Allow it in the browser and try again."
                  : "No microphone found."
              );
              end();
            }}
            className="room"
          >
            <ActiveCall roomName={session.room_name} />
            <RoomAudioRenderer />
            <StartAudio label="Click to enable audio" className="btn" />
          </LiveKitRoom>
        )}
      </section>

      <aside className="side" aria-label="Help">
        <section className="card">
          <h2>
            <Pill size={18} className="icon-muted" aria-hidden /> What you can ask
          </h2>
          <ul className="ask-list">
            {CAN_ASK.map(({ Icon, title, text }) => (
              <li key={title}>
                <span className="ask-icon" aria-hidden>
                  <Icon size={18} />
                </span>
                <div>
                  <strong>{title}</strong>
                  <span>{text}</span>
                </div>
              </li>
            ))}
          </ul>
        </section>
        <section className="card">
          <h2>
            <MessageCircle size={18} className="icon-muted" aria-hidden /> Try saying
          </h2>
          <ul className="say-list">
            {TRY_SAYING.map((t) => (
              <li key={t}>“{t}”</li>
            ))}
          </ul>
          <p className="demo-patients">
            Demo patients: Rahul Sharma 98765 43210, Meera Joshi 91234 56780, Imran Khan 99887 76655. You can interrupt
            Asha at any time, just start talking.
          </p>
        </section>
      </aside>
    </div>
  );
}

function ActiveCall({ roomName }: { roomName: string }) {
  const { state, audioTrack, agent } = useVoiceAssistant();
  const connection = useConnectionState();
  const { localParticipant } = useLocalParticipant();
  const transcriptions = useTranscriptions();
  const logRef = useRef<HTMLDivElement>(null);
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    const t0 = Date.now();
    const id = setInterval(() => setElapsed(Math.floor((Date.now() - t0) / 1000)), 1000);
    return () => clearInterval(id);
  }, []);

  const lines = useMemo(
    () =>
      transcriptions
        .filter((t) => t.text.trim())
        .map((t) => ({
          id: t.streamInfo.id,
          text: t.text,
          me: t.participantInfo.identity === localParticipant.identity,
        })),
    [transcriptions, localParticipant.identity]
  );

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: "smooth" });
  }, [lines]);

  const waiting = connection === ConnectionState.Connected && !agent;
  const label = waiting ? "Waiting for Asha…" : STATE_LABEL[state] ?? state;
  const mm = String(Math.floor(elapsed / 60)).padStart(2, "0");
  const ss = String(elapsed % 60).padStart(2, "0");

  return (
    <div className="call-active">
      <div className="call-head">
        <span className={`status-chip state-${waiting ? "connecting" : state}`} role="status" aria-live="polite">
          <span className="dot" aria-hidden />
          {label}
        </span>
        <span className="timer" aria-label={`Call time ${mm}:${ss}`}>
          <Clock size={15} aria-hidden /> {mm}:{ss}
        </span>
      </div>

      <div className="stage">
        <div className={`orb-wrap state-${state}`} aria-hidden>
          <span className="ring r1" />
          <span className="ring r2" />
          <span className="ring r3" />
          <div className="orb">
            <Stethoscope size={42} strokeWidth={1.8} />
          </div>
        </div>
        <span className="stage-name">Asha</span>
        <div className="visualizer">
          <BarVisualizer state={state} track={audioTrack} barCount={7} options={{ minHeight: 12 }} />
        </div>
      </div>

      {waiting && (
        <p className="hint">
          <CircleAlert size={16} aria-hidden style={{ flex: "none", marginTop: 2 }} />
          If Asha doesn&apos;t join within a few seconds, check that the agent is running (python -m voice_agent dev).
        </p>
      )}
      <div className="transcript" ref={logRef} aria-live="polite" aria-label="Live transcript">
        {lines.length === 0 ? (
          <div className="transcript-empty">
            <MessageCircle size={22} aria-hidden />
            The conversation will appear here.
          </div>
        ) : (
          lines.map((l) => (
            <div key={l.id} className={`msg ${l.me ? "me" : "agent"}`}>
              <span className="msg-avatar" aria-hidden>
                {l.me ? "You" : "A"}
              </span>
              <div className="bubble">
                <span className="sr-only">{l.me ? "You: " : "Asha: "}</span>
                {l.text}
              </div>
            </div>
          ))
        )}
      </div>
      <div className="controls">
        <TrackToggle source={Track.Source.Microphone} className="btn">
          Mic
        </TrackToggle>
        <DisconnectButton className="btn danger">
          <PhoneOff size={16} aria-hidden /> End call
        </DisconnectButton>
      </div>
      <p className="room-id mono">{roomName}</p>
    </div>
  );
}
