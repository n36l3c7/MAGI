import { useQuery } from '@tanstack/react-query';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { reviewsApi, shareRequestsApi } from '../../api/teamwork';
import { PERMISSIONS } from '../../api/types';
import { ContextMenu, cx, useContextMenu } from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import styles from './CollectionsSlot.module.css';
import { resourcePaths } from './paths';

interface Entry {
  to: string;
  label: string;
  count?: number | undefined;
  countLabel?: string;
  active: boolean;
}

const PENDING = { scope: 'to_review' as const, status: 'pending' as const, limit: 1 };

/** Sidebar rows of the team work: documents to review and requests to share. */
export function ReviewEntries() {
  const { has } = usePermissions();
  const navigate = useNavigate();
  const location = useLocation();
  const [params] = useSearchParams();
  const menu = useContextMenu<Entry>();
  const reviewer = has(PERMISSIONS.documentsReview);

  const counts = useQuery({
    queryKey: queryKeys.reviewCounts,
    queryFn: ({ signal }) => reviewsApi.counts({ signal }),
    retry: false,
  });
  // A count only: the list never carries what was submitted.
  const pending = useQuery({
    queryKey: queryKeys.shareRequestList(PENDING),
    queryFn: ({ signal }) => shareRequestsApi.list(PENDING, { signal }),
    enabled: reviewer,
    retry: false,
  });

  const review = location.pathname === resourcePaths.root ? params.get('review') : null;
  const entries: Entry[] = [
    {
      to: `${resourcePaths.root}?review=overdue&sort=review_by&dir=asc`,
      label: t('teamwork.review.sidebarOverdue'),
      count: counts.data?.overdue,
      active: review === 'overdue',
    },
    {
      to: `${resourcePaths.root}?review=due&sort=review_by&dir=asc`,
      label: t('teamwork.review.sidebarDue'),
      count: counts.data?.due,
      active: review === 'due',
    },
  ];
  if (reviewer || has(PERMISSIONS.documentsShareOwn)) {
    const total = reviewer ? pending.data?.total : undefined;
    entries.push({
      to: resourcePaths.reviews,
      label: t(reviewer ? 'teamwork.sharing.title' : 'teamwork.sharing.mineTitle'),
      count: total,
      ...(total === undefined
        ? {}
        : { countLabel: t('teamwork.sharing.pendingCount', { count: total }) }),
      active: location.pathname.startsWith(resourcePaths.reviews),
    });
  }

  return (
    <>
      <ul className={cx(styles.list, styles.trash)}>
        {entries.map((entry) => (
          <li key={entry.to}>
            <Link
              to={entry.to}
              className={cx(styles.link, entry.active && styles.active)}
              aria-current={entry.active ? 'page' : undefined}
              {...menu.bind(entry)}
            >
              <span className={styles.name}>{entry.label}</span>
              {entry.count ? (
                <span
                  className={styles.count}
                  {...(entry.countLabel ? { 'aria-label': entry.countLabel } : {})}
                >
                  {formatNumber(entry.count)}
                </span>
              ) : null}
            </Link>
          </li>
        ))}
      </ul>
      <ContextMenu
        menu={menu}
        label={t('shell.contextMenu.label')}
        items={(entry) => [
          {
            id: 'open',
            label: t('resources.menu.open'),
            onSelect: () => void navigate(entry.to),
          },
        ]}
      />
    </>
  );
}
