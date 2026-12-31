import { ApiError, ErrorCode, errorFromBody, networkError } from './errors';
import { notifyApiError } from './events';

export const API_BASE = '/api/v1';
export const CSRF_HEADER = 'X-MAGI-CSRF';

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

export type QueryValue = string | number | boolean | null | undefined | readonly string[];
export type QueryParams = Record<string, QueryValue>;

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  query?: QueryParams;
  /** JSON body. */
  body?: unknown;
  /** Multipart body (uploads). The browser sets the boundary. */
  form?: FormData;
  signal?: AbortSignal;
  /** The route may answer `null`: there is nothing (yet). */
  nullable?: boolean;
  /** Do not raise session events (401 / restriction) for this call. */
  silent?: boolean;
  /** Path is used as is, without the `/api/v1` prefix (health endpoints). */
  absolute?: boolean;
}

export function buildUrl(path: string, query?: QueryParams, absolute = false): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value === undefined || value === null || value === '') continue;
    if (Array.isArray(value)) {
      for (const item of value) params.append(key, item);
    } else {
      params.append(key, String(value));
    }
  }
  const search = params.toString();
  return `${absolute ? '' : API_BASE}${path}${search ? `?${search}` : ''}`;
}

export function isUnsafeMethod(method: string): boolean {
  return !SAFE_METHODS.has(method.toUpperCase());
}

/** Headers every request to the API carries. */
export function baseHeaders(method: string): Record<string, string> {
  return isUnsafeMethod(method) ? { [CSRF_HEADER]: '1' } : {};
}

async function readJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
}

/** Turns a failed response into an ApiError and raises the session events it implies. */
export async function failureFromResponse(response: Response, silent = false): Promise<ApiError> {
  let error = errorFromBody(response.status, await readJson(response));
  const retryAfter = Number(response.headers.get('Retry-After'));
  if (response.status === 429 && retryAfter > 0) {
    error = new ApiError(error.status, error.code, error.message, error.fields, {
      ...error.details,
      retry_after: retryAfter,
    });
  }
  if (!silent) notifyApiError(error);
  return error;
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? 'GET';
  const headers: Record<string, string> = { Accept: 'application/json', ...baseHeaders(method) };
  let body: BodyInit | undefined;
  if (options.form) {
    body = options.form;
  } else if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(options.body);
  }

  let response: Response;
  try {
    response = await fetch(buildUrl(path, options.query, options.absolute), {
      method,
      headers,
      body,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: options.signal ?? null,
    });
  } catch (cause) {
    if (options.signal?.aborted) throw cause;
    throw networkError(cause);
  }

  if (!response.ok) throw await failureFromResponse(response, options.silent);
  if (response.status === 204 || response.status === 205) return undefined as T;
  const parsed = await readJson(response);
  if (parsed === null && !options.nullable) {
    throw new ApiError(response.status, ErrorCode.badResponse, 'The response was not valid JSON');
  }
  return parsed as T;
}

/** A list that is not paged, as the API answers it. */
export interface Listing<T> {
  items: T[];
  total: number;
}

export const itemsIn = <T>(body: Listing<T>): T[] => body.items;

export const api = {
  get: <T>(path: string, query?: QueryParams, options: RequestOptions = {}) =>
    request<T>(path, { ...options, method: 'GET', ...(query ? { query } : {}) }),
  post: <T>(path: string, body?: unknown, options: RequestOptions = {}) =>
    request<T>(path, { ...options, method: 'POST', body }),
  put: <T>(path: string, body?: unknown, options: RequestOptions = {}) =>
    request<T>(path, { ...options, method: 'PUT', body }),
  patch: <T>(path: string, body?: unknown, options: RequestOptions = {}) =>
    request<T>(path, { ...options, method: 'PATCH', body }),
  delete: <T = void>(path: string, query?: QueryParams, options: RequestOptions = {}) =>
    request<T>(path, { ...options, method: 'DELETE', ...(query ? { query } : {}) }),
  upload: <T>(path: string, form: FormData, options: RequestOptions = {}) =>
    request<T>(path, { ...options, method: 'POST', form }),
};
