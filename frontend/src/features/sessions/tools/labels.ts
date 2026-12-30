import type { Person, ToolCall } from '../../../api/tools';
import { locale, dictionary, t } from '../../../i18n';
import { nikCodeLabel } from '../../integrations/errors';
import { formatStamp } from '../stamps';

const NAMES: Readonly<Record<string, string>> = dictionary.tools.names;
const ERRORS: Readonly<Record<string, string>> = dictionary.tools.callErrors;

/** The interface name of a tool; one without a label keeps its title, then its name. */
export const toolLabel = (tool: string, title = ''): string =>
  // The title of a Nik operation comes from Nik: it says where it is from.
  NAMES[tool] ?? (tool.startsWith('nik__') && title ? `Nik · ${title}` : title || tool);

export const callStatusLabel = (status: ToolCall['status']): string =>
  t(`tools.statuses.${status}`);

export const callErrorLabel = (code: string): string =>
  ERRORS[code] ?? nikCodeLabel(code) ?? t('tools.callErrors.other', { code });

export const personLabel = (person: Person | null): string | null =>
  person === null
    ? null
    : person.deleted
      ? t('common.deletedUser')
      : (person.display_name ?? t('sessions.composer.someone'));

/** "Approvato una volta · da Alice · 14:05"; null while nothing was decided. */
export function decisionLine(
  call: Pick<ToolCall, 'decision' | 'decided_by' | 'decided_at'>,
): string | null {
  if (!call.decision) return null;
  const decision = t(`tools.decisions.${call.decision}`);
  const name = personLabel(call.decided_by);
  const time = formatStamp(call.decided_at);
  if (name) return t('tools.decidedBy', { decision, name, time });
  return time ? t('tools.decidedAt', { decision, time }) : decision;
}

/** Seconds the call ran, with one decimal; null when not known. */
export function callSeconds(call: ToolCall): string | null {
  const from = Date.parse(call.started_at ?? '');
  const to = Date.parse(call.completed_at ?? '');
  if (Number.isNaN(from) || Number.isNaN(to)) return null;
  return (Math.max(0, to - from) / 1000).toLocaleString(locale, { maximumFractionDigits: 1 });
}

export const formatArguments = (args: Record<string, unknown>): string =>
  JSON.stringify(args, null, 2);

/** A call that will not change any more. */
export const isOver = (status: ToolCall['status']): boolean =>
  status === 'done' ||
  status === 'failed' ||
  status === 'denied' ||
  status === 'cancelled' ||
  status === 'effect_unknown';
