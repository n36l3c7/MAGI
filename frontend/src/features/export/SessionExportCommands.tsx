import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { useMatch } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import { paths } from '../../app/paths';
import { useCommandItems } from '../../components';
import { t } from '../../i18n';
import { ExportSessionDialog } from './ExportSessionDialog';
import { openPrintTab, sessionPrintPath } from './links';

/** Pages that live beside the sessions and are not sessions themselves. */
const SIBLING_PAGES = new Set(['nuova', 'modelli']);

/**
 * Palette items "Esporta la sessione" and "Stampa la sessione", present only while a session
 * is open. They use the same dialog and print page as the menus.
 */
export function SessionExportCommands() {
  const match = useMatch(`${paths.sessions}/:id`);
  const id = match?.params['id'];
  const sessionId = id && !SIBLING_PAGES.has(id) ? id : '';
  const session = useQuery({
    queryKey: queryKeys.chatSession(sessionId),
    queryFn: ({ signal }) => sessionsApi.get(sessionId, { signal }),
    enabled: sessionId !== '',
  });
  const [open, setOpen] = useState(false);
  const current = sessionId && session.data ? session.data : null;

  useCommandItems({
    id: 'session-export',
    group: t('sessions.palette.group'),
    items: current
      ? [
          {
            id: 'session-export-markdown',
            label: t('exports.exportSession'),
            icon: 'download',
            keywords: ['esporta', 'markdown', 'scarica', 'export'],
            onSelect: () => setOpen(true),
          },
          {
            id: 'session-print',
            label: t('exports.printSession'),
            icon: 'download',
            keywords: ['stampa', 'pdf', 'print'],
            onSelect: () => openPrintTab(sessionPrintPath(current.id)),
          },
        ]
      : [],
  });

  return <ExportSessionDialog session={open ? current : null} onClose={() => setOpen(false)} />;
}
