import type { AgentInfo, PlatformEvent, PlatformStatus, ToolRecord } from './types';

/**
 * The API client.
 *
 * The PWA is served by the same FastAPI process, so requests are relative.
 * During `next dev` the rewrites in next.config.mjs forward them to the
 * API on port 8000.
 */

const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? '';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${detail.slice(0, 200)}`);
  }
  return (await response.json()) as T;
}

export function fetchStatus(): Promise<PlatformStatus> {
  return request<PlatformStatus>('/api/status');
}

export function fetchAgents(): Promise<{ captain: AgentInfo; specialists: AgentInfo[] }> {
  return request('/api/agents');
}

export function fetchTools(): Promise<{ count: number; tools: ToolRecord[] }> {
  return request('/api/tools');
}

export function fetchTask(taskId: string) {
  return request<{
    id: string;
    objective: string;
    status: string;
    summary: string;
    plan: { steps: { id: string; agent: string; objective: string; status: string; summary?: string }[] };
    logs: { agent: string; level: string; message: string; created_at: string }[];
  }>(`/api/tasks/${taskId}`);
}

export function sendMessage(payload: {
  message: string;
  target?: string;
  justification?: string;
}): Promise<{ task_id: string; badge: string; scope: string; status: string }> {
  return request('/api/chat', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function runCommand(payload: {
  command: string;
  task_id?: string;
  scope?: string;
  force?: boolean;
}): Promise<{
  command: string;
  exit_code: number | null;
  status: string;
  stdout: string;
  duplicate: boolean;
}> {
  return request('/api/commands', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function eventSocketUrl(cursor: number): string {
  const base = API_BASE || '';
  const protocol = typeof window !== 'undefined' && window.location.protocol === 'https:' ? 'wss' : 'ws';
  const host = typeof window !== 'undefined' ? window.location.host : '127.0.0.1:8000';
  return `${protocol}://${host}${base}/api/events?cursor=${cursor}`;
}

export type { PlatformEvent };
