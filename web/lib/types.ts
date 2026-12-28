export type AgentState = 'idle' | 'running' | 'done' | 'failed';

export interface AgentInfo {
  name: string;
  role: string;
  emoji: string;
  color: string;
  focus?: string;
}

export interface PlatformEvent {
  seq: number;
  type: string;
  data: Record<string, unknown>;
  task_id?: string | null;
  agent?: string | null;
  ts?: number;
  created_at?: string;
}

export interface PlanStep {
  id: string;
  agent: string;
  objective: string;
  status: string;
  summary?: string;
}

export interface ToolRecord {
  category: string;
  name: string;
  binary: string;
  package: string;
  description: string;
  example: string;
}

export interface PlatformStatus {
  app: string;
  version: string;
  model: string;
  base_url: string;
  tools: number;
  agents: AgentInfo[];
  bus_cursor: number;
  subscribers: number;
  max_tool_rounds: number;
  max_parallel_agents: number;
  mission_mode?: string;
  mission_command_budget?: number;
  salvo_concurrency?: number;
  event_history?: number;
  vnc?: boolean;
}

export interface VncStatus {
  enabled: boolean;
  available: boolean;
  server: boolean;
  url: string;
  proxy: string;
  host: string;
  port: number;
  web_dir: string;
  reason: string;
}

/**
 * One window on the VM screen.
 *
 * `state` is the window manager's view of the window and `map_state` is the
 * X server's: a window can be normal and still not be drawn.
 */
export interface VmWindow {
  id: string;
  name: string;
  class: string;
  state: 'withdrawn' | 'normal' | 'iconic' | 'unknown';
  map_state: 'unmapped' | 'unviewable' | 'viewable' | 'unknown';
  visible: boolean;
}

/**
 * What is on the VM screen right now.
 */
export interface VmScreenState {
  display: string;
  window_manager: boolean;
  windows: VmWindow[];
  visible: number;
  iconic: number;
  error?: string;
}

/**
 * The outcome of putting the windows back on the screen.
 */
export interface VmResetResult {
  restored: string[];
  failed: string[];
  window_manager?: boolean;
  error?: string;
}

/**
 * The outcome of restarting the whole display.
 */
export interface VmRestartResult {
  restarted: boolean;
  visible?: number;
  windows?: number;
  window_manager?: boolean;
  output?: string;
  error?: string;
}

export interface TranscriptCommand {
  id: string;
  agent: string;
  command: string;
  exit_code: number | null;
  status: string;
  output_path: string;
  output: string;
  started_at: string;
  finished_at: string | null;
}

/**
 * One file a mission has produced, offered for download.
 */
export interface MissionFile {
  name: string;
  path: string;
  size: number;
  modified: number;
  url: string;
}

/**
 * One turn of the operator's conversation with the Captain.
 */
export interface ChatTurn {
  role: 'operator' | 'captain';
  content: string;
}
