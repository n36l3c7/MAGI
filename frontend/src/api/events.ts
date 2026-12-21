import { ErrorCode, SESSION_RESTRICTION_CODES, type ApiError } from './errors';

/** Session-level events raised by the API client; the app reacts to them in one place. */
export type ApiEvent = { type: 'unauthenticated' } | { type: 'restricted'; code: string };

type Listener = (event: ApiEvent) => void;

const listeners = new Set<Listener>();

export function subscribeApiEvents(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Raises the matching event for a failed response. Returns true when one was raised. */
export function notifyApiError(error: ApiError): boolean {
  let event: ApiEvent | null = null;
  if (error.status === 401 && error.code === ErrorCode.notAuthenticated) {
    event = { type: 'unauthenticated' };
  } else if (error.status === 403 && SESSION_RESTRICTION_CODES.includes(error.code)) {
    event = { type: 'restricted', code: error.code };
  }
  if (!event) return false;
  for (const listener of [...listeners]) listener(event);
  return true;
}
