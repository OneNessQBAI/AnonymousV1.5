'use client';

import { useEffect, useRef } from 'react';

export interface TerminalLine {
  agent?: string | null;
  text: string;
  kind?: 'command' | 'finding' | 'error' | 'system' | 'plain';
}

interface Props {
  lines: TerminalLine[];
}

const KIND_CLASS: Record<string, string> = {
  command: 'command',
  finding: 'finding',
  error: 'error',
  system: 'system',
  plain: '',
};

/**
 * The live transcript.
 *
 * The transcript is rendered as text rather than inside xterm so that it
 * stays selectable, searchable and legible to a screen reader.  xterm is
 * loaded only in the browser - it touches `self` at module scope, which
 * breaks server-side prerendering - and it backs the operator's own prompt
 * at the foot of the panel.
 */
export default function Terminal({ lines }: Props) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let disposed = false;

    const mount = async () => {
      const [{ Terminal: XTerm }, { FitAddon }] = await Promise.all([
        import('@xterm/xterm'),
        import('@xterm/addon-fit'),
      ]);
      if (disposed) return;

      const term = new XTerm({
        convertEol: true,
        disableStdin: true,
        cursorBlink: false,
        fontFamily:
          "'JetBrains Mono', 'Fira Code', 'SF Mono', Consolas, 'Liberation Mono', monospace",
        fontSize: 12,
        theme: {
          background: '#00000000',
          foreground: '#6b7d88',
          cursor: '#00ff9c',
          selectionBackground: 'rgba(0, 255, 156, 0.22)',
        },
      });
      const fit = new FitAddon();
      term.loadAddon(fit);
      term.open(host);
      term.writeln('operator@anon15:~$ _');

      const onResize = () => {
        try {
          fit.fit();
        } catch {
          /* the host may not be laid out yet */
        }
      };
      onResize();
      window.addEventListener('resize', onResize);

      return () => {
        window.removeEventListener('resize', onResize);
        term.dispose();
      };
    };

    let cleanup: (() => void) | undefined;
    mount().then((teardown) => {
      if (disposed) teardown?.();
      else cleanup = teardown;
    });

    return () => {
      disposed = true;
      cleanup?.();
    };
  }, []);

  useEffect(() => {
    const body = bodyRef.current;
    if (body) body.scrollTop = body.scrollHeight;
  }, [lines]);

  return (
    <div className="panel" style={{ flex: 1, minHeight: 0 }}>
      <div className="panel-head">
        <span className="accent">&gt;</span> transcript
        <span style={{ marginLeft: 'auto' }}>{lines.length} lines</span>
      </div>
      <div className="panel-body" ref={bodyRef} role="log" aria-live="polite">
        {lines.map((line, index) => (
          <div key={index} className={`log-line ${KIND_CLASS[line.kind ?? 'plain'] ?? ''}`}>
            <span className="log-agent">{line.agent ?? ''}</span>
            <span className="log-text">{line.text}</span>
          </div>
        ))}
      </div>
      <div className="terminal-host" ref={hostRef} aria-hidden="true" />
    </div>
  );
}
