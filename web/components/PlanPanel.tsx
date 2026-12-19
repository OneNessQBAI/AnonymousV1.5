'use client';

import { useState } from 'react';

export interface PlanStepView {
  id: string;
  agent: string;
  objective: string;
  status: string;
  summary?: string;
}

interface Props {
  steps: PlanStepView[];
}

/**
 * The engagement plan.
 *
 * Every step is collapsible: the objective is always visible so the
 * operator can see the shape of the engagement at a glance, and the
 * summary expands to show what the specialist actually concluded.
 */
export default function PlanPanel({ steps }: Props) {
  const [open, setOpen] = useState<Record<string, boolean>>({});

  const toggle = (id: string) => {
    setOpen((current) => ({ ...current, [id]: !current[id] }));
  };

  if (steps.length === 0) {
    return (
      <div className="panel" style={{ flex: 1, minHeight: 0 }}>
        <div className="panel-head">
          <span className="accent">&gt;</span> plan
        </div>
        <div className="panel-body">
          <div className="log-line system">
            <span className="log-agent" />
            <span className="log-text">No plan yet. Send an objective to begin.</span>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="panel" style={{ flex: 1, minHeight: 0 }}>
      <div className="panel-head">
        <span className="accent">&gt;</span> plan
        <span style={{ marginLeft: 'auto' }}>{steps.length} steps</span>
      </div>
      <div className="panel-body">
        {steps.map((step) => {
          const expanded = Boolean(open[step.id]);
          const status = (step.status || 'pending').toLowerCase();
          return (
            <div className="plan-step" key={step.id}>
              <div
                className="plan-step-head"
                onClick={() => toggle(step.id)}
                role="button"
                tabIndex={0}
                aria-expanded={expanded}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    toggle(step.id);
                  }
                }}
              >
                <span className={`plan-toggle ${expanded ? 'open' : ''}`}>&gt;</span>
                <span className="plan-badge">{step.agent}</span>
                <span className={`plan-badge ${status}`}>{status}</span>
                <span className="plan-objective">{step.objective}</span>
              </div>
              {expanded && step.summary ? (
                <div className="plan-summary">{step.summary}</div>
              ) : null}
            </div>
          );
        })}
      </div>
    </div>
  );
}
