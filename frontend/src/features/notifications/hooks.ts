import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { notificationsApi, type NotificationItem } from '../../api/notifications';
import { queryKeys } from '../../api/keys';
import { useToast, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';
import { NOTIFICATIONS_PATH, notificationPath } from './labels';

export const POLL_MS = 60_000;
export const PANEL_SIZE = 20;

const errorText = (error: unknown) =>
  apiErrorMessage(error, {
    codes: {},
    notFound: 'notifications.loadFailed',
    forbidden: 'common.forbidden',
  });

/**
 * The bell's count: `GET /notifications?unread=true&limit=1` every 60 s and whenever the window
 * comes back to the front. No live push in this wave.
 */
export function useUnreadCount(): number {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: queryKeys.notificationsUnread,
    queryFn: ({ signal }) => notificationsApi.list({ unread: true, limit: 1 }, { signal }),
    refetchInterval: POLL_MS,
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
