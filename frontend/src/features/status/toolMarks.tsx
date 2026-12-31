/** The "destructive" and "safe" marks of a tool, shared by Strumenti and the Nik catalogue. */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { toolsApi, type Tool } from '../../api/tools';
import { ConfirmDialog, Switch, type MenuItem } from '../../components';
import { t } from '../../i18n';
import { governanceErrorText } from '../governance/errors';
import { toolLabel } from '../sessions/tools/labels';

export interface ToolChange {
  name: string;
  enabled?: boolean;
  safe?: boolean;
  destructive?: boolean;
  /** Of a tool of Nik, as it was shown: needed for a change that makes it less strict. */
  definition?: string;
}

/** What the marks need: a tool of `/tools`, or an operation of the Nik catalogue. */
export type Markable = Pick<
  Tool,
  | 'name'
  | 'title'
  | 'destructive'
  | 'declared_destructive'
  | 'safe'
  | 'safe_outdated'
  | 'definition'
> & { kind: Tool['kind'] };

const shown = (tool: Markable) => (tool.definition ? { definition: tool.definition } : {});

export function useToolMarks() {
  const queryClient = useQueryClient();
  const [marking, setMarking] = useState<Markable | null>(null);
  const refresh = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: queryKeys.tools }),
      queryClient.invalidateQueries({ queryKey: queryKeys.nikOperations }),
    ]);
  const update = useMutation({
    mutationFn: ({ name, ...body }: ToolChange) => toolsApi.update(name, body),
    onSettled: refresh,
  });

  // Removing the confirmation is asked first; asking again is not.
  const setSafe = (tool: Markable, safe: boolean) => {
    if (safe) setMarking(tool);
    else update.mutate({ name: tool.name, safe: false });
  };
  const setDestructive = (tool: Markable, destructive: boolean) =>
    update.mutate({ name: tool.name, destructive, ...(destructive ? {} : shown(tool)) });

  const menuItems = (tool: Markable): MenuItem[] => [
    ...(tool.kind !== 'interaction' && !tool.declared_destructive
      ? [
          {
            id: 'destructive',
            label: t(
              tool.destructive ? 'tools.admin.unmarkDestructive' : 'tools.admin.markDestructive',
            ),
            onSelect: () => setDestructive(tool, !tool.destructive),
          },
        ]
      : []),
    ...(tool.kind === 'write' && !tool.destructive
      ? [
          {
            id: 'safe',
            label: t(tool.safe ? 'tools.admin.unmarkSafe' : 'tools.admin.markSafe'),
            onSelect: () => setSafe(tool, !tool.safe),
          },
        ]
      : []),
  ];

  const dialog = marking ? (
    <ConfirmDialog
      title={t('tools.admin.safeTitle', { name: toolLabel(marking.name, marking.title) })}
      objectName={marking.name}
      confirmLabel={t('tools.admin.safeConfirm')}
      danger
      onClose={() => setMarking(null)}
      onConfirm={async () => {
        await update.mutateAsync({ name: marking.name, safe: true, ...shown(marking) });
      }}
      errorMessage={governanceErrorText}
    >
      <p>{t('tools.admin.safeBody')}</p>
    </ConfirmDialog>
  ) : null;

  return { update, setSafe, setDestructive, menuItems, dialog };
}

type Marks = ReturnType<typeof useToolMarks>;

export function DestructiveMark({ tool, marks }: { tool: Markable; marks: Marks }) {
  if (tool.kind === 'interaction') return <>—</>;
  return (
    <Switch
      label={
        <span className="sr-only">{t('tools.admin.destructiveFor', { name: tool.name })}</span>
      }
      checked={tool.destructive}
      disabled={tool.declared_destructive}
      onChange={(event) => marks.setDestructive(tool, event.target.checked)}
    />
  );
}

export function SafeMark({ tool, marks }: { tool: Markable; marks: Marks }) {
  if (tool.kind !== 'write') return <>—</>;
  return (
    <>
      <Switch
        label={<span className="sr-only">{t('tools.admin.safeFor', { name: tool.name })}</span>}
        checked={tool.safe && !tool.destructive}
        disabled={tool.destructive}
        onChange={(event) => marks.setSafe(tool, event.target.checked)}
      />
      {tool.destructive ? <p>{t('tools.admin.noSafeDestructive')}</p> : null}
      {tool.safe_outdated ? <p>{t('tools.admin.safeOutdated')}</p> : null}
    </>
  );
}
