import { dictionary } from '../../i18n';

const NAMES: Readonly<Record<string, string>> = dictionary.team.audit.actionNames;

/** The interface name of an audit action; a code this client does not know stays as it is. */
export const actionLabel = (code: string): string => NAMES[code] ?? code;

const TARGETS: Readonly<Record<string, string>> = dictionary.team.audit.targetTypeNames;

/** The label of an audit target type; one without a name stays as it is. */
export const targetTypeLabel = (code: string): string => TARGETS[code] ?? code;
