import type { ContextMenuHandlers } from '../../components';
import { t } from '../../i18n';
import type { ModuleId } from '../shell/useSystemStatus';
import { formatClock, type BoardModel, type ProviderCell } from './board';
import type { CollectionCell } from './ConsoleBoard';
import type { ReadBlock } from './consoleLayout';
import styles from './ConsolePage.module.css';

interface Props {
  model: BoardModel;
  collections: readonly CollectionCell[];
  blocks: readonly ReadBlock[];
  bindModule: (id: ModuleId) => ContextMenuHandlers;
  bindProvider: (cell: ProviderCell) => ContextMenuHandlers;
}

/** The console on a narrow screen: the same facts as a plain vertical list. */
export function ConsoleStack({ model, collections, blocks, bindModule, bindProvider }: Props) {
  return (
    <div className={styles.stack}>
      <section>
        <h2>{model.verdict.title}</h2>
        <p>
          {model.verdict.count} {t('status.board.readCheck')}: {formatClock(model.checkedAt)}
        </p>
        <ul aria-label={t('status.board.altTitle')}>
          {model.modules.map((m) => (
            <li key={m.id} data-module={m.id} data-level={m.level}>
              <button type="button" {...bindModule(m.id)}>
                <strong>{m.name}</strong> ({m.role}): {m.word}
                {[m.reason, ...m.facts, m.uptime].filter(Boolean).map((line) => (
                  <span key={line}>{line}</span>
                ))}
              </button>
            </li>
          ))}
        </ul>
        {model.failures.length === 0 && model.state === 'ready' ? (
          <p>{t('status.console.noAlert')}</p>
        ) : null}
      </section>
      {model.providers.length > 0 ? (
        <section>
          <h2>{t('status.console.providers')}</h2>
          <ul>
            {model.providers.map((p) => (
              <li key={p.id} data-provider={p.id} data-level={p.level}>
                <button type="button" {...bindProvider(p)}>
                  <strong>{p.name}</strong>: {p.word}
                </button>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <section>
        <h2>{t('status.console.indicators')}</h2>
        <ol aria-label={t('status.console.indicators')}>
          {model.indicators.map((row, i) => (
            <li key={row.id} data-indicator={row.id} data-level={row.level}>
              {String(i + 1).padStart(2, '0')} {row.label}: {row.word}
            </li>
          ))}
        </ol>
      </section>
      {collections.length > 0 ? (
        <section>
          <h2>{t('status.console.collections')}</h2>
          <ul>
            {collections.map((c) => (
              <li key={c.id} data-collection={c.id}>
                <strong>{c.name}</strong>: {c.detail}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {blocks.map((block) => (
        <section key={block.id}>
          <h2>{block.title}</h2>
          <ul>
            {block.rows.map((row) => (
              <li key={row.id}>
                {row.label}: {row.value}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
