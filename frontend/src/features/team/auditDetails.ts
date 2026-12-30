import { dictionary } from '../../i18n';

/** Actions whose `reason` detail is a code with a localised name. */
const REASONS: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  'api_key.revoked': dictionary.team.audit.revocationReasons,
  'attachment.unsent_removed': dictionary.team.audit.unsentRemovalReasons,
  'user.restore_voided': dictionary.team.audit.restoreVoidReasons,
  'tool_approval.revoked': dictionary.team.audit.approvalRevocationReasons,
};

/** One line of an audit event's details: `key: value` as plain text. */
export interface DetailLine {
  key: string;
  value: string;
}

function show(value: unknown): string {
  if (typeof value === 'string') return value;
  if (value === null || typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  try {
    return JSON.stringify(value) ?? '';
  } catch {
    return '';
  }
}

/** Details as text lines. Everything is a string: React renders it as text, never as markup. */
export function detailLines(
  details: Record<string, unknown> | null | undefined,
  action?: string,
): DetailLine[] {
  if (!details || typeof details !== 'object') return [];
  return Object.entries(details).map(([key, value]) => {
    const reasons = action !== undefined && key === 'reason' ? REASONS[action] : undefined;
    if (reasons) {
      const text = show(value);
      return { key: dictionary.team.audit.reasonLabel, value: reasons[text] ?? text };
    }
    return { key, value: show(value) };
  });
}
