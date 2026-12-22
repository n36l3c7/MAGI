import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMe } from '../../api/auth';
import {
  notificationsApi,
  type NotificationItem,
  type NotificationPage,
} from '../../api/notifications';
import { queryKeys } from '../../api/keys';
import { useToast, type MenuItem } from '../../components';
import { t, type StringKey } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';
import { NOTIFICATIONS_PATH, notificationPath } from './labels';
import { startNotificationFeed } from './stream';

export const POLL_MS = 60_000;
export const PANEL_SIZE = 20;

export const NOTIFICATION_ERROR_CODES: Record<string, StringKey> = {
  notification_not_found: 'notifications.errors.notFound',
  unknown_kind: 'notifications.errors.unknownKind',
  too_many_live_streams: 'sessions.errors.tooManyLiveStreams',
};

const errorText = (error: unknown) =>
  apiErrorMessage(error, {
    codes: NOTIFICATION_ERROR_CODES,
    notFound: 'notifications.loadFailed',
    forbidden: 'common.forbidden',
  });

/**
 * Keeps the unread count and the cached lists up to date from the live feed. True while a
 * stream (of this tab or of another) is delivering; false means the caller must poll.
 */
function useNotificationFeed(): boolean {
  const queryClient = useQueryClient();
  const userId = useMe()?.user.id;
  const [live, setLive] = useState(false);
  useEffect(() => {
    if (!userId) return;
    const abort = new AbortController();
    startNotificationFeed({
      userId,
      signal: abort.signal,
      onLive: setLive,
      onEvent: (name, data) => {
        // A run moved on: only its id travels, the figures are read again.
        if (name === 'evaluation.progress') {
          const runId = data['run_id'];
          if (typeof runId !== 'string') return;
          void queryClient.invalidateQueries(
            { queryKey: queryKeys.evalRun(runId) },
            { cancelRefetch: false },
          );
          void queryClient.invalidateQueries(
            { queryKey: queryKeys.evalRuns, exact: true },
            { cancelRefetch: false },
          );
          return;
        }
        if (!name.startsWith('notifications.')) return;
        const unread = data['unread'];
        if (typeof unread === 'number') {
          // A request already on its way would answer with the older count.
          void queryClient.cancelQueries({ queryKey: queryKeys.notificationsUnread });
          queryClient.setQueryData<NotificationPage>(queryKeys.notificationsUnread, (old) => ({
            items: old?.items ?? [],
            total: unread,
            unread,
          }));
        }
        void queryClient.invalidateQueries({ queryKey: queryKeys.notificationLists });
      },
    });
    return () => {
      abort.abort();
      setLive(false);
    };
  }, [queryClient, userId]);
  return live;
}

/**
 * The bell's count. It comes from the live stream; without one, from
 * `GET /notifications?unread=true&limit=1` every 60 s. Either way it is read again whenever
 * the window comes back to the front.
 */
export function useUnreadCount(): number {
  const queryClient = useQueryClient();
  const live = useNotificationFeed();
  const query = useQuery({
    queryKey: queryKeys.notificationsUnread,
    queryFn: ({ signal }) => notificationsApi.list({ unread: true, limit: 1 }, { signal }),
    refetchInterval: live ? false : POLL_MS,
    refetchOnWindowFocus: false,
    staleTime: 0,
    retry: false,
  });
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === 'hidden') return;
      void queryClient.invalidateQueries({ queryKey: queryKeys.notificationsUnread });
    };
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [queryClient]);
  return query.data?.unread ?? 0;
}

/** Open, mark read and delete, for the panel and the page, with the same menu rows. */
export function useNotificationActions() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const refresh = () => queryClient.invalidateQueries({ queryKey: queryKeys.notifications });

  const markRead = useMutation({
    mutationFn: (item: NotificationItem) => notificationsApi.read(item.id),
    onSuccess: refresh,
    onError: (error) => toast.show(errorText(error)),
  });
  const readAll = useMutation({
    mutationFn: () => notificationsApi.readAll(),
    onSuccess: async () => {
      await refresh();
      toast.show(t('notifications.readAllDone'));
    },
    onError: (error) => toast.show(errorText(error)),
  });
  const remove = useMutation({
    mutationFn: (item: NotificationItem) => notificationsApi.remove(item.id),
    onSuccess: async () => {
      await refresh();
      toast.show(t('notifications.removed'));
    },
    onError: (error) => toast.show(errorText(error)),
  });

  const open = (item: NotificationItem) => {
    if (item.read_at === null) markRead.mutate(item);
    const path = notificationPath(item.link);
    if (path) void navigate(path);
  };

  const items = (item: NotificationItem): MenuItem[] => {
    const rows: MenuItem[] = [];
    if (notificationPath(item.link)) {
      rows.push({
        id: 'open',
        label: t('notifications.open'),
        shortcut: t('resources.menu.enterKey'),
        onSelect: () => open(item),
      });
    }
    if (item.read_at === null) {
      rows.push({
        id: 'read',
        label: t('notifications.markRead'),
        onSelect: () => markRead.mutate(item),
      });
    }
    rows.push({
      id: 'remove',
      label: t('notifications.remove'),
      danger: true,
      separated: rows.length > 0,
      onSelect: () => remove.mutate(item),
    });
    return rows;
  };

  return {
    open,
    items,
    markRead,
    readAll,
    remove,
    goToPage: () => void navigate(NOTIFICATIONS_PATH),
  };
}

export function useNotificationList(
  params: { unread?: boolean; limit: number; offset: number },
  enabled = true,
) {
  return useQuery({
    queryKey: queryKeys.notificationList(params),
    queryFn: ({ signal }) => notificationsApi.list(params, { signal }),
    enabled,
    staleTime: 0,
    retry: false,
    placeholderData: (previous) => previous,
  });
}
