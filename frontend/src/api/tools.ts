/** Tools of a session (wave 21): steps, confirmations, questions, verdicts and the admin list. */
import { api, itemsIn } from './client';
import type { Listing } from './client';
import type { MessageContext, Tlp, Uuid } from './types';

export interface Person {
  id: Uuid;
  display_name: string | null;
  deleted: boolean;
}

export type ToolKind = 'read' | 'write' | 'interaction';

export type ToolCallStatus =
  | 'running'
  | 'awaiting_confirmation'
  | 'awaiting_answer'
  | 'approved'
  | 'denied'
  | 'done'
  | 'failed'
  | 'cancelled'
  /** A write whose outcome is not known: it may or may not have happened. */
  | 'effect_unknown';

export type ToolDecision =
  | 'once'
  | 'session'
  | 'deny'
  | 'expired'
  | 'safe'
  | 'remembered'
  | 'answer'
  /** A question answered by a playbook, not by a person. */
  | 'playbook';

export interface CallDocument {
  id: Uuid;
  title: string;
  tlp: Tlp;
  /** The version that was read. */
  version?: { id: Uuid; number: number } | null;
}

/** A result of Nik, structured for people. Its content is untrusted: shown as text only. */
export type ResultView =
  | { kind: 'table'; columns: string[]; rows: string[][]; total: number; shown: number }
  | { kind: 'record'; fields: { name: string; value: string }[] }
  | { kind: 'text'; text: string };

export type NikCategory = 'query' | 'incident' | 'search' | 'action' | 'other';

/** A call to Nik, as `GET .../nik-activity` lists it. */
export interface NikCall {
  call_id: Uuid;
  message_id: Uuid;
  step: number;
  ordinal: number;
  time: string;
  tool: string;
  title: string;
  category: NikCategory;
  status: ToolCallStatus;
  withheld: boolean;
  arguments: Record<string, unknown>;
  summary: string;
  decision: ToolDecision | null;
  decision_note: string | null;
  decided_by: Person | null;
  decided_at: string | null;
  error: string | null;
  at_field_blocked: boolean;
  tlp: Tlp | null;
  web_url: string | null;
  operation: { method: string; path: string } | null;
  truncated: boolean;
  result_view: ResultView | null;
}

export interface ToolCall {
  id: Uuid;
  step: number;
  ordinal: number;
  tool: string;
  /** May be empty (unknown tool). */
  title: string;
  kind: ToolKind;
  /** Confirmed call by call: never approved for the session. */
  destructive: boolean;
  status: ToolCallStatus;
  /** A document behind it is not readable: arguments, summary, result and question are empty. */
  withheld: boolean;
  arguments: Record<string, unknown>;
  arguments_hash: string;
  question: { question: string; options: string[] } | null;
  summary: string;
  /** Only from `GET .../steps`; live events leave it out. */
  result?: string | null;
  /** Like `result`: only from `GET .../steps`, and only for some calls of Nik. */
  result_view?: ResultView | null;
  truncated: boolean;
  error: string | null;
  /** The screen of the other system behind the call, on its configured address. */
  web_url?: string | null;
  /** The real request of a call to Nik. */
  http?: { method: string; path: string } | null;
  tlp: Tlp | null;
  at_field_blocked: boolean;
  documents: CallDocument[];
  decision: ToolDecision | null;
  decision_note: string | null;
  decided_by: Person | null;
  requested_at: string;
  expires_at: string | null;
  decided_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  /** Set by the client: how many times the confirmation was asked again. */
  asked?: number;
}

export interface Step {
  step: number;
  status: 'running' | 'complete' | 'error' | 'cancelled';
  /** Cut off by a restart of the server: the next step is the same one, made again. */
  interrupted?: boolean;
  text: string;
  /** The model was told to conclude by a limit. */
  closing: boolean;
  input_tokens: number | null;
  output_tokens: number | null;
  reasoning_tokens: number | null;
  started_at: string;
  completed_at: string | null;
  calls: ToolCall[];
}

export type RunLimit = 'steps' | 'time' | 'context' | 'loop' | 'budget' | 'tokens' | 'waiting';
export type ToolsSupport = 'available' | 'unsupported';

export interface AnswerSteps {
  message_id: Uuid;
  status: string;
  withheld: boolean;
  tools: ToolsSupport | null;
  limit_reached: RunLimit | null;
  steps: Step[];
}

export interface StepContext {
  step: number;
  tool_choice: 'auto' | 'none';
  tools: { name: string; description: string; parameters: unknown }[];
  context: MessageContext;
  appended: {
    step: number;
    text: string;
    calls: ToolCall[];
    results: { call_id: Uuid; tool: string; withheld: boolean; content: string | null }[];
    notice: string | null;
  }[];
}

export interface PendingCall {
  session_id: Uuid;
  session_title: string;
  message_id: Uuid;
  call: ToolCall;
}

export interface DecisionBody {
  decision: 'once' | 'session' | 'deny';
  arguments_hash: string;
  note?: string;
}

export interface ReplyBody {
  option?: number;
  text?: string;
}

export interface ToolApproval {
  tool: string;
  title: string;
  approved_by: Person | null;
  approved_at: string;
  active: boolean;
}

export type VerdictName = 'false_positive' | 'undetermined' | 'true_positive';
export type Severity = 'low' | 'medium' | 'high' | 'critical';

export interface VerdictSummary {
  verdict: VerdictName;
  confidence: number;
  severity: Severity;
}

export type VerdictOrigin = 'model' | 'person';

/** The verdict as a session carries it. */
export interface SessionVerdictSummary extends VerdictSummary {
  set_by: VerdictOrigin;
}

export interface Verdict extends VerdictSummary {
  id: Uuid;
  origin: VerdictOrigin;
  /** Both null when a person set it. */
  message_id: Uuid | null;
  step: number | null;
  set_by: Person | null;
  created_at: string;
}

export interface SessionVerdicts {
  current: Verdict | null;
  history: Verdict[];
  withheld: boolean;
}

export interface VerdictBody {
  verdict: VerdictName;
  severity: Severity;
  confidence: number;
}

export interface Tool {
  name: string;
  title: string;
  description: string;
  /** As it is used: stricter than `declared_kind` when an administrator said so. */
  kind: ToolKind;
  declared_kind: ToolKind;
  force_write: boolean;
  destructive: boolean;
  /** Its source says so: the mark cannot be removed. */
  declared_destructive: boolean;
  source: string;
  permission: string;
  result_tlp: Tlp | null;
  allowed_providers: string[] | null;
  enabled: boolean;
  safe: boolean;
  safe_outdated: boolean;
  /** Of a tool of Nik, else null: sent back to make it less strict. */
  definition: string | null;
  updated_at: string | null;
  updated_by: Person | null;
}

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});
const session = (id: Uuid) => `/sessions/${encodeURIComponent(id)}`;

export const toolsApi = {
  steps: (sessionId: Uuid, messageId: Uuid, o?: Signal) =>
    api.get<AnswerSteps>(
      `${session(sessionId)}/messages/${messageId}/steps`,
      undefined,
      withSignal(o),
    ),
  nikActivity: (sessionId: Uuid, params: { limit: number; offset: number }, o?: Signal) =>
    api.get<{ items: NikCall[]; total: number }>(
      `${session(sessionId)}/nik-activity`,
      params,
      withSignal(o),
    ),
  stepContext: (sessionId: Uuid, messageId: Uuid, step: number, o?: Signal) =>
    api.get<StepContext>(
      `${session(sessionId)}/messages/${messageId}/steps/${step}/context`,
      undefined,
      withSignal(o),
    ),
  pending: (o?: Signal) =>
    api.get<{ items: PendingCall[] }>('/tool-calls/pending', undefined, withSignal(o)),
  decide: (sessionId: Uuid, callId: Uuid, body: DecisionBody) =>
    api.post<ToolCall>(`${session(sessionId)}/tool-calls/${callId}/decision`, body),
  answer: (sessionId: Uuid, callId: Uuid, body: ReplyBody) =>
    api.post<ToolCall>(`${session(sessionId)}/tool-calls/${callId}/answer`, body),
  approvals: (sessionId: Uuid, o?: Signal) =>
    api
      .get<Listing<ToolApproval>>(`${session(sessionId)}/tool-approvals`, undefined, withSignal(o))
      .then(itemsIn<ToolApproval>),
  revokeApproval: (sessionId: Uuid, tool: string) =>
    api.delete(`${session(sessionId)}/tool-approvals/${encodeURIComponent(tool)}`),
  verdict: (sessionId: Uuid, o?: Signal) =>
    api.get<SessionVerdicts>(`${session(sessionId)}/verdict`, undefined, withSignal(o)),
  setVerdict: (sessionId: Uuid, body: VerdictBody) =>
    api.put<SessionVerdicts>(`${session(sessionId)}/verdict`, body),
  list: (o?: Signal) =>
    api.get<Listing<Tool>>('/tools', undefined, withSignal(o)).then(itemsIn<Tool>),
  update: (
    name: string,
    body: { enabled?: boolean; safe?: boolean; destructive?: boolean; definition?: string },
  ) => api.patch<Tool>(`/tools/${encodeURIComponent(name)}`, body),
  updateSource: (source: string, body: { enabled: boolean }) =>
    api
      .patch<Listing<Tool>>(`/tools/sources/${encodeURIComponent(source)}`, body)
      .then(itemsIn<Tool>),
};
