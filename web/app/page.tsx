'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AgentRibbon, { type AgentInfo } from '@/components/AgentRibbon';
import CaptainChat from '@/components/CaptainChat';
import MatrixRain from '@/components/MatrixRain';
import PlanPanel, { type PlanStepView } from '@/components/PlanPanel';
import Terminal, { type TerminalLine } from '@/components/Terminal';
import VmScreen from '@/components/VmScreen';
import {
  askCaptain,
  eventSocketUrl,
  fetchStatus,
  sendMessage,
  stopMission,
} from '@/lib/api';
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
  const [status, setStatus] = useState<{ tools: number; model: string; version: string; budget?: number; mode?: string } | null>(
    null,
  );
  const [connected, setConnected] = useState(false);
  const [view, setView] = useState<'plan' | 'vm'>('plan');
  const [busy, setBusy] = useState(false);
  const [taskId, setTaskId] = useState<string | null>(null);
  const [stopped, setStopped] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const [message, setMessage] = useState('');
  const [target, setTarget] = useState('');
  const [installEvent, setInstallEvent] = useState<Event | null>(null);
  const socketRef = useRef<WebSocket | null>(null);
  const cursorRef = useRef(0);

  useEffect(() => {
    fetchStatus()
      .then((payload) => {
        setStatus({
          tools: payload.tools,
          model: payload.model,
          version: payload.version,
          budget: payload.mission_command_budget,
          mode: payload.mission_mode,
        });
        const roster = payload.agents as AgentInfo[];
        if (roster.length) setAgents(roster);
      })
      .catch(() => {
        /* the API may still be starting */
      });
  }, []);

  /**
   * Append transcript lines in animation-frame batches.
   *
   * A salvo emits thousands of lines in a few seconds.  One React update per
   * websocket frame cannot keep up with that, so lines are buffered and
   * flushed once per frame.
   */
  const pendingLines = useRef<TerminalLine[]>([]);
  const flushHandle = useRef<number | null>(null);
  const append = useCallback((line: TerminalLine) => {
    pendingLines.current.push(line);
    if (flushHandle.current !== null) return;
    flushHandle.current = requestAnimationFrame(() => {
      flushHandle.current = null;
      const batch = pendingLines.current;
      pendingLines.current = [];
      if (!batch.length) return;
      setLines((current) => [...current, ...batch]);
    });
  }, []);

  /** Append a Captain line without duplicating a line already shown. */
  const lastCaptainRef = useRef('');
  const say = useCallback(
    (text: string, kind: TerminalLine['kind'] = 'plain') => {
      const line = (text || '').trim();
      if (!line) return;
      lastCaptainRef.current = line;
      append({ agent: 'CAPTAIN', text: line, kind });
    },
    [append],
  );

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
        case 'salvo.queue':
          append({
            agent: 'CAPTAIN',
            text: `salvo queued: ${String(event.data.total ?? '?')} commands across the specialists`,
            kind: 'system',
          });
          break;
        case 'salvo.progress':
          append({
            agent: 'CAPTAIN',
            text: `progress ${String(event.data.done ?? 0)}/${String(event.data.total ?? 0)} commands - ${String(
              event.data.ok ?? 0,
            )} ok, ${String(event.data.failed ?? 0)} failed`,
            kind: 'system',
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
          if (event.data.task_id) setTaskId(String(event.data.task_id));
          append({
            agent: 'CAPTAIN',
            text: `engagement accepted [${String(event.data.badge ?? '')}] scope=${
              event.data.scope ?? ''
            }`,
            kind: 'system',
          });
          break;
        case 'captain.say':
          say(
            String(event.data.text ?? ''),
            String(event.data.phase ?? '') === 'complete' ? 'finding' : 'plain',
          );
          break;
        case 'agent.tool':
          if (event.data.reason) {
            append({
              agent: event.agent ?? '',
              text: `why: ${String(event.data.reason)}`,
              kind: 'system',
            });
          }
          break;
        case 'plan.replan':
          append({
            agent: 'CAPTAIN',
            text: 'Re-planning: a step came back empty, sending a second attempt.',
            kind: 'system',
          });
          break;
        case 'task.complete':
          say(String(event.data.summary ?? ''), 'finding');
          setBusy(false);
          break;
        case 'task.stopped':
          // The Captain narrates the stop itself on ``captain.say``; this
          // event only carries the state change.
          setStopped(true);
          setBusy(false);
          break;
        case 'task.failed':
          say(String(event.data.error ?? ''), 'error');
          setBusy(false);
          break;
        default:
          break;
      }
    },
    [append, say],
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

  const ask = async (question: string) => {
    if (!taskId) return;
    setMessage('');
    append({ agent: 'operator', text: question, kind: 'command' });
    try {
      const reply = await askCaptain(taskId, question);
      // The same answer also arrives on the event stream; the ref keeps the
      // console from printing it twice.
      if (reply.answer && reply.answer !== lastCaptainRef.current) {
        say(reply.answer);
      }
    } catch (error) {
      append({ agent: 'CAPTAIN', text: String(error), kind: 'error' });
    }
  };

  const submit = async () => {
    const text = message.trim();
    if (!text) return;
    if (busy) {
      await ask(text);
      return;
    }
    setBusy(true);
    try {
      const accepted = await sendMessage({
        message: text,
        target: target.trim() || undefined,
        justification: 'operator submitted via the console',
      });
      setTaskId(accepted.task_id);
      setStopped(false);
      setMessage('');
    } catch (error) {
      append({ agent: 'operator', text: String(error), kind: 'error' });
      setBusy(false);
    }
  };

  const stopOp = async () => {
    if (!taskId || stopped) return;
    try {
      const result = await stopMission(taskId);
      setStopped(true);
      append({
        agent: 'CAPTAIN',
        text: `STOP OP: halted the mission, ${result.commands_stopped} running command(s) stopped.`,
        kind: 'system',
      });
    } catch (error) {
      append({ agent: 'CAPTAIN', text: String(error), kind: 'error' });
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
            {status?.budget ? (
              <span className="status-pill">
                <span className="dot" />
                <span className="label">{status.budget} cmd/mission</span>
              </span>
            ) : null}
            <button
              className={`view-toggle ${view === 'vm' ? 'active' : ''}`}
              onClick={() => setView(view === 'vm' ? 'plan' : 'vm')}
            >
              {view === 'vm' ? 'plan' : 'vm screen'}
            </button>
            <button
              className={`stop-op ${stopped ? 'stopped' : ''}`}
              onClick={() => void stopOp()}
              disabled={!taskId || stopped}
              title={
                taskId
                  ? 'Halt the agents on this mission'
                  : 'There is no mission to stop'
              }
            >
              {stopped ? 'STOPPED' : 'STOP OP'}
            </button>
            <button
              className={`captain-toggle ${chatOpen ? 'active' : ''}`}
              onClick={() => setChatOpen((current) => !current)}
              aria-expanded={chatOpen}
              title="Talk to the Captain at any time"
            >
              <span className="glyph" aria-hidden="true">
                🎖️
              </span>
              CAPTAIN CHAT
            </button>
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
                placeholder={
                  busy
                    ? 'ask the Captain: what is running, what did you find?'
                    : 'objective: enumerate the target and report findings'
                }
                aria-label="Objective"
              />
              <button onClick={submit} disabled={!message.trim() || (busy && !taskId)}>
                {busy ? 'ASK' : 'ENGAGE'}
              </button>
            </div>
            <div className="hint">
              Authorization is recorded and badged, not gated. The Captain narrates every step
              while the mission runs, and answers questions from the console at any time.
            </div>
          </section>

          <aside className="column side">
            <div className="tabs">
              <button
                className={view === 'plan' ? 'active' : ''}
                onClick={() => setView('plan')}
              >
                plan
              </button>
              <button
                className={view === 'vm' ? 'active' : ''}
                onClick={() => setView('vm')}
              >
                vm screen
              </button>
            </div>
            {view === 'plan' ? <PlanPanel steps={steps} /> : <VmScreen />}
          </aside>
        </main>

        <CaptainChat
          taskId={taskId}
          stopped={stopped}
          onStop={() => setStopped(true)}
          open={chatOpen}
          onToggle={() => setChatOpen((current) => !current)}
        />
      </div>
    </>
  );
}

