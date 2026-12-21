import type { SVGProps } from 'react';
import type { ContextMenuHandlers } from '../../components';
import { t } from '../../i18n';
import type { ModuleId } from '../shell/useSystemStatus';
import { clip, formatClock, LEVEL_CLASS, type BoardModel, type ModuleView } from './board';
import styles from './Drawing.module.css';
import { StateAlternative } from './StateAlternative';

interface Props {
  model: BoardModel;
  /** Handlers of the context menu for one module panel (mouse only: the card is the keyboard path). */
  bindModule?: (id: ModuleId) => ContextMenuHandlers;
}

const cx = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(' ');

const asSvg = (handlers: ContextMenuHandlers | undefined) =>
  (handlers ?? {}) as unknown as SVGProps<SVGGElement>;

/** Words longer than this get a smaller size so they stay inside their panel. */
const wordSize = (word: string, normal: number, small: number) =>
  word.length > 9 ? small : normal;

const PANEL_PATH: Readonly<Record<ModuleId, string>> = {
  balthasar: 'M362 40H638V262L588 314H412L362 262Z',
  casper: 'M72 336H312L412 404V566H72Z',
  melchior: 'M928 336H688L588 404V566H928Z',
};

function Panel({
  module,
  bind,
  children,
}: {
  module: ModuleView;
  bind: Props['bindModule'];
  children: React.ReactNode;
}) {
  const klass = LEVEL_CLASS[module.level];
  return (
    <g className={styles.target} data-module={module.id} {...asSvg(bind?.(module.id))}>
      <path
        d={PANEL_PATH[module.id]}
        className={cx(styles[klass], styles.themeStroke)}
        strokeWidth={2}
      />
      <g className={module.level === 'unknown' ? styles.onPanelUnknown : styles.onPanel}>
        {children}
      </g>
    </g>
  );
}

/** Variante A: the board of the Stato page, drawn from the live status. */
export function DeliberationBoard({ model, bindModule }: Props) {
  const mod = (id: ModuleId) => model.modules.find((m) => m.id === id) as ModuleView;
  const balthasar = mod('balthasar');
  const casper = mod('casper');
  const melchior = mod('melchior');
  const stampWord = t(`statusLevel.${model.verdict.level}`);
  const label =
    model.state === 'ready'
      ? t('status.board.label', {
          verdict: model.verdict.title.toLowerCase(),
          count: model.verdict.operational,
        })
      : t('status.board.labelUnknown');
  const readout: string[] = [];
  if (model.version) readout.push(`${t('status.board.readVersion')}:${model.version}`);
  readout.push(
    model.state === 'loading'
      ? t('app.loading')
      : model.state === 'error'
        ? t('status.board.unavailable')
        : `${t('status.board.readCheck')}:${formatClock(model.checkedAt)}`,
  );
  readout.push(`${t('status.board.readEvery')}:${t('status.board.readEveryValue')}`);

  return (
    <figure className={styles.figure}>
      <svg viewBox="0 0 1000 600" role="img" aria-label={label} className={styles.svg}>
        <rect width="1000" height="600" fill="#000" />
        <g className={styles.teal} strokeWidth={2}>
          <path d="M56 58H330M56 64H330M56 132H330M56 138H330" />
          <path d="M670 58H944M670 64H944M670 132H944M670 138H944" />
        </g>
        <text
          x="60"
          y="112"
          className={cx(styles.se, styles.themeText)}
          fontSize="38"
          letterSpacing="3"
        >
          {t('status.board.heading')}
        </text>
        <text
          x="940"
          y="112"
          textAnchor="end"
          className={cx(styles.se, styles.themeText)}
          fontSize="38"
          letterSpacing="3"
        >
          {t('status.board.headingRight')}
        </text>

        <text
          x="62"
          y="176"
          className={cx(styles.sa, styles.themeText)}
          fontSize="22"
          letterSpacing="1"
          fontWeight="500"
        >
          {t('status.board.instance')}
        </text>
        <g className={cx(styles.mo, styles.themeText)} fontSize="13" letterSpacing="1.5">
          {readout.map((line, i) => (
            <text key={line} x="92" y={202 + i * 17}>
              {clip(line, 30)}
            </text>
          ))}
        </g>

        <g transform="translate(722 172)">
          <rect
            width="170"
            height="62"
            fill="none"
            className={styles.themeStroke}
            strokeWidth={2}
          />
          <rect
            x="5"
            y="5"
            width="160"
            height="52"
            fill="none"
            className={styles.themeStroke}
            strokeWidth={1}
          />
          <text
            x="85"
            y="41"
            textAnchor="middle"
            className={cx(styles.se, styles.themeText)}
            fontSize={stampWord.length > 9 ? 14 : 24}
            letterSpacing={stampWord.length > 9 ? 1 : 3}
          >
            {stampWord}
          </text>
        </g>
        {model.verdict.count ? (
          <text
            x="807"
            y="258"
            textAnchor="middle"
            className={cx(styles.mo, styles.themeText)}
            fontSize="12"
            letterSpacing="1.5"
          >
            {model.verdict.count}
          </text>
        ) : null}

        <g className={styles.themeStroke} strokeWidth={7}>
          <path d="M424 318L398 352" />
          <path d="M576 318L602 352" />
          <path d="M412 476H588" />
        </g>

        <Panel module={balthasar} bind={bindModule}>
          <g textAnchor="middle">
            <text
              x="500"
              y="78"
              className={styles.sa}
              fontSize="12"
              fontWeight="600"
              letterSpacing="3"
            >
              {balthasar.role}
            </text>
            <text
              x="500"
              y="150"
              className={styles.sa}
              fontSize="34"
              fontWeight="700"
              letterSpacing="1"
            >
              {balthasar.name}
            </text>
            <text
              x="500"
              y="196"
              className={styles.se}
              fontSize={wordSize(balthasar.word, 26, 20)}
              letterSpacing="3"
            >
              {balthasar.word}
            </text>
            {balthasar.facts.map((fact, i) => (
              <text key={fact} x="500" y={236 + i * 20} className={styles.mo} fontSize="13">
                {clip(fact, 30)}
              </text>
            ))}
          </g>
        </Panel>
        <Panel module={casper} bind={bindModule}>
          <text
            x="100"
            y="372"
            className={styles.sa}
            fontSize="12"
            fontWeight="600"
            letterSpacing="3"
          >
            {casper.role}
          </text>
          <text
            x="100"
            y="452"
            className={styles.sa}
            fontSize="34"
            fontWeight="700"
            letterSpacing="1"
          >
            {casper.name}
          </text>
          <text
            x="100"
            y="494"
            className={styles.se}
            fontSize={wordSize(casper.word, 26, 20)}
            letterSpacing="3"
          >
            {casper.word}
          </text>
          {casper.facts.map((fact, i) => (
            <text key={fact} x="100" y={528 + i * 19} className={styles.mo} fontSize="13">
              {clip(fact, 28)}
            </text>
          ))}
        </Panel>
        <Panel module={melchior} bind={bindModule}>
          <g textAnchor="end">
            <text
              x="900"
              y="372"
              className={styles.sa}
              fontSize="12"
              fontWeight="600"
              letterSpacing="3"
            >
              {melchior.role}
            </text>
            <text
              x="900"
              y="452"
              className={styles.sa}
              fontSize="34"
              fontWeight="700"
              letterSpacing="1"
            >
              {melchior.name}
            </text>
            <text
              x="900"
              y="494"
              className={styles.se}
              fontSize={wordSize(melchior.word, 26, 20)}
              letterSpacing="3"
            >
              {melchior.word}
            </text>
            {melchior.facts.map((fact, i) => (
              <text key={fact} x="900" y={528 + i * 19} className={styles.mo} fontSize="13">
                {clip(fact, 28)}
              </text>
            ))}
          </g>
        </Panel>

        <text
          x="500"
          y="408"
          textAnchor="middle"
          className={cx(styles.se, styles.themeText)}
          fontSize="30"
          letterSpacing="5"
        >
          MAGI
        </text>
      </svg>
      <StateAlternative model={model} />
    </figure>
  );
}
