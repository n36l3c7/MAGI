import { it } from '../../i18n';

const NAMES: Readonly<Record<string, string>> = it.team.audit.actionNames;

/** The Italian name of an audit action; a code this client does not know stays as it is. */
export const actionLabel = (code: string): string => NAMES[code] ?? code;

const TARGETS: Readonly<Record<string, string>> = it.team.audit.targetTypeNames;

/** The label of an audit target type; one without a name stays as it is. */
export const targetTypeLabel = (code: string): string => TARGETS[code] ?? code;
