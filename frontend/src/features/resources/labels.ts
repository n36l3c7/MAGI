import type { StatusLevel } from '../../components';
import { t, type StringKey } from '../../i18n';
import type { DocumentSummary, EntityType } from '../../api/types';

const DOC_TYPE: Record<string, StringKey> = {
  manual: 'resources.docType.manual',
  runbook: 'resources.docType.runbook',
  technology: 'resources.docType.technology',
  incident_report: 'resources.docType.incident_report',
  research: 'resources.docType.research',
  other: 'resources.docType.other',
};

export function docTypeLabel(value: string): string {
  const key = DOC_TYPE[value];
  return key ? t(key) : value;
}

export function visibilityLabel(value: string): string {
  return value === 'shared' ? t('resources.visibility.shared') : t('resources.visibility.personal');
}

const INDEX: Record<string, { level: StatusLevel; key: StringKey }> = {
  ready: { level: 'operational', key: 'resources.index.ready' },
  pending: { level: 'degraded', key: 'resources.index.pending' },
  indexing: { level: 'degraded', key: 'resources.index.indexing' },
  error: { level: 'down', key: 'resources.index.error' },
};

export function indexStatus(value: string): { level: StatusLevel; text: string } {
  const entry = INDEX[value];
  return entry ? { level: entry.level, text: t(entry.key) } : { level: 'unknown', text: value };
}

const TLP_NAMES: Record<string, StringKey> = {
  clear: 'resources.tlp.clear',
  green: 'resources.tlp.green',
  amber: 'resources.tlp.amber',
  amber_strict: 'resources.tlp.amber_strict',
  red: 'resources.tlp.red',
};

/** Long description of a TLP level, for select options. */
export function tlpLabel(value: string): string {
  const key = TLP_NAMES[value];
  return key ? t(key) : value;
}

const ENTITY_LABEL: Record<EntityType, StringKey> = {
  ip: 'resources.entityType.ip',
  domain: 'resources.entityType.domain',
  hash: 'resources.entityType.hash',
  cve: 'resources.entityType.cve',
  asn: 'resources.entityType.asn',
  mitre: 'resources.entityType.mitre',
  url: 'resources.entityType.url',
  email: 'resources.entityType.email',
  filename: 'resources.entityType.filename',
};

export function entityTypeLabel(value: string): string {
  const key = ENTITY_LABEL[value as EntityType];
  return key ? t(key) : value.toUpperCase();
}

export const isDeleted = (doc: Pick<DocumentSummary, 'deleted_at'>): boolean =>
  doc.deleted_at !== null;

const FORMAT_LABEL: Record<string, StringKey> = {
  stix: 'resources.rail.formatStix',
  misp: 'resources.rail.formatMisp',
  ioc_list: 'resources.rail.formatIocList',
};

/** Name of a structured indicator format ("STIX 2.1"). */
export function importFormatLabel(value: string): string {
  const key = FORMAT_LABEL[value];
  return key ? t(key) : value;
}
