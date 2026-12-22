import { describe, expect, it } from 'vitest';
import { ApiError } from '../api/errors';
import { KEY_ERROR_CODES } from '../features/apikeys/keyModel';
import { AUTH_ERROR_CODES, genericErrorMessage } from '../features/auth/messages';
import { GOVERNANCE_ERROR_CODES } from '../features/governance/errors';
import { MODEL_ERROR_CODES } from '../features/models/messages';
import { NOTIFICATION_ERROR_CODES } from '../features/notifications/hooks';
import { QUALITY_ERROR_CODES } from '../features/quality/errors';
import { RESOURCE_ERROR_CODES, resourceErrorMessage } from '../features/resources/messages';
import { apiErrorText, SESSION_ERROR_CODES, streamErrorText } from '../features/sessions/errors';
import { TEAM_ERROR_CODES } from '../features/team/messages';
import { TEMPLATE_ERROR_CODES } from '../features/templates/errors';
import { t, type StringKey } from '../i18n';
import { COMMON_ERROR_CODES } from './errorText';

const MAPS: Record<string, Record<string, StringKey>> = {
  common: COMMON_ERROR_CODES,
  apikeys: KEY_ERROR_CODES,
  auth: AUTH_ERROR_CODES,
  governance: GOVERNANCE_ERROR_CODES,
  models: MODEL_ERROR_CODES,
  notifications: NOTIFICATION_ERROR_CODES,
  quality: QUALITY_ERROR_CODES,
  resources: RESOURCE_ERROR_CODES,
  sessions: SESSION_ERROR_CODES,
  team: TEAM_ERROR_CODES,
  templates: TEMPLATE_ERROR_CODES,
};

describe('every code an error map handles has a text', () => {
  it.each(Object.entries(MAPS))('%s', (_name, map) => {
    const missing = Object.entries(map)
      // `t` gives the key back when there is no string for it.
      .filter(([, key]) => !t(key) || t(key) === key)
      .map(([code]) => code);
    expect(missing).toEqual([]);
  });
});

describe('codes that used to read as a generic failure', () => {
  const generic = t('common.unexpectedError');
  const error = (code: string, status = 409) => new ApiError(status, code, 'English');

  it.each([
    'csrf_header_required',
    'draft_too_long',
    'export_too_large',
    'invalid_query',
    'message_not_found',
    'semantic_unavailable',
    'stop_not_allowed',
    'too_many_live_streams',
    'unsupported_format',
  ])('sessions: %s', (code) => {
    expect(apiErrorText(error(code))).not.toBe(generic);
  });

  it.each(['entity_not_found', 'structured_too_deep', 'structured_too_large', 'export_too_large'])(
    'resources: %s',
    (code) => {
      expect(resourceErrorMessage(error(code))).not.toBe(generic);
    },
  );

  it.each(['mfa_already_enabled', 'mfa_not_enabled', 'mfa_not_enrolling', 'mfa_not_pending'])(
    'sign-in: %s',
    (code) => {
      expect(genericErrorMessage(error(code))).not.toBe(generic);
    },
  );

  it('has its own words for a lost access on the answer stream', () => {
    expect(streamErrorText('access_revoked')).not.toBe(streamErrorText('internal'));
  });
});
