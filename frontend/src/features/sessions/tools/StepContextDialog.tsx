import { useQuery } from '@tanstack/react-query';
import { isApiError } from '../../../api/errors';
import { queryKeys } from '../../../api/keys';
import { toolsApi, type StepContext } from '../../../api/tools';
import type { Uuid } from '../../../api/types';
import { Button, Dialog, Skeleton } from '../../../components';
import { t } from '../../../i18n';
import { ContextDetails } from '../ContextView';
import { apiErrorText } from '../errors';
import { formatArguments, toolLabel } from './labels';
import styles from './tools.module.css';

export interface StepRef {
  sessionId: Uuid;
  messageId: Uuid;
  step: number;
}

/** Exactly what was sent to the model for one step of an answer. */
export function StepContextDialog({
  target,
  onClose,
}: {
  target: StepRef | null;
  onClose: () => void;
}) {
  return (
    <Dialog
      open={target !== null}
      onClose={onClose}
      variant="wide"
      title={t('tools.stepContext.title', { number: target?.step ?? '' })}
    >
      {/* The dialog is a portal: its right clicks must not open the menu of the answer. */}
      <div onContextMenu={(event) => event.stopPropagation()}>
        {target ? <Body {...target} /> : null}
      </div>
    </Dialog>
  );
}

function Body({ sessionId, messageId, step }: StepRef) {
  const query = useQuery({
    queryKey: queryKeys.stepContext(sessionId, messageId, step),
    queryFn: ({ signal }) => toolsApi.stepContext(sessionId, messageId, step, { signal }),
    retry: false,
  });
  if (query.isPending) {
    return (
      <div aria-busy="true">
        <Skeleton />
      </div>
    );
  }
  if (query.isError) {
    const notYet =
      isApiError(query.error) &&
      query.error.status === 404 &&
      query.error.code !== 'step_not_found';
    return (
      <div role="alert">
        <p>{notYet ? t('tools.stepContext.notYet') : apiErrorText(query.error)}</p>
        <Button onClick={() => void query.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }
  return <Details data={query.data} />;
}

/** Tool declarations and results are untrusted text: shown as text only. */
function Details({ data }: { data: StepContext }) {
  return (
    <div className={styles.stack}>
      {data.tool_choice === 'none' ? <p>{t('tools.stepContext.closing')}</p> : null}
      {data.tools.length > 0 ? (
        <details>
          <summary>{t('tools.stepContext.tools')}</summary>
          <ul className={styles.plain}>
            {data.tools.map((tool) => (
              <li key={tool.name}>
                <strong className={styles.mono}>{tool.name}</strong> {tool.description}
                <pre className={styles.pre}>{JSON.stringify(tool.parameters, null, 2)}</pre>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      <ContextDetails context={data.context} />
      {data.appended.length > 0 ? (
        <section aria-label={t('tools.stepContext.appended')}>
          <h3>{t('tools.stepContext.appended')}</h3>
          {data.appended.map((part) => (
            <div key={part.step}>
              <h4>{t('tools.steps.number', { number: part.step })}</h4>
              {part.text ? <pre className={styles.pre}>{part.text}</pre> : null}
              {part.calls.map((call) => (
                <div key={call.id}>
                  <p>{toolLabel(call.tool, call.title)}</p>
                  {call.withheld ? (
                    <p className={styles.withheld}>{t('tools.steps.withheld')}</p>
                  ) : (
                    <pre className={styles.pre}>{formatArguments(call.arguments)}</pre>
                  )}
                </div>
              ))}
              {part.results.map((result) =>
                result.withheld ? (
                  <p key={result.call_id} className={styles.withheld}>
                    {t('tools.steps.withheld')}
                  </p>
                ) : (
                  <pre key={result.call_id} className={styles.pre}>
                    {result.content}
                  </pre>
                ),
              )}
              {part.notice ? (
                <p>
                  {t('tools.stepContext.notice')}: {part.notice}
                </p>
              ) : null}
            </div>
          ))}
        </section>
      ) : null}
    </div>
  );
}
