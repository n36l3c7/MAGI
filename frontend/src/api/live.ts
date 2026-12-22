/** Read models added by wave 15: the entities of an answer and the status history. */
import { api } from './client';
import type { AnswerEntities, StatusEvent, StatusHistory, Uuid } from './types';

type Signal = { signal?: AbortSignal };
const withSignal = (o?: Signal) => (o?.signal ? { signal: o.signal } : {});

export const answerEntitiesApi = {
  get: (messageId: Uuid, o?: Signal) =>
    api.get<AnswerEntities>(`/messages/${messageId}/entities`, undefined, withSignal(o)),
};

export const statusHistoryApi = {
  list: (params: { module?: StatusEvent['module']; limit?: number } = {}, o?: Signal) =>
    api.get<StatusHistory>('/status/history', { ...params }, withSignal(o)),
};
