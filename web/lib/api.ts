import type {
  AgentInfo,
  ChatTurn,
  MissionFile,
  PlatformEvent,
  PlatformStatus,
  ToolRecord,
  TranscriptCommand,
  VncStatus,
  VmResetResult,
  VmRestartResult,
  VmScreenState,
} from './types';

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

/**
 * Ask the Captain about a mission that is still running.
 *
 * The answer is grounded in the Captain's own mission state, so it is
 * available at any point in the engagement.
 */
export function askCaptain(
  taskId: string,
  message: string,
): Promise<{
  task_id: string;
  answer: string;
  source: string;
  pending?: boolean;
  phase: string;
  elapsed?: number;
  done?: number;
  total?: number;
  commands_done?: number;
  commands_total?: number;
  stopped?: boolean;
  files?: MissionFile[];
  history?: ChatTurn[];
}> {
  return request(`/api/chat/tasks/${taskId}/ask`, {
    method: 'POST',
    body: JSON.stringify({ message }),
  });
}

/**
 * STOP OP: halt the agents on one mission.
 *
 * The stop is mission-scoped, so a second engagement running in parallel is
 * not affected.  The Captain keeps the transcript and the findings and waits
 * for the next engage.
 */
export function stopMission(
  taskId: string,
): Promise<{
  task_id: string;
  stopped: boolean;
  commands_stopped: number;
  already_stopped: boolean;
}> {
  return request(`/api/tasks/${taskId}/stop`, { method: 'POST' });
}

/**
 * Clear the stop flag so the next engage starts clean.
 */
export function resumeMission(taskId: string): Promise<{ task_id: string; stopped: boolean }> {
  return request(`/api/tasks/${taskId}/resume`, { method: 'POST' });
}

/**
 * The files a mission has produced: every command's captured output and
 * every file an agent wrote.
 */
export function fetchTaskFiles(
  taskId: string,
): Promise<{ task_id: string; count: number; files: MissionFile[] }> {
  return request(`/api/tasks/${taskId}/files`);
}

/**
 * The mission's files as one zip archive.
 *
 * A mission produces a transcript line per command, and pulling them one
 * at a time is not a thing anybody wants to do.  The archive holds the same
 * files, with their directories, so it unpacks as it was on the machine.
 */
export function taskFilesZipUrl(taskId: string): string {
  return `${API_BASE}/api/tasks/${taskId}/files.zip`;
}

/**
 * The console desk: the platform's own files, outside any mission.
 *
 * The desk exists before the first engagement and outlives every one of
 * them, so the operator can hand a file over and take one back at any
 * time.
 */
export function fetchDeskFiles(): Promise<{ count: number; files: MissionFile[] }> {
  return request('/api/desk');
}

/** The desk's files as one zip archive. */
export function deskFilesZipUrl(): string {
  return `${API_BASE}/api/desk/files.zip`;
}

/**
 * Put a file on the console desk.
 */
export async function uploadDeskFile(
  file: File,
): Promise<{ file: MissionFile; files: MissionFile[] }> {
  const form = new FormData();
  form.append('file', file);
  const response = await fetch(`${API_BASE}/api/desk`, {
    method: 'POST',
    body: form,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${detail.slice(0, 200)}`);
  }
  return (await response.json()) as { file: MissionFile; files: MissionFile[] };
}

/**
 * Ask the Captain when no mission is running.
 *
 * The chat box is open for the whole engagement, so the Captain answers
 * about the platform itself before the first engage and after the last.
 */
export function askCaptainConsole(
  message: string,
): Promise<{
  task_id: string | null;
  answer: string;
  source: string;
  pending?: boolean;
  phase: string;
  stopped?: boolean;
  files?: MissionFile[];
  history?: ChatTurn[];
}> {
  return request('/api/chat/ask', {
    method: 'POST',
    body: JSON.stringify({ message }),
  });
}

/**
 * Put a file into the mission's working directory, in any format.
 *
 * The agents read the working directory, so an uploaded wordlist, script or
 * capture file is available to them immediately.
 */
export async function uploadTaskFile(
  taskId: string,
  file: File,
): Promise<{ task_id: string; file: MissionFile; files: MissionFile[] }> {
  const base = API_BASE;
  const form = new FormData();
  form.append('file', file);
  const response = await fetch(`${base}/api/tasks/${taskId}/files`, {
    method: 'POST',
    body: form,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${detail.slice(0, 200)}`);
  }
  return (await response.json()) as { task_id: string; file: MissionFile; files: MissionFile[] };
}

/**
 * The plain-language status of a mission.  Served without touching the model,
 * so it answers in milliseconds even while every specialist is busy.
 */
export function fetchMissionStatus(taskId: string): Promise<{
  task_id: string;
  phase: string;
  sentence: string;
  elapsed: number;
  done: number;
  total: number;
  steps: { id: string; agent: string; objective: string; status: string; summary?: string }[];
}> {
  return request(`/api/chat/tasks/${taskId}/status`);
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

/**
 * The VM screen: the container's X display, served by the platform.
 *
 * The answer says whether noVNC is installed and whether x11vnc is
 * answering, so the console can explain a missing screen instead of showing
 * a blank frame.
 */
export function fetchVncStatus(): Promise<VncStatus> {
  return request<VncStatus>('/api/vnc');
}

/**
 * What is on the VM screen right now.
 *
 * The answer says whether a window manager is managing the display and how
 * many windows are actually being drawn, which is what tells the console
 * whether the screen is black because nothing is on it or because nothing
 * is being shown.
 */
export function fetchVmScreen(): Promise<VmScreenState> {
  return request<VmScreenState>('/api/vm/screen');
}

/**
 * Put the windows back on the screen.
 *
 * A window is withdrawn when the window manager and the applications start
 * at the same moment, or when the window manager is restarted.  Either way
 * the display is alive and black, and this is the repair.
 */
export function resetVmScreen(): Promise<VmResetResult> {
  return request<VmResetResult>('/api/vm/reset', { method: 'POST' });
}

/**
 * Restart the VM screen.
 *
 * Putting a window back is enough when the display is healthy and one
 * window was withdrawn.  It is not enough when the display itself is in a
 * bad state, and then the whole display is rebuilt.  The frame is reloaded
 * afterwards, because the browser's connection to the old VNC server is
 * gone.
 */
export function restartVmScreen(): Promise<VmRestartResult> {
  return request<VmRestartResult>('/api/vm/restart', { method: 'POST' });
}

/**
 * Every command and response of a mission, in order.
 *
 * The live console gets this on the event stream; this call is for a page
 * that reloaded, so the transcript is never empty when the socket opens.
 */
export function fetchTranscript(
  taskId: string,
  limit = 1000,
  offset = 0,
): Promise<{ task_id: string; total: number; count: number; commands: TranscriptCommand[] }> {
  return request(
    `/api/tasks/${taskId}/transcript?limit=${limit}&offset=${offset}&max_chars=4000`,
  );
}

export type { PlatformEvent };
