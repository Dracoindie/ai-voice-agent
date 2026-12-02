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
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { createSession, type SessionDetails } from "@/lib/api";

const LANGUAGES = [
  { id: "auto", label: "Auto" },
  { id: "en", label: "English" },
  { id: "hi", label: "हिन्दी" },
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
  initializing: "Joining…",
  idle: "Ready",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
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
      <section className="card call-card">
        {!session ? (
          <div className="call-idle">
            <div className="avatar" aria-hidden>
              A
            </div>
            <h1>Talk to Asha</h1>
            <p className="muted">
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
                  {l.label}
                </button>
              ))}
            </div>
            <button className="btn primary big" onClick={start} disabled={starting}>
              {starting ? "Connecting…" : "Start call"}
            </button>
            {error && <p className="error">{error}</p>}
            {lastRoom && (
              <p className="muted small">
                Call ended.{" "}
                <Link href={`/dashboard?call=${encodeURIComponent(lastRoom)}`}>See its latency and cost</Link>
              </p>
            )}
            <p className="muted small">Uses your microphone. Calls are limited to 10 minutes.</p>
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

      <aside className="card tips">
        <h2>Try saying</h2>
        <ul>
          {TRY_SAYING.map((t) => (
            <li key={t}>“{t}”</li>
          ))}
        </ul>
        <p className="muted small">
          Demo patients: Rahul Sharma 98765 43210, Meera Joshi 91234 56780, Imran Khan 99887 76655. You can interrupt
          Asha at any time, just start talking.
        </p>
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
        <span className={`dot state-${state}`} aria-hidden />
        <strong>{label}</strong>
        <span className="muted mono">
          {mm}:{ss}
        </span>
      </div>
      <div className="visualizer">
        <BarVisualizer state={state} track={audioTrack} barCount={7} options={{ minHeight: 12 }} />
      </div>
      {waiting && (
        <p className="muted small center">
          If Asha doesn&apos;t join within a few seconds, check that the agent is running (python -m voice_agent dev).
        </p>
      )}
      <div className="transcript" ref={logRef} aria-live="polite">
        {lines.length === 0 ? (
          <p className="muted small center">The conversation will appear here.</p>
        ) : (
          lines.map((l) => (
            <div key={l.id} className={`bubble ${l.me ? "me" : "agent"}`}>
              {l.text}
            </div>
          ))
        )}
      </div>
      <div className="controls">
        <TrackToggle source={Track.Source.Microphone} className="btn">
          Mic
        </TrackToggle>
        <DisconnectButton className="btn danger">End call</DisconnectButton>
      </div>
      <p className="muted small center mono">{roomName}</p>
    </div>
  );
}
