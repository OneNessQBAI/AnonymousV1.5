'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AgentRibbon, { type AgentInfo } from '@/components/AgentRibbon';
import MatrixRain from '@/components/MatrixRain';
import PlanPanel, { type PlanStepView } from '@/components/PlanPanel';
import Terminal, { type TerminalLine } from '@/components/Terminal';
import { eventSocketUrl, fetchStatus, sendMessage } from '@/lib/api';
import type { AgentState, PlatformEvent } from '@/lib/types';

const FALLBACK_AGENTS: AgentInfo[] = [
  { name: 'CAPTAIN', role: 'Engagement Captain', emoji: '🎖️', color: '#ff9f1c' },
  { name: 'VULN', role: 'Vulnerability Analyst', emoji: '🛰️', color: '#00ff9c' },
  { name: 'EXPLOIT', role: 'Exploit Developer', emoji: '🧨', color: '#ff4d6d' },
  { name: 'PEN', role: 'Penetration Tester', emoji: '🛡️', color: '#00d4ff' },
  { name: 'CODING', role: 'Toolsmith', emoji: '⚙️', color: '#b388ff' },
  { name: 'WEBAPP', role: 'Web Application Specialist', emoji: '🌐', color: '#ffd166' },
];

export default function Page() {
  const [agents, setAgents] = useState<AgentInfo[]>(FALLBACK_AGENTS);
  const [states, setStates] = useState<Record<string, AgentState>>({});
  const [lines, setLines] = useState<TerminalLine[]>([]);
  const [steps, setSteps] = useState<PlanStepView[]>([]);
  const [status, setStatus] = useState<{ tools: number; model: string; version: string } | null>(
    null,
  );
  const [connected, setConnected] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [target, setTarget] = useState('');
  const [installEvent, setInstallEvent] = useState<Event | null>(null);
  const socketRef = useRef<WebSocket | null>(null);
  const cursorRef = useRef(0);

  useEffect(() => {
    fetchStatus()
      .then((payload) => {
        setStatus({ tools: payload.tools, model: payload.model, version: payload.version });
        const roster = payload.agents as AgentInfo[];
        if (roster.length) setAgents(roster);
      })
      .catch(() => {
        /* the API may still be starting */
      });
  }, []);

  const append = useCallback((line: TerminalLine) => {
    setLines((current) => [...current, line]);
  }, []);

  const handleEvent = useCallback(
    (event: PlatformEvent) => {
      if (!event || typeof event.seq !== 'number') return;
      cursorRef.current = Math.max(cursorRef.current, event.seq);

      switch (event.type) {
        case 'command.start':
          append({
            agent: event.agent ?? 'exec',
            text: `$ ${String(event.data.command ?? '')}`,
            kind: 'command',
          });
          break;
        case 'command.output':
          append({ agent: event.agent ?? '', text: String(event.data.line ?? ''), kind: 'plain' });
          break;
        case 'command.end':
          append({
            agent: event.agent ?? 'exec',
            text: `exit=${String(event.data.exit_code ?? '?')} status=${String(
              event.data.status ?? '',
            )}`,
            kind: 'system',
          });
          break;
        case 'agent.start':
          setStates((current) => ({ ...current, [String(event.agent)]: 'running' }));
          append({
            agent: event.agent ?? '',
            text: `started: ${String(event.data.objective ?? '')}`,
            kind: 'system',
          });
          break;
        case 'agent.finish':
          setStates((current) => ({ ...current, [String(event.agent)]: 'done' }));
          append({ agent: event.agent ?? '', text: String(event.data.summary ?? ''), kind: 'plain' });
          break;
        case 'agent.error':
          setStates((current) => ({ ...current, [String(event.agent)]: 'failed' }));
          append({ agent: event.agent ?? '', text: String(event.data.error ?? ''), kind: 'error' });
          break;
        case 'agent.dedup':
          append({
            agent: event.agent ?? '',
            text: `skipped duplicate: ${String(event.data.command ?? '')}`,
            kind: 'system',
          });
          break;
        case 'agent.finding':
          append({
            agent: event.agent ?? '',
            text: `[${String(event.data.severity ?? 'info')}] ${String(event.data.note ?? '')}`,
            kind: 'finding',
          });
          break;
        case 'plan.ready': {
          const plan = (event.data.plan ?? {}) as { steps?: PlanStepView[] };
          if (Array.isArray(plan.steps)) {
            setSteps(plan.steps);
            setStates((current) => {
              const next = { ...current };
              plan.steps?.forEach((step) => {
                next[step.agent] = 'running';
              });
              return next;
            });
          }
          break;
        }
        case 'plan.step': {
          const step = (event.data.step ?? {}) as PlanStepView & { phase?: string };
          if (step.id) {
            setSteps((current) =>
              current.map((item) => (item.id === step.id ? { ...item, ...step } : item)),
            );
            if (step.phase === 'end') {
              setStates((current) => ({
                ...current,
                [String(event.agent)]: step.status === 'failed' ? 'failed' : 'done',
              }));
            }
          }
          break;
        }
        case 'task.created':
          append({
            agent: 'CAPTAIN',
            text: `engagement accepted [${String(event.data.badge ?? '')}] scope=${
              event.data.scope ?? ''
            }`,
            kind: 'system',
          });
          break;
        case 'task.complete':
          append({ agent: 'CAPTAIN', text: String(event.data.summary ?? ''), kind: 'finding' });
          setBusy(false);
          break;
        case 'task.failed':
          append({ agent: 'CAPTAIN', text: String(event.data.error ?? ''), kind: 'error' });
          setBusy(false);
          break;
        default:
          break;
      }
    },
    [append],
  );

  useEffect(() => {
    let socket: WebSocket | null = null;
    let retry: ReturnType<typeof setTimeout> | null = null;
    let closed = false;

    const connect = () => {
      if (closed) return;
      try {
        socket = new WebSocket(eventSocketUrl(cursorRef.current));
      } catch {
        retry = setTimeout(connect, 3000);
        return;
      }
      socketRef.current = socket;
      socket.onopen = () => setConnected(true);
      socket.onclose = () => {
        setConnected(false);
        if (!closed) retry = setTimeout(connect, 2000);
      };
      socket.onerror = () => socket?.close();
      socket.onmessage = (message) => {
        try {
          handleEvent(JSON.parse(message.data) as PlatformEvent);
        } catch {
          /* ignore malformed frames */
        }
      };
    };

    connect();
    return () => {
      closed = true;
      if (retry) clearTimeout(retry);
      socketRef.current?.close();
    };
  }, [handleEvent]);

  useEffect(() => {
    const capture = (event: Event) => {
      event.preventDefault();
      setInstallEvent(event);
    };
    window.addEventListener('beforeinstallprompt', capture);
    return () => window.removeEventListener('beforeinstallprompt', capture);
  }, []);

  const submit = async () => {
    const objective = message.trim();
    if (!objective || busy) return;
    setBusy(true);
    try {
      await sendMessage({
        message: objective,
        target: target.trim() || undefined,
        justification: 'operator submitted via the console',
      });
      setMessage('');
    } catch (error) {
      append({ agent: 'operator', text: String(error), kind: 'error' });
      setBusy(false);
    }
  };

  const install = async () => {
    if (!installEvent) return;
    const prompt = installEvent as Event & {
      prompt: () => Promise<void>;
      userChoice: Promise<{ outcome: string }>;
    };
    await prompt.prompt();
    await prompt.userChoice;
    setInstallEvent(null);
  };

  const toolCount = useMemo(() => status?.tools ?? 0, [status]);

  return (
    <>
      <MatrixRain />
      <div className="shell">
        <header className="masthead">
          <div className="brand">
            <span className="brand-mark">ANONYMOUS V1.5</span>
            <span className="brand-version">{status?.version ?? '1.5.0'}</span>
          </div>
          <div className="masthead-status">
            <span className={`status-pill ${connected ? '' : 'offline'}`}>
              <span className="dot" />
              <span className="label">{connected ? 'stream' : 'offline'}</span>
            </span>
            <span className="status-pill">
              <span className="dot" />
              <span className="label">{toolCount || '—'} tools</span>
            </span>
          </div>
        </header>

        {installEvent ? (
          <div className="install-banner">
            <span>Install Anonymous V1.5 as an app for the full-screen console.</span>
            <button onClick={install}>Install</button>
            <button className="ghost" onClick={() => setInstallEvent(null)}>
              Not now
            </button>
          </div>
        ) : null}

        <AgentRibbon agents={agents} states={states} />

        <main className="stage">
          <section className="column">
            <Terminal lines={lines} />
            <div className="composer">
              <input
                value={target}
                onChange={(event) => setTarget(event.target.value)}
                placeholder="target host:port (optional)"
                aria-label="Target"
                style={{ maxWidth: 260 }}
              />
              <input
                value={message}
                onChange={(event) => setMessage(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') submit();
                }}
                placeholder="objective: enumerate the target and report findings"
                aria-label="Objective"
              />
              <button onClick={submit} disabled={busy || !message.trim()}>
                {busy ? 'RUNNING' : 'ENGAGE'}
              </button>
            </div>
            <div className="hint">
              Authorization is recorded and badged, not gated. Commands run non-interactively in
              the task working directory.
            </div>
          </section>

          <aside className="column side">
            <PlanPanel steps={steps} />
          </aside>
        </main>
      </div>
    </>
  );
}

