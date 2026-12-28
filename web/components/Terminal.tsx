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
 * Rendered as text rather than inside a terminal emulator so it stays
 * selectable, searchable and legible to a screen reader, and so a mission's
 * tens of thousands of lines can be scrolled without a canvas.  The panel
 * follows new output while the operator is at the bottom and stops following
 * the moment they scroll up to read something.
 */
export default function Terminal({ lines }: Props) {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const stickRef = useRef(true);

  useEffect(() => {
    const body = bodyRef.current;
    if (body && stickRef.current) body.scrollTop = body.scrollHeight;
  }, [lines]);

  return (
    <div className="panel" style={{ flex: 1, minHeight: 0 }}>
      <div className="panel-head">
        <span className="accent">&gt;</span> transcript
        <span style={{ marginLeft: 'auto' }}>{lines.length} lines</span>
      </div>
      <div
        className="panel-body"
        ref={bodyRef}
        role="log"
        aria-live="polite"
        onScroll={() => {
          const body = bodyRef.current;
          if (!body) return;
          stickRef.current =
            body.scrollHeight - body.scrollTop - body.clientHeight < 48;
        }}
      >
        {lines.map((line, index) => (
          <div key={index} className={`log-line ${KIND_CLASS[line.kind ?? 'plain'] ?? ''}`}>
            <span className="log-agent">{line.agent ?? ''}</span>
            <span className="log-text">{line.text}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

