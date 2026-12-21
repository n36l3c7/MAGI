import { request } from './client';
import { isApiError } from './errors';
import type { HealthResponse, ReadyResponse } from './types';

export const getHealth = (signal?: AbortSignal) =>
  request<HealthResponse>('/health', {
    absolute: true,
    silent: true,
    ...(signal ? { signal } : {}),
  });

/** `/health/ready`: true when the API and its database answer, false on 503 or no answer. */
export async function isApiReady(signal?: AbortSignal): Promise<boolean> {
  try {
    const body = await request<ReadyResponse>('/health/ready', {
      absolute: true,
      silent: true,
      ...(signal ? { signal } : {}),
    });
    return body.status === 'ready';
  } catch (error) {
    if (signal?.aborted) throw error;
    if (isApiError(error)) return false;
    throw error;
  }
}
