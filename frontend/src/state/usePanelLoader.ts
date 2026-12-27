import { useCallback, useEffect, useRef, useState } from 'react';

import { RequestError, SessionClosed } from '../lib/errors';
import type { ConsoleController } from './useConsoleState';

export interface PanelLoaderOptions {
  active: boolean;
  handlerKey: string;
  load: () => Promise<void>;
  refreshMessage: string;
  fallbackError: string;
}

export function usePanelLoader(ctrl: ConsoleController, options: PanelLoaderOptions) {
  const { active, handlerKey, load, refreshMessage, fallbackError } = options;
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const mountedRef = useRef(true);
  const inFlightRef = useRef(false);
  const attemptedWhileActiveRef = useRef(false);
  const epochRef = useRef(ctrl.resetEpoch);
  const loadRef = useRef(load);
  const fallbackRef = useRef(fallbackError);
  loadRef.current = load;
  fallbackRef.current = fallbackError;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const runLoad = useCallback(async (rethrow = false) => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    const startedEpoch = epochRef.current;
    if (mountedRef.current) {
      setLoading(true);
      setError('');
    }
    try {
      await loadRef.current();
      if (mountedRef.current && epochRef.current === startedEpoch) {
        setLoaded(true);
      }
    } catch (err) {
      if (err instanceof SessionClosed) return;
      if (mountedRef.current && epochRef.current === startedEpoch) {
        setError(err instanceof RequestError ? err.message : fallbackRef.current);
      }
      if (rethrow) throw err;
    } finally {
      inFlightRef.current = false;
      if (mountedRef.current && epochRef.current === startedEpoch) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (epochRef.current !== ctrl.resetEpoch) {
      epochRef.current = ctrl.resetEpoch;
      inFlightRef.current = false;
      attemptedWhileActiveRef.current = false;
      setLoaded(false);
      setLoading(false);
      setError('');
    }
  }, [ctrl.resetEpoch]);

  useEffect(() => {
    if (!active) {
      attemptedWhileActiveRef.current = false;
      return;
    }
    if (!loaded && !inFlightRef.current && !attemptedWhileActiveRef.current) {
      attemptedWhileActiveRef.current = true;
      void runLoad();
    }
  }, [active, loaded, runLoad]);

  useEffect(() => {
    ctrl.registerRefreshHandler(handlerKey, async () => {
      attemptedWhileActiveRef.current = true;
      await runLoad(true);
      return refreshMessage;
    });
    return () => ctrl.registerRefreshHandler(handlerKey, null);
  }, [ctrl, handlerKey, refreshMessage, runLoad]);

  const reload = useCallback(() => {
    attemptedWhileActiveRef.current = true;
    void runLoad();
  }, [runLoad]);

  return { loaded, loading, error, setError, reload };
}
