import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { queryKeys } from '../../../api/keys';
import { toolsApi, type ToolApproval } from '../../../api/tools';
import type { Uuid } from '../../../api/types';
import { Button, ContextMenu, FormError, useContextMenu } from '../../../components';
import { t } from '../../../i18n';
import { formatDate } from '../../../lib/format';
import { apiErrorText } from '../errors';
import { personLabel, toolLabel } from './labels';
import styles from './tools.module.css';

/** Tools that run without asking again in this session, each revocable. */
export function ToolApprovals({ sessionId }: { sessionId: Uuid }) {
  const queryClient = useQueryClient();
  const menu = useContextMenu<ToolApproval>();
  const query = useQuery({
    queryKey: queryKeys.toolApprovals(sessionId),
    queryFn: ({ signal }) => toolsApi.approvals(sessionId, { signal }),
    retry: false,
  });
  const revoke = useMutation({
    mutationFn: (tool: string) => toolsApi.revokeApproval(sessionId, tool),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.toolApprovals(sessionId) }),
  });
  if (!query.data) {
    return <FormError>{query.isError ? apiErrorText(query.error) : null}</FormError>;
  }
  return (
    <fieldset className={styles.approvals}>
      <legend>{t('tools.approvals.title')}</legend>
      {query.data.length === 0 ? (
        <p className={styles.muted}>{t('tools.approvals.empty')}</p>
      ) : (
        <ul className={styles.plain}>
          {query.data.map((approval) => {
            const name = toolLabel(approval.tool, approval.title);
            return (
              // A context-menu target: focusable so the keyboard reaches it.
              <li
                key={approval.tool}
                className={styles.approval}
                // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
                tabIndex={0}
                {...menu.bind(approval)}
              >
                <strong>{name}</strong>
                <span className={styles.muted}>
                  {t('tools.approvals.by', {
                    name: personLabel(approval.approved_by) ?? t('sessions.composer.someone'),
                    date: formatDate(approval.approved_at),
                  })}
                </span>
                {approval.active ? null : (
                  <span className={styles.muted}>{t('tools.approvals.inactive')}</span>
                )}
                <span className={styles.spacer} />
                <Button
                  size="sm"
                  aria-label={t('tools.approvals.revokeNamed', { name })}
                  onClick={() => revoke.mutate(approval.tool)}
                >
                  {t('tools.approvals.revoke')}
                </Button>
              </li>
            );
          })}
        </ul>
      )}
      <FormError>{revoke.isError ? apiErrorText(revoke.error) : null}</FormError>
      <ContextMenu
        menu={menu}
        label={t('tools.approvals.menu')}
        items={(approval) => [
          {
            id: 'revoke',
            label: t('tools.approvals.revoke'),
            onSelect: () => revoke.mutate(approval.tool),
          },
        ]}
      />
    </fieldset>
  );
}
