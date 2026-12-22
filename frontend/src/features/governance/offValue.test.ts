import { describe, expect, it } from 'vitest';
import type { EditableSetting } from '../../api/governance';
import { governanceErrorText } from './errors';
import { boundsMessage, offHint, parseDraft } from './settingsModel';
import { ApiError } from '../../api/errors';

const memory: EditableSetting = {
  key: 'ocr_memory_mb',
  group: 'uploads',
  type: 'int',
  value: 2048,
  default: 2048,
  min: 256,
  max: 65536,
  off_value: 0,
  source: 'environment',
};

describe('a setting that can be switched off', () => {
  it('takes the off value as well as the range', () => {
    expect(parseDraft(memory, '0')).toEqual({ ok: true, value: 0 });
    expect(parseDraft(memory, '256')).toEqual({ ok: true, value: 256 });
    expect(parseDraft(memory, '100')).toMatchObject({ ok: false });
    expect(parseDraft(memory, '70000')).toMatchObject({ ok: false });
  });

  it('says so', () => {
    expect(offHint(memory)).toBe('0 = nessun limite.');
    expect(boundsMessage(memory)).toContain('tra 256 e 65536. 0 = nessun limite.');
    expect(offHint({ ...memory, off_value: null })).toBeUndefined();
    expect(parseDraft({ ...memory, off_value: null }, '0')).toMatchObject({ ok: false });
  });
});

describe('judge refusals', () => {
  it.each([
    'judge_incomplete',
    'unknown_provider',
    'invalid_model',
    'unknown_model',
    'provider_unavailable',
    'provider_disabled',
    'provider_not_configured',
  ])('%s is told in Italian', (code) => {
    const text = governanceErrorText(new ApiError(422, code, 'English'));
    expect(text).not.toBe('English');
    expect(text).not.toBe('Si è verificato un errore imprevisto.');
    expect(text).not.toMatch(/^[a-z]+\./);
  });
});
