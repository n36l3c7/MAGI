import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../../api/keys';
import { toolsApi, type VerdictOrigin, type VerdictSummary } from '../../../api/tools';
import type { Uuid } from '../../../api/types';
import { Button, ContextMenu, Dialog, useContextMenu } from '../../../components';
import { t } from '../../../i18n';
import { useCopy } from '../useCopy';
import { formatStamp } from '../stamps';
import { personLabel } from './labels';
import styles from './tools.module.css';
import { VerdictDialog } from './VerdictDialog';

const name = (v: VerdictSummary) => t(`tools.verdict.names.${v.verdict}`);
const detail = (v: VerdictSummary) =>
  t('tools.verdict.detail', {
    confidence: v.confidence,
    severity: t(`tools.verdict.severities.${v.severity}`),
  });

/** The stamp: state colour always beside the written verdict. */
export function VerdictMark({
  verdict,
  origin,
}: {
  verdict: VerdictSummary;
  /** Whether the model or a person set it. */
  origin?: VerdictOrigin;
}) {
  return (
    <span className={styles.stampMark} data-verdict={verdict.verdict}>
      <span className={styles.stampTitle}>{t('tools.verdict.title')}</span>
      <strong>{name(verdict)}</strong>
      <span className={styles.stampDetail}>{detail(verdict)}</span>
      {origin ? (
        <span className={styles.stampDetail}>{t(`tools.verdict.origins.${origin}`)}</span>
      ) : null}
    </span>
  );
}

/** The verdict of a session, with its history. */
export function SessionVerdict({ sessionId, canSet }: { sessionId: Uuid; canSet: boolean }) {
  const query = useQuery({
    queryKey: queryKeys.verdict(sessionId),
    queryFn: ({ signal }) => toolsApi.verdict(sessionId, { signal }),
    retry: false,
  });
  const [open, setOpen] = useState(false);
  const [setting, setSetting] = useState(false);
  const startSetting = () => {
    setOpen(false);
    setSetting(true);
  };
  const copy = useCopy();
  const menu = useContextMenu<VerdictSummary | null>();
  const data = query.data;
  if (!data || (!data.current && data.history.length === 0 && !data.withheld)) return null;
  const current = data.current;
  return (
    <>
      <button
        type="button"
        className={styles.stampButton}
        aria-label={
          current
            ? t('tools.verdict.open', {
                name: name(current),
                detail: `${detail(current)} · ${t(`tools.verdict.origins.${current.origin}`)}`,
              })
            : t('tools.verdict.history')
        }
        onClick={() => setOpen(true)}
        {...menu.bind(current)}
      >
        {current ? (
          <VerdictMark verdict={current} origin={current.origin} />
        ) : (
          t('tools.verdict.history')
        )}
      </button>
      <ContextMenu
        menu={menu}
        label={t('tools.verdict.menu')}
        items={(target) => [
          { id: 'history', label: t('tools.verdict.show'), onSelect: () => setOpen(true) },
          ...(canSet ? [{ id: 'set', label: t('tools.verdict.set'), onSelect: startSetting }] : []),
          ...(target
            ? [
                {
                  id: 'copy',
                  label: t('tools.verdict.copy'),
                  onSelect: () => copy(`${name(target)} · ${detail(target)}`),
                },
              ]
            : []),
        ]}
      />
      <Dialog open={open} onClose={() => setOpen(false)} title={t('tools.verdict.history')}>
        {data.withheld ? <p className={styles.muted}>{t('tools.verdict.withheld')}</p> : null}
        {data.history.length === 0 ? <p>{t('tools.verdict.empty')}</p> : null}
        <ul className={styles.plain}>
          {data.history.map((verdict) => {
            const by = personLabel(verdict.set_by);
            return (
              <li key={verdict.id} className={styles.history}>
                <VerdictMark verdict={verdict} origin={verdict.origin} />
                <span className={styles.muted}>
                  {verdict.step === null
                    ? formatStamp(verdict.created_at)
                    : t('tools.verdict.entry', {
                        step: verdict.step,
                        time: formatStamp(verdict.created_at),
                      })}
                  {by
                    ? ` · ${t(verdict.origin === 'person' ? 'tools.verdict.byPerson' : 'tools.verdict.by', { name: by })}`
                    : ''}
                </span>
              </li>
            );
          })}
        </ul>
        {canSet ? <Button onClick={startSetting}>{t('tools.verdict.set')}</Button> : null}
      </Dialog>
      {setting ? <VerdictDialog sessionId={sessionId} onClose={() => setSetting(false)} /> : null}
    </>
  );
}
