import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { sessionCheckDuration, usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import { PERMISSIONS } from '../../api/types';
import { BootEnabledContext } from '../../app/bootContext';
import { BootSequence, type BootStep } from '../../components';
import { t } from '../../i18n';
import { useStatusQuery } from './useSystemStatus';

/** Never a flash, never a wait: the screen lasts between these two. */
export const BOOT_MIN_MS = 250;
export const BOOT_MAX_MS = 1500;

const booted = new WeakSet<QueryClient>();

/** Signing out arms the sequence again for the next sign-in. */
export function resetBoot(client: QueryClient): void {
  booted.delete(client);
}

/**
 * Shows the start sequence once, over the application: the pages load underneath, so it
 * adds no delay of its own. A key or a click skips it.
 */
export function BootGate({ children }: { children: ReactNode }) {
  const enabled = useContext(BootEnabledContext);
  const client = useQueryClient();
  const [show, setShow] = useState(() => enabled && !booted.has(client));
  return (
    <>
      {children}
      {show ? (
        <Boot
          onDone={() => {
            booted.add(client);
            setShow(false);
          }}
        />
      ) : null}
    </>
  );
}

function Boot({ onDone }: { onDone: () => void }) {
  const { has } = usePermissions();
  const canList = has(PERMISSIONS.sessionsUse);
  const [start] = useState(() => performance.now());
  const status = useStatusQuery();
  const providers = useQuery({
    queryKey: queryKeys.providers,
    queryFn: ({ signal }) => providersApi.list({ signal }),
    enabled: canList,
    retry: false,
  });
  const statusDone = status.isFetched;
  const providersDone = !canList || providers.isFetched;
  const [times, setTimes] = useState<{ status?: number; providers?: number }>({});
  const finish = useRef(onDone);
  useEffect(() => {
    finish.current = onDone;
  });

  // Durations are recorded when each answer is first seen.
  if (statusDone && times.status === undefined) {
    setTimes((current) => ({ ...current, status: Math.round(performance.now() - start) }));
  }
  if (canList && providers.isFetched && times.providers === undefined) {
    setTimes((current) => ({ ...current, providers: Math.round(performance.now() - start) }));
  }

  const ready = statusDone && providersDone;
  useEffect(() => {
    if (!ready) return;
    const left = Math.max(0, BOOT_MIN_MS - (performance.now() - start));
    const timer = window.setTimeout(() => finish.current(), left);
    return () => window.clearTimeout(timer);
  }, [ready, start]);

  useEffect(() => {
    const skip = () => finish.current();
    const cap = window.setTimeout(skip, BOOT_MAX_MS);
    document.addEventListener('keydown', skip);
    document.addEventListener('pointerdown', skip);
    return () => {
      window.clearTimeout(cap);
      document.removeEventListener('keydown', skip);
      document.removeEventListener('pointerdown', skip);
    };
  }, []);

  const steps: BootStep[] = [
    {
      id: 'casper',
      name: t('modules.casper'),
      task: t('boot.session'),
      done: true,
      ms: sessionCheckDuration(),
    },
    {
      id: 'melchior',
      name: t('modules.melchior'),
      task: t('boot.status'),
      done: statusDone,
      ms: times.status ?? null,
    },
    ...(canList
      ? [
          {
            id: 'balthasar',
            name: t('modules.balthasar'),
            task: t('boot.providers'),
            done: providers.isFetched,
            ms: times.providers ?? null,
          },
        ]
      : []),
  ];
  return <BootSequence steps={steps} />;
}
