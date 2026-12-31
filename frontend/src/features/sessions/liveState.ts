import type { RunLimit, Step, ToolCall } from '../../api/tools';
import type {
  AtFieldExcluded,
  Floor,
  Grounding,
  Participant,
  PhaseEvent,
  StreamPhase,
  Uuid,
} from '../../api/types';

/** The answer being written, as every participant sees it (from `/events`). */
export interface LiveAnswer {
  messageId: Uuid;
  askerId: Uuid | null;
  /** When the server started the answer (epoch ms); null until it says. */
  startedAt: number | null;
  phase: StreamPhase | null;
  warnings: string[];
  personalSourcesDisabled: boolean;
  excluded: AtFieldExcluded[];
  text: string;
  /** Passages found by the search, as far as this reader may know; null when not told. */
  retrieved: number | null;
  /** This reader may not see the answer: no text is ever shown. */
  withheld: boolean;
  /** Steps and tool calls so far; empty until a tool is called. */
  steps: Step[];
  /** The limit the run was told to conclude at. */
  limit: RunLimit | null;
  /** An `answer.error` code, or null. */
  errorKind: string | null;
  /** The answer ended (done or error); the saved message replaces it once reloaded. */
  finished: boolean;
  /** The answer was stopped before the end. */
  cancelled?: boolean;
  /** From `answer.done`: how well sources back the answer. */
  grounding: Grounding | null;
}

/** How the last answer ended when it did not complete. */
export interface Outcome {
  messageId: Uuid;
  askerId: Uuid | null;
  errorKind: string | null;
  cancelled: boolean;
}

export interface RemoteDraft {
  authorId: Uuid;
  text: string;
}

export type ConnectionStatus = 'connecting' | 'open' | 'reconnecting' | 'revoked';

export interface LiveState {
  status: ConnectionStatus;
  participants: Participant[];
  floor: Floor | null;
  draft: RemoteDraft | null;
  live: LiveAnswer | null;
  outcome: Outcome | null;
  /** Follow-ups that arrived after an answer ended (`answer.suggestions`). */
  suggestions?: { messageId: Uuid; items: string[] } | null;
}

export const INITIAL_LIVE_STATE: LiveState = {
  status: 'connecting',
  participants: [],
  floor: null,
  draft: null,
  live: null,
  outcome: null,
};

export type LiveAction =
  | { type: 'event'; name: string; data: Record<string, unknown> }
  | { type: 'open' }
  | { type: 'lost' }
  | { type: 'revoked' }
  | { type: 'clearLive'; messageId: Uuid }
  | { type: 'dismissOutcome' };

const str = (value: unknown): string | null => (typeof value === 'string' ? value : null);

function groundingOf(value: unknown): Grounding | null {
  return value === 'sourced' || value === 'partial' || value === 'none' || value === 'attachments'
    ? value
    : null;
}

function freshAnswer(messageId: Uuid, askerId: Uuid | null): LiveAnswer {
  return {
    messageId,
    askerId,
    startedAt: null,
    phase: null,
    warnings: [],
    personalSourcesDisabled: false,
    excluded: [],
    text: '',
    retrieved: null,
    withheld: false,
    steps: [],
    limit: null,
    errorKind: null,
    finished: false,
    grounding: null,
  };
}

/** The answer an event refers to; a different message id starts a new one. */
function answerFor(state: LiveState, messageId: Uuid): LiveAnswer {
  return state.live?.messageId === messageId ? state.live : freshAnswer(messageId, null);
}

/** `started_at` of an answer event (ISO, UTC). */
function startedOf(data: Record<string, unknown>): number | null {
  const at = Date.parse(str(data['started_at']) ?? '');
  return Number.isNaN(at) ? null : at;
}

function isPhase(value: unknown): value is StreamPhase {
  return value === 'melchior' || value === 'at_field' || value === 'tools' || value === 'balthasar';
}

const byNumber = (a: Step, b: Step) => a.step - b.step;
const byOrdinal = (a: ToolCall, b: ToolCall) => a.ordinal - b.ordinal;

/** A step event replaces the step; the calls told before stay. */
function putStep(steps: Step[], step: Step): Step[] {
  const known = steps.find((s) => s.step === step.step);
  const next = { ...step, calls: step.calls ?? known?.calls ?? [] };
  return [...steps.filter((s) => s.step !== step.step), next].sort(byNumber);
}

/** A call that was allowed (or asked already) waits for a new confirmation. */
function askedAgain(known: ToolCall, call: ToolCall): boolean {
  if (call.status !== 'awaiting_confirmation' || known.status === 'running') return false;
  // Every asking has its own expiry.
  return known.status !== 'awaiting_confirmation' || known.expires_at !== call.expires_at;
}

/** A call event holds the whole call: it replaces the one with the same id. */
function putCall(steps: Step[], call: ToolCall): Step[] {
  const step: Step = steps.find((s) => s.step === call.step) ?? {
    step: call.step,
    status: 'running',
    text: '',
    closing: false,
    input_tokens: null,
    output_tokens: null,
    reasoning_tokens: null,
    started_at: call.requested_at,
    completed_at: null,
    calls: [],
  };
  const known = step.calls.find((c) => c.id === call.id);
  const asked = (known?.asked ?? 0) + (known && askedAgain(known, call) ? 1 : 0);
  const next = asked > 0 ? { ...call, asked } : call;
  const calls = [...step.calls.filter((c) => c.id !== call.id), next].sort(byOrdinal);
  return putStep(steps, { ...step, calls });
}

const CALL_EVENTS = new Set([
  'answer.tool_call',
  'answer.confirmation_wanted',
  'answer.confirmation_decided',
  'answer.question',
  'answer.question_answered',
  'answer.tool_result',
]);

/** One `phase` event on top of what is known of the answer. */
function applyPhase(current: LiveAnswer, data: Record<string, unknown>): LiveAnswer {
  const event = data as unknown as PhaseEvent;
  const count = data['retrieved_count'];
  const retrieved = typeof count === 'number' ? count : current.retrieved;
  switch (event.phase) {
    case 'melchior':
      return {
        ...current,
        phase: 'melchior',
        // The server sends `{code, message}`; the English message is never shown.
        warnings: (event.warnings ?? []).map((w) => (typeof w === 'string' ? w : w.code)),
        personalSourcesDisabled: Boolean(event.personal_sources_disabled),
      };
    case 'at_field':
      return { ...current, phase: 'at_field', excluded: event.excluded ?? [], retrieved };
    case 'tools':
      return { ...current, phase: 'tools' };
    case 'balthasar':
      return { ...current, phase: 'balthasar', retrieved };
    default:
      return current;
  }
}

/** The `phases` of a connection frame, replayed in order; `phase` is where it stands. */
function replay(start: LiveAnswer, data: Record<string, unknown>): LiveAnswer {
  const list: unknown[] = Array.isArray(data['phases']) ? data['phases'] : [];
  const answer = list.reduce<LiveAnswer>(
    (acc, item) =>
      item !== null && typeof item === 'object'
        ? applyPhase(acc, item as Record<string, unknown>)
        : acc,
    start,
  );
  return isPhase(data['phase']) ? { ...answer, phase: data['phase'] } : answer;
}

function applyAnswerEvent(
  state: LiveState,
  name: string,
  data: Record<string, unknown>,
): LiveState {
  const messageId = str(data['message_id']);
  if (!messageId) return state;
  const current = answerFor(state, messageId);
  if (CALL_EVENTS.has(name)) {
    const call = data['call'] as ToolCall | undefined;
    // A withheld answer never shows anything made from it, whatever arrives.
    if (!call || current.withheld) return { ...state, live: current };
    return { ...state, live: { ...current, steps: putCall(current.steps, call) } };
  }
  switch (name) {
    case 'answer.step': {
      const step = data['step'] as Omit<Step, 'calls'> | undefined;
      if (!step || current.withheld) return { ...state, live: current };
      const calls = current.steps.find((s) => s.step === step.step)?.calls ?? [];
      return { ...state, live: { ...current, steps: putStep(current.steps, { ...step, calls }) } };
    }
    case 'answer.limit_reached': {
      const limit = str(data['limit']) as RunLimit | null;
      return { ...state, live: { ...current, limit } };
    }
    case 'answer.started':
      return {
        ...state,
        outcome: null,
        live: { ...freshAnswer(messageId, str(data['asker_id'])), startedAt: startedOf(data) },
      };
    case 'answer.snapshot': {
      // Everything so far, as if this reader had listened from the start.
      const replayed = replay(freshAnswer(messageId, str(data['asker_id'])), data);
      const count = data['retrieved_count'];
      return {
        ...state,
        live: {
          ...replayed,
          startedAt: startedOf(data) ?? current.startedAt,
          retrieved: typeof count === 'number' ? count : replayed.retrieved,
          text: current.withheld ? '' : (str(data['text']) ?? ''),
          steps: !current.withheld && Array.isArray(data['steps']) ? (data['steps'] as Step[]) : [],
          limit: (str(data['limit']) as RunLimit | null) ?? null,
          withheld: current.withheld,
        },
      };
    }
    case 'answer.phase': {
      const next = applyPhase(current, data);
      return next === current ? state : { ...state, live: next };
    }
    case 'answer.delta': {
      const text = str(data['text']);
      // A withheld answer never shows text, whatever arrives.
      if (text === null || current.withheld) return { ...state, live: current };
      return { ...state, live: { ...current, text: current.text + text } };
    }
    case 'answer.reset':
      return { ...state, live: { ...current, text: '' } };
    case 'answer.withheld': {
      // On connect it carries the phases so far; during the answer only the id.
      const base = Array.isArray(data['phases'])
        ? replay(freshAnswer(messageId, str(data['asker_id'])), data)
        : current;
      const startedAt = startedOf(data) ?? current.startedAt;
      return {
        ...state,
        live: { ...base, startedAt, withheld: true, text: '', steps: [], retrieved: null },
      };
    }
    case 'answer.error': {
      const errorKind = str(data['code']) ?? 'internal';
      return {
        ...state,
        live: { ...current, errorKind, finished: true },
        outcome: {
          messageId,
          askerId: current.askerId,
          errorKind,
          cancelled: false,
        },
      };
    }
    case 'answer.done': {
      const cancelled = str(data['status']) === 'cancelled';
      return {
        ...state,
        live: {
          ...current,
          finished: true,
          grounding: groundingOf(data['grounding']),
          ...(cancelled ? { cancelled: true } : {}),
        },
        outcome: cancelled
          ? { messageId, askerId: current.askerId, errorKind: null, cancelled: true }
          : state.outcome,
      };
    }
    default:
      return state;
  }
}

function applyEvent(state: LiveState, name: string, data: Record<string, unknown>): LiveState {
  switch (name) {
    case 'presence': {
      const list = Array.isArray(data['participants']) ? data['participants'] : [];
      return { ...state, participants: list as Participant[] };
    }
    case 'floor': {
      const floor: Floor = {
        holder_id: str(data['holder_id']),
        holder_display_name: str(data['holder_display_name']),
        expires_at: str(data['expires_at']),
      };
      // A draft belongs to the floor holder: a new holder (or none) clears it.
      const keepDraft = state.draft && floor.holder_id === state.draft.authorId;
      return { ...state, floor, draft: keepDraft ? state.draft : null };
    }
    case 'draft': {
      const authorId = str(data['author_id']);
      const text = str(data['text']) ?? '';
      if (!authorId) return state;
      return { ...state, draft: text === '' ? null : { authorId, text } };
    }
    // Handled before the answer events: it must not bring a finished answer back to life.
    case 'answer.suggestions': {
      const messageId = str(data['message_id']);
      const items = data['suggestions'];
      if (!messageId || !Array.isArray(items)) return state;
      return {
        ...state,
        suggestions: {
          messageId,
          items: items.filter((i): i is string => typeof i === 'string').slice(0, 3),
        },
      };
    }
    default:
      if (name.startsWith('answer.')) return applyAnswerEvent(state, name, data);
      return state;
  }
}

export function liveReducer(state: LiveState, action: LiveAction): LiveState {
  switch (action.type) {
    case 'event':
      return applyEvent(state, action.name, action.data);
    case 'open':
      // The server re-sends presence, floor, draft and snapshot on every connection.
      return { ...state, status: 'open', draft: null, live: null };
    case 'lost':
      return state.status === 'revoked' ? state : { ...state, status: 'reconnecting' };
    case 'revoked':
      return { ...INITIAL_LIVE_STATE, status: 'revoked' };
    case 'clearLive':
      return state.live?.messageId === action.messageId ? { ...state, live: null } : state;
    case 'dismissOutcome':
      return { ...state, outcome: null };
  }
}
