import { t, type StringKey } from '../../i18n';

const SINGULAR = new Set([
  'ip',
  'domain',
  'hash',
  'cve',
  'asn',
  'mitre',
  'url',
  'email',
  'filename',
]);

/** Short name of one entity type ("Dominio"); unknown types are shown in capitals. */
export function entityTypeSingular(type: string): string {
  return SINGULAR.has(type) ? t(`entities.typeSingular.${type}` as StringKey) : type.toUpperCase();
}

export function entitySourceLabel(source: string): string {
  if (source === 'regex' || source === 'manual' || source === 'import') {
    return t(`entities.source.${source}` as StringKey);
  }
  return source;
}
