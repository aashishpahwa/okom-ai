/**
 * The last line of defence.
 *
 * Without one of these, a single undefined property in one panel unmounts the entire app
 * and leaves a white page with no explanation and no way back — the worst failure mode a
 * product can have, because the user cannot even tell you what they were doing. This keeps
 * the shell alive, says what happened, and offers the two things that actually help.
 */
import { Component, type ErrorInfo, type ReactNode } from 'react';
import { RefreshCw, TriangleAlert } from 'lucide-react';

type Props = { children: ReactNode; /** Resets the boundary when this changes, e.g. the route. */ resetKey?: string };
type State = { error: Error | null };

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    // Kept in the console rather than swallowed: this is the only record of the crash
    // until there is real error reporting wired up.
    console.error('Unhandled UI error', error, info.componentStack);
  }

  componentDidUpdate(previous: Props): void {
    // Navigating away from a broken screen should not keep showing the broken screen.
    if (this.state.error && previous.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;

    return (
      <div className="flex min-h-[60vh] items-center justify-center p-6">
        <div className="card max-w-md p-6 text-center">
          <div
            className="mx-auto mb-3 flex h-10 w-10 items-center justify-center rounded-full"
            style={{ background: 'var(--critical-soft)', color: 'var(--critical)' }}
          >
            <TriangleAlert size={18} />
          </div>
          <h1 className="text-sm font-semibold text-ink">This screen hit an error</h1>
          <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">
            Nothing you did caused it and nothing was lost. Reloading usually clears it.
          </p>
          <pre className="mt-3 max-h-32 overflow-auto rounded-lg bg-surface-sunken p-2.5 text-left font-mono text-2xs text-ink-subtle">
            {error.message}
          </pre>
          <div className="mt-4 flex justify-center gap-2">
            <button className="btn-secondary h-9 px-3.5" onClick={() => this.setState({ error: null })}>
              Try again
            </button>
            <button className="btn-primary h-9 px-3.5" onClick={() => window.location.reload()}>
              <RefreshCw size={14} /> Reload
            </button>
          </div>
        </div>
      </div>
    );
  }
}
