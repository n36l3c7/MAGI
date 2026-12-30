import type { EditableSetting, SettingValue } from '../../api/governance';
import { dictionary, t } from '../../i18n';

/** Settings whose lower bound is exclusive. */
const EXCLUSIVE_MIN = new Set(['ocr_timeout_seconds', 'floor_idle_seconds']);
const NUMBER_TYPES = ['int', 'integer', 'float', 'number'];
const BOOLEAN_TYPES = ['bool', 'boolean'];
const INTEGER_TYPES = ['int', 'integer'];

export type SettingKind = 'number' | 'boolean' | 'choice' | 'text';

export function settingKind(setting: EditableSetting): SettingKind {
  if (setting.choices && setting.choices.length > 0) return 'choice';
  if (NUMBER_TYPES.includes(setting.type)) return 'number';
  if (BOOLEAN_TYPES.includes(setting.type)) return 'boolean';
  return 'text';
}

/** The interface label for a known key, otherwise null (the page shows the key itself). */
export function settingLabel(key: string): string | null {
  const labels = dictionary.governance.settings.labels as Record<string, string>;
  return labels[key] ?? null;
}

export function settingDescription(key: string): string | undefined {
  return (dictionary.governance.settings.descriptions as Record<string, string>)[key];
}

/** The text of one choice of a setting; the value itself when it has none. */
export function choiceLabel(key: string, value: string): string {
  const all = dictionary.governance.settings.choiceLabels as Record<string, Record<string, string>>;
  return all[key]?.[value] ?? value;
}

export function groupLabel(group: string): string {
  return (dictionary.governance.settings.groups as Record<string, string>)[group] ?? group;
}

/** How a value is written in "default: X". */
export function writeValue(value: SettingValue | null | undefined): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean')
    return t(value ? 'governance.settings.on' : 'governance.settings.off');
  return String(value);
}

/** The text a field starts from. */
export function initialDraft(setting: EditableSetting): string | boolean {
  if (settingKind(setting) === 'boolean') return setting.value === true;
  return setting.value === null || setting.value === undefined ? '' : String(setting.value);
}

export type Parsed = { ok: true; value: SettingValue } | { ok: false; message: string };

/** Turns what was typed into the value to send, or says why it cannot be sent. */
export function parseDraft(setting: EditableSetting, draft: string | boolean): Parsed {
  const kind = settingKind(setting);
  if (kind === 'boolean') return { ok: true, value: draft === true };
  const text = String(draft).trim();
  if (setting.key === 'currency' && !/^[A-Z]{3}$/.test(text)) {
    return { ok: false, message: t('governance.settings.invalidCurrency') };
  }
  if (kind !== 'number') return { ok: true, value: text };
  const value = Number(text);
  if (text === '' || Number.isNaN(value)) {
    return { ok: false, message: t('governance.settings.notANumber') };
  }
  if (INTEGER_TYPES.includes(setting.type) && !Number.isInteger(value)) {
    return { ok: false, message: t('governance.settings.invalid') };
  }
  if (setting.off_value != null && value === setting.off_value) return { ok: true, value };
  const { min, max } = setting;
  if (min != null || max != null) {
    const belowMin = min != null && (EXCLUSIVE_MIN.has(setting.key) ? value <= min : value < min);
    if (belowMin || (max != null && value > max)) {
      return { ok: false, message: boundsMessage(setting) };
    }
  }
  return { ok: true, value };
}

/** "0 = no limit." for a setting that can be switched off; nothing otherwise. */
export function offHint(setting: EditableSetting): string | undefined {
  return setting.off_value == null
    ? undefined
    : t('governance.settings.offValue', { value: String(setting.off_value) });
}

/** The interface text for a value the server refused, built from the known bounds. */
export function boundsMessage(setting: EditableSetting): string {
  return [rangeMessage(setting), offHint(setting)].filter(Boolean).join(' ');
}

function rangeMessage(setting: EditableSetting): string {
  const { min, max } = setting;
  if (min != null && EXCLUSIVE_MIN.has(setting.key)) {
    return t('governance.settings.invalidMinExclusive', { min: String(min) });
  }
  if (min != null && max != null) {
    return t('governance.settings.invalidRange', { min: String(min), max: String(max) });
  }
  if (min != null) return t('governance.settings.invalidMin', { min: String(min) });
  if (max != null) return t('governance.settings.invalidMax', { max: String(max) });
  return t('governance.settings.invalid');
}

export function isChanged(setting: EditableSetting, draft: string | boolean | undefined): boolean {
  if (draft === undefined) return false;
  return draft !== initialDraft(setting);
}
