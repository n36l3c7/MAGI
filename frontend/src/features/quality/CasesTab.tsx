import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { evaluationApi, itemsOf } from '../../api/resources';
import { PERMISSIONS, type EvalCase } from '../../api/types';
import {
  Button,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  RouteProgress,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { qualityErrorText } from './errors';
import { CaseDialog, type CaseDialogTarget } from './CaseDialog';
import { kindLabel } from './labels';
import styles from './Quality.module.css';

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'application/yaml' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  URL.revokeObjectURL(url);
}

/** What a good answer to the case contains, folded; nothing when the case expects none. */
function ExpectedAnswer({ value }: { value: EvalCase }) {
  const facts = value.expected_facts ?? [];
  const notes = value.expected_answer_notes ?? '';
  if (value.facts_withheld) {
    return <p className={styles.muted}>{t('quality.cases.factsWithheld')}</p>;
  }
  if (facts.length === 0 && !notes) return null;
  return (
    <details className={styles.details}>
      <summary>{t('quality.cases.expectedAnswer', { count: facts.length })}</summary>
      <ol>
        {facts.map((fact) => (
          <li key={fact}>{fact}</li>
        ))}
      </ol>
      {notes ? <p className={styles.modelText}>{notes}</p> : null}
    </details>
  );
}

/** `Casi`: the evaluation cases, with import and export of the whole set as YAML. */
export function CasesTab() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const { has } = usePermissions();
  const canManage = has(PERMISSIONS.evaluationManage);
  const menu = useContextMenu<EvalCase>();
  const [dialog, setDialog] = useState<CaseDialogTarget | null>(null);
  const [removing, setRemoving] = useState<EvalCase | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const cases = useQuery({
    queryKey: queryKeys.evalCases,
    queryFn: async ({ signal }) => itemsOf(await evaluationApi.cases({ signal })),
    retry: false,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: queryKeys.evalCases });

  const toggle = useMutation({
    mutationFn: (c: EvalCase) => evaluationApi.updateCase(c.id, { enabled: !c.enabled }),
    onSuccess: () => void refresh(),
    onError: (error) => toast.show(qualityErrorText(error)),
  });
  const exporter = useMutation({
    mutationFn: () => evaluationApi.exportYaml(),
    onSuccess: (yaml) => download(t('quality.cases.exportFile'), yaml),
    onError: () => toast.show(t('quality.cases.exportFailed')),
  });
  const importer = useMutation({
    mutationFn: async (file: File) => evaluationApi.importYaml(await file.text()),
    onSuccess: (result) => {
      void refresh();
      const count = result.imported ?? result.created;
      toast.show(
        typeof count === 'number'
          ? t('quality.cases.importedCount', { count })
          : t('quality.cases.imported'),
      );
    },
    onError: (error) => toast.show(`${t('quality.cases.importFailed')} ${qualityErrorText(error)}`),
  });

  const edit = (c: EvalCase) => setDialog({ mode: 'edit', value: c });

  const columns: Column<EvalCase>[] = [
    {
      key: 'question',
      header: t('quality.cases.columns.question'),
      render: (c) => (
        <>
          <span className={styles.excerpt}>{c.question}</span>
          <ExpectedAnswer value={c} />
        </>
      ),
    },
    { key: 'kind', header: t('quality.cases.columns.kind'), render: (c) => kindLabel(c.kind) },
    {
      key: 'documents',
      header: t('quality.cases.columns.documents'),
      align: 'right',
      mono: true,
      render: (c) => formatNumber(c.expected_document_ids.length),
    },
    {
      key: 'enabled',
      header: t('quality.cases.columns.enabled'),
      render: (c) => t(c.enabled ? 'quality.cases.enabled' : 'quality.cases.disabled'),
    },
  ];

  const items = (c: EvalCase): MenuItem[] => [
    ...(canManage
      ? [
          { id: 'edit', label: t('quality.cases.menu.edit'), onSelect: () => edit(c) },
          {
            id: 'duplicate',
            label: t('quality.cases.menu.duplicate'),
            onSelect: () => {
              setDialog({
                mode: 'create',
                factsWithheld: c.facts_withheld,
                initial: {
                  question: c.question,
                  kind: c.kind,
                  collection_ids: c.collection_ids,
                  expected_document_ids: c.expected_document_ids,
                  expected_phrases: c.expected_phrases,
                  notes: c.notes,
                  enabled: c.enabled,
                  expected_facts: c.expected_facts,
                  expected_answer_notes: c.expected_answer_notes,
                },
              });
            },
          },
          {
            id: 'toggle',
            label: t(c.enabled ? 'quality.cases.menu.disable' : 'quality.cases.menu.enable'),
            onSelect: () => toggle.mutate(c),
          },
        ]
      : []),
    {
      id: 'copy',
      label: t('quality.cases.menu.copyQuestion'),
      separated: canManage,
      onSelect: () => {
        void navigator.clipboard
          ?.writeText(c.question)
          .then(() => toast.show(t('quality.cases.menu.copied')));
      },
    },
    ...(canManage
      ? [
          {
            id: 'remove',
            label: t('quality.cases.menu.remove'),
            separated: true,
            danger: true,
            onSelect: () => setRemoving(c),
          },
        ]
      : []),
  ];

  return (
    <div className={styles.stack}>
      <div className={styles.toolbar}>
        {canManage ? (
          <Button variant="primary" onClick={() => setDialog({ mode: 'create' })}>
            {t('quality.cases.new')}
          </Button>
        ) : null}
        <span className={styles.toolbarSpacer} />
        {canManage ? (
          <>
            <input
              ref={fileRef}
              type="file"
              accept=".yaml,.yml,application/yaml,text/yaml"
              className={styles.fileInput}
              aria-label={t('quality.cases.importLabel')}
              tabIndex={-1}
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = '';
                if (file) importer.mutate(file);
              }}
            />
            <Button loading={importer.isPending} onClick={() => fileRef.current?.click()}>
              {t('quality.cases.import')}
            </Button>
          </>
        ) : null}
        <Button loading={exporter.isPending} onClick={() => exporter.mutate()}>
          {t('quality.cases.export')}
        </Button>
      </div>

      {cases.isError ? (
        <div role="alert" className={styles.notice}>
          <p>{qualityErrorText(cases.error)}</p>
          <Button onClick={() => void cases.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : cases.isPending ? (
        <RouteProgress section={t('quality.evaluation.cases')} />
      ) : (
        <DataTable
          caption={t('quality.cases.tableCaption')}
          columns={columns}
          rows={cases.data}
          getRowKey={(c) => c.id}
          empty={t('quality.cases.empty')}
          getRowProps={(c) => {
            const bound = menu.bind(c);
            return {
              ...bound,
              tabIndex: 0,
              onKeyDown: (event) => {
                bound.onKeyDown(event);
                if (canManage && event.key === 'Enter' && event.target === event.currentTarget) {
                  edit(c);
                }
              },
            };
          }}
        />
      )}

      <ContextMenu menu={menu} items={items} label={t('quality.cases.menu.label')} />
      <CaseDialog target={dialog} onClose={() => setDialog(null)} />
      {removing ? (
        <ConfirmDialog
          title={t('quality.cases.remove.title')}
          confirmLabel={t('quality.cases.remove.confirm')}
          danger
          errorMessage={qualityErrorText}
          onClose={() => setRemoving(null)}
          onConfirm={async () => {
            await evaluationApi.removeCase(removing.id);
            await refresh();
          }}
        >
          <p>{t('quality.cases.remove.body', { question: removing.question })}</p>
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
