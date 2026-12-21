import { Component, type ErrorInfo, type ReactNode } from 'react';
import { Button } from '../../components';
import { t } from '../../i18n';

interface Props {
  children: ReactNode;
  /** Name of the panel, for the message. */
  name: string;
}

/** Keeps a failure of one panel from taking down the whole page. */
export class PanelBoundary extends Component<Props, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  override componentDidCatch(_error: Error, _info: ErrorInfo) {
    // Nothing is logged: the content may be private.
  }

  override render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div role="alert">
        <p>{t('sessions.panelFailed', { name: this.props.name })}</p>
        <Button onClick={() => this.setState({ failed: false })}>{t('common.retry')}</Button>
      </div>
    );
  }
}
