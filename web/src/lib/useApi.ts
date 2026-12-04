/**
 * Data fetching for screens.
 *
 * Every page in this app had written the same twenty lines by hand: a loading flag, an
 * error string, a `cancelled` boolean to avoid setting state after unmount, and a manual
 * refetch. Doing it once here removes that boilerplate and, more usefully, makes the
 * behaviour uniform — a stale response can never overwrite a fresh one, which the
 * hand-rolled versions got right only some of the time.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError } from './api';

export type Query<T> = {
  data: T | null;
  loading: boolean;
  error: string | null;
  /** True only for the first load, so a refresh does not blank a populated screen. */
  initial: boolean;
  refetch: () => Promise<T | null>;
  setData: (updater: T | ((current: T | null) => T | null)) => void;
};

// What browsers say when a fetch never reached a server: Chrome, Firefox, Safari.
const NETWORK_FAILURES = /failed to fetch|networkerror|load failed|network request failed/i;

export const UNREACHABLE_MESSAGE =
  'Could not reach Okom. Check your connection, or an extension that blocks requests, and try again.';

export function errorMessage(err: unknown, fallback = 'Something went wrong'): string {
  if (err instanceof ApiError) return err.message;
  // A TypeError from fetch is the browser's "the request never left", which reads as a
  // bug ("Failed to fetch") when it is a connection or a blocker. Say what to check.
  if (err instanceof TypeError && NETWORK_FAILURES.test(err.message)) return UNREACHABLE_MESSAGE;
  if (err instanceof Error) return err.message;
  return fallback;
}

/**
 * Run `fetcher` on mount and whenever `deps` change.
 *
 * `enabled: false` defers the call — used where an id is not known yet, so the hook can
 * still be called unconditionally at the top of a component.
 */
export function useQuery<T>(
  fetcher: () => Promise<T>,
  deps: unknown[],
  options: { enabled?: boolean; fallback?: string } = {},
): Query<T> {
  const { enabled = true, fallback } = options;

  const [data, setDataState] = useState<T | null>(null);
  const [loading, setLoading] = useState(enabled);
  const [initial, setInitial] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Only the most recent request may write state. Without this, a slow first request can
  // land after a fast second one and replace correct data with stale data.
  const requestId = useRef(0);
  const mounted = useRef(true);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const run = useCallback(async (): Promise<T | null> => {
    if (!enabled) return null;
    const id = ++requestId.current;
    setLoading(true);
    setError(null);
    try {
      const result = await fetcherRef.current();
      if (!mounted.current || id !== requestId.current) return result;
      setDataState(result);
      return result;
    } catch (err) {
      if (mounted.current && id === requestId.current) setError(errorMessage(err, fallback));
      return null;
    } finally {
      if (mounted.current && id === requestId.current) {
        setLoading(false);
        setInitial(false);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, fallback]);

  useEffect(() => {
    void run();
    // The caller states the data dependencies; `enabled` is added because a query that
    // was deferred must fire the moment it becomes possible -- otherwise a hook gated on
    // an id that arrives later never runs at all.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, enabled]);

  const setData = useCallback((updater: T | ((current: T | null) => T | null)) => {
    setDataState((current) =>
      typeof updater === 'function' ? (updater as (c: T | null) => T | null)(current) : updater,
    );
  }, []);

  return { data, loading, error, initial, refetch: run, setData };
}

/**
 * Re-run something on an interval, but only while `active`.
 *
 * Polling that never stops is the reason a background tab burns a laptop battery; this
 * also skips a tick while the document is hidden, so a tab left open overnight makes no
 * requests until someone looks at it again.
 */
export function usePoll(callback: () => void, intervalMs: number, active: boolean): void {
  const saved = useRef(callback);
  saved.current = callback;

  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') saved.current();
    }, intervalMs);
    return () => clearInterval(timer);
  }, [active, intervalMs]);
}

/** State that survives a reload, for view preferences like sort order or a collapsed nav. */
export function usePersistentState<T>(key: string, initial: T): [T, (value: T) => void] {
  const [value, setValue] = useState<T>(() => {
    try {
      const stored = localStorage.getItem(key);
      return stored === null ? initial : (JSON.parse(stored) as T);
    } catch {
      return initial;
    }
  });

  const set = useCallback(
    (next: T) => {
      setValue(next);
      try {
        localStorage.setItem(key, JSON.stringify(next));
      } catch {
        /* private mode, quota, or a disabled store — the preference is not worth failing over */
      }
    },
    [key],
  );

  return [value, set];
}

/** Debounce a fast-changing value, so a search box does not fire a request per keystroke. */
export function useDebounced<T>(value: T, delayMs = 300): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}
