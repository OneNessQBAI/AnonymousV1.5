'use client';

import type { AgentState } from '@/lib/types';

export interface AgentInfo {
  name: string;
  role: string;
  emoji: string;
  color: string;
}

interface Props {
  agents: AgentInfo[];
  states: Record<string, AgentState>;
}

const STATE_TEXT: Record<AgentState, string> = {
  idle: 'idle',
  running: 'running',
  done: 'done',
  failed: 'failed',
};

/**
 * The strip of agent chips across the top of the interface.
 *
 * Each chip carries its own colour, so an operator can see at a glance
 * which specialist is working and which are finished.
 */
export default function AgentRibbon({ agents, states }: Props) {
  return (
    <div className="ribbon" role="list" aria-label="Agents">
      {agents.map((agent) => {
        const state = states[agent.name] ?? 'idle';
        const classes = ['agent-chip', state];
        if (state === 'running') classes.push('active');
        return (
          <div
            key={agent.name}
            className={classes.join(' ')}
            style={{ borderColor: state === 'running' ? agent.color : undefined }}
            role="listitem"
            title={agent.role}
          >
            <span className="glyph" aria-hidden="true">
              {agent.emoji}
            </span>
            <span className="name" style={{ color: state === 'running' ? agent.color : undefined }}>
              {agent.name}
            </span>
            <span className="state">{STATE_TEXT[state]}</span>
          </div>
        );
      })}
    </div>
  );
}
