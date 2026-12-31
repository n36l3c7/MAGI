/** Error codes returned by the backend that the client reacts to. */
export const ErrorCode = {
  notAuthenticated: 'not_authenticated',
  mfaVerificationRequired: 'mfa_verification_required',
  passwordChangeRequired: 'password_change_required',
  mfaEnrollmentRequired: 'mfa_enrollment_required',
  permissionDenied: 'permission_denied',
  invalidCredentials: 'invalid_credentials',
  invalidProviderCredentials: 'invalid_provider_credentials',
  invalidCode: 'invalid_code',
  invalidPassword: 'invalid_password',
  passwordPolicy: 'password_policy',
  hostNotAllowed: 'host_not_allowed',
  streamInProgress: 'stream_in_progress',
  tooManyStreams: 'too_many_streams',
  validation: 'validation_error',
  insufficientPrivilege: 'insufficient_privilege',
  lastUserManager: 'last_user_manager',
  lastRoleManager: 'last_role_manager',
  invalidSettings: 'invalid_settings',
  network: 'network_error',
  badResponse: 'bad_response',
} as const;

/** Codes of a 403 that restricts the session to a forced step. */
export const SESSION_RESTRICTION_CODES: readonly string[] = [
  ErrorCode.mfaVerificationRequired,
  ErrorCode.passwordChangeRequired,
  ErrorCode.mfaEnrollmentRequired,
];

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  /** Per-field messages of a 422, keyed by the field path without the `body` prefix. */
  readonly fields?: Record<string, string>;
  /** The rest of the `detail` object (everything but `code` and `message`), when present. */
  readonly details?: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    fields?: Record<string, string>,
    details?: Record<string, unknown>,
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    if (fields) this.fields = fields;
    if (details && Object.keys(details).length > 0) this.details = details;
  }

  is(code: string): boolean {
    return this.code === code;
  }
}

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError;
}

interface ValidationItem {
  loc?: unknown;
  msg?: unknown;
}

function fieldKey(loc: unknown): string {
  if (!Array.isArray(loc)) return '';
  const parts = loc.map(String);
  if (parts[0] === 'body' || parts[0] === 'query' || parts[0] === 'path') parts.shift();
  return parts.join('.');
}

/** Builds an ApiError from a response status and its (already parsed) JSON body. */
export function errorFromBody(status: number, body: unknown): ApiError {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (Array.isArray(detail)) {
    const fields: Record<string, string> = {};
    for (const raw of detail as ValidationItem[]) {
      const key = fieldKey(raw?.loc);
      if (key && typeof raw.msg === 'string' && !(key in fields)) fields[key] = raw.msg;
    }
    return new ApiError(status, ErrorCode.validation, 'Validation failed', fields);
  }
  if (detail && typeof detail === 'object') {
    const { code, message, ...details } = detail as {
      code?: unknown;
      message?: unknown;
      [key: string]: unknown;
    };
    if (typeof code === 'string') {
      return new ApiError(
        status,
        code,
        typeof message === 'string' ? message : code,
        undefined,
        details,
      );
    }
  }
  if (typeof detail === 'string') return new ApiError(status, `http_${status}`, detail);
  return new ApiError(status, `http_${status}`, `Request failed (${status})`);
}

export function networkError(cause?: unknown): ApiError {
  const error = new ApiError(0, ErrorCode.network, 'The server could not be reached');
  if (cause !== undefined) error.cause = cause;
  return error;
}
