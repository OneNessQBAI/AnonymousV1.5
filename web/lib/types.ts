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
}
