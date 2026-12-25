'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { loadSnapshotParts, supportedBrowseIndex } from '@/lib/snapshot-loader';
import {
  extractJobSearchMeta,
  JobSearchIndexEngine,
  SEARCH_WORKER_SOURCE,
} from '@/lib/search-engine';
import { isExpired, type Job, type Snapshot } from '@/lib/jobs';

export interface SearchLoadProgress {
  loaded: number;
  total: number;
  cached: number;
}

export interface UseJobSearchResult {
  searchPending: boolean;
  searchError: string;
  searchProgress: SearchLoadProgress | null;
  matchedQueryIds: ReadonlySet<string> | null;
  retrySearch: () => void;
  resetSearch: () => void;
}

export function useJobSearch(
  data: Snapshot | null,
  allJobs: Job[],
  query: string,
  isCurrentData: (candidate: Snapshot | null) => boolean,
  showExpired = false,
): UseJobSearchResult {
  const [readyKey, setReadyKey] = useState<string | null>(null);
  const [searchError, setSearchError] = useState('');
  const [searchProgress, setSearchProgress] = useState<SearchLoadProgress | null>(null);
  const [searchAttempt, setSearchAttempt] = useState(0);
  const [fullScopeBaseKey, setFullScopeBaseKey] = useState<string | null>(null);
  const [matchedState, setMatchedState] = useState<{
    key: string;
    query: string;
    ids: Set<string>;
  } | null>(null);

  const workerRef = useRef<Worker | null>(null);
  const workerUrlRef = useRef<string | null>(null);
  const fallbackEngineRef = useRef<{ key: string; engine: JobSearchIndexEngine } | null>(null);
  const initReqRef = useRef(0);
  const queryReqRef = useRef(0);
  const bypassCacheRef = useRef(false);
  const staleRecoveryRef = useRef<{ key: string; count: number }>({ key: '', count: 0 });
  const previousQueryRef = useRef('');

  const trimmedQuery = query.trim();
  const needsSearch = Boolean(trimmedQuery && data?.search_url);

  const { allSearchPaths, activeSearchPaths, hasActiveSplit } = useMemo(() => {
    if (!data?.search_url) {
      return { allSearchPaths: null, activeSearchPaths: null, hasActiveSplit: false };
    }
    const browse = supportedBrowseIndex(data);
    const full = browse
      ? browse.search_shards
      : [data.search_url, ...(data.search_shards ?? [])];
    const hasSplit = Boolean(
      browse &&
      Array.isArray(browse.active_search_shards) &&
      browse.active_search_shards.length < full.length,
    );
    return {
      allSearchPaths: full,
      activeSearchPaths: hasSplit ? browse!.active_search_shards! : full,
      hasActiveSplit: hasSplit,
    };
  }, [data]);

  const snapshotBaseKey =
    data && allSearchPaths
      ? `${data.generated_at}|${allJobs.length}|${allSearchPaths.join(',')}`
      : null;

  const useActiveOnly = Boolean(
    hasActiveSplit &&
    !showExpired &&
    snapshotBaseKey &&
    fullScopeBaseKey !== snapshotBaseKey,
  );

  const searchPaths = useActiveOnly ? activeSearchPaths : allSearchPaths;
  const datasetKey =
    data && snapshotBaseKey && searchPaths
      ? `${snapshotBaseKey}|${useActiveOnly ? 'active' : 'all'}`
      : null;

  const isIndexReady = Boolean(datasetKey && readyKey === datasetKey);

  // Clean up worker on unmount
  useEffect(() => {
    return () => {
      workerRef.current?.terminate();
      workerRef.current = null;
      if (workerUrlRef.current) {
        URL.revokeObjectURL(workerUrlRef.current);
        workerUrlRef.current = null;
      }
    };
  }, []);

  const ensureWorker = useCallback((): Worker | null => {
    if (workerRef.current) return workerRef.current;
    if (typeof Worker === 'undefined' || typeof Blob === 'undefined' || typeof URL === 'undefined') {
      return null;
    }
    try {
      const blob = new Blob([SEARCH_WORKER_SOURCE], { type: 'application/javascript' });
      const url = URL.createObjectURL(blob);
      const worker = new Worker(url);
      workerRef.current = worker;
      workerUrlRef.current = url;
      return worker;
    } catch {
      return null;
    }
  }, []);

  // Load full-text search shards off the main thread on first non-empty query
  useEffect(() => {
    if (!needsSearch || !data || !searchPaths || !allSearchPaths || !snapshotBaseKey || !datasetKey || readyKey === datasetKey) {
      return;
    }
    let cancelled = false;
    let cleanupWorkerListeners: (() => void) | null = null;
    const reqId = ++initReqRef.current;
    const controller = new AbortController();

    const timer = setTimeout(() => {
      if (cancelled) return;
      setSearchError('');
      setSearchProgress(
        searchPaths.length > 0 ? { loaded: 0, total: searchPaths.length, cached: 0 } : null,
      );
      const meta = allJobs.map(extractJobSearchMeta);
      const nowMs = Date.now();
      const requiredIds = useActiveOnly
        ? data.jobs.filter((j) => !isExpired(j, nowMs)).map((j) => j.id)
        : data.jobs.map((j) => j.id);
      const bypassCache = bypassCacheRef.current;
      bypassCacheRef.current = false;
      const worker = ensureWorker();

      if (worker) {
        const detach = () => {
          worker.removeEventListener('message', onMessage);
          worker.removeEventListener('error', onError);
          cleanupWorkerListeners = null;
        };
        const onMessage = (event: MessageEvent) => {
          const msg = event.data;
          if (!msg || msg.reqId !== reqId || cancelled) return;
          if (msg.type === 'progress' && msg.key === datasetKey) {
            if (isCurrentData(data)) {
              setSearchProgress({
                loaded: Number(msg.loaded) || 0,
                total: Number(msg.total) || searchPaths.length,
                cached: Number(msg.cached) || 0,
              });
            }
          } else if (msg.type === 'ready' && msg.key === datasetKey) {
            detach();
            if (isCurrentData(data)) {
              if (staleRecoveryRef.current.key !== datasetKey) {
                staleRecoveryRef.current = { key: datasetKey, count: 0 };
              }
              setSearchProgress(null);
              if (!useActiveOnly) {
                setFullScopeBaseKey(snapshotBaseKey);
              }
              setReadyKey(datasetKey);
            }
          } else if (msg.type === 'error') {
            detach();
            if (isCurrentData(data)) {
              // Clock-skew safety net: if active-only shards missed an entry that looks active
              // under the visitor's local clock, silently widen to all search shards.
              if (msg.code === 'incomplete' && useActiveOnly && allSearchPaths.length > searchPaths.length) {
                setFullScopeBaseKey(snapshotBaseKey);
                return;
              }
              setSearchProgress(null);
              setSearchError(msg.message || '全文索引读取失败');
            }
          }
        };
        const onError = () => {
          detach();
          if (!cancelled && isCurrentData(data)) {
            setSearchProgress(null);
            setSearchError('全文索引读取失败，请刷新重试。');
          }
        };
        cleanupWorkerListeners = detach;
        worker.addEventListener('message', onMessage);
        worker.addEventListener('error', onError);
        worker.postMessage({
          type: 'init',
          reqId,
          key: datasetKey,
          baseKey: snapshotBaseKey,
          origin: window.location.origin,
          paths: searchPaths,
          keepPaths: allSearchPaths,
          meta,
          requiredIds,
          bypassCache,
        });
        return;
      }

      // Main-thread fallback (SSR / restricted environments without Worker support)
      void loadSnapshotParts<{ jobs: Record<string, string> }>(
        searchPaths,
        'search',
        controller.signal,
        (_batch, loadedParts, totalParts) => {
          if (!cancelled && isCurrentData(data)) {
            setSearchProgress({ loaded: loadedParts, total: totalParts, cached: 0 });
          }
        },
      )
        .then((parts) => {
          if (cancelled || !isCurrentData(data)) return;
          if (parts.some((part) => !part.jobs || Array.isArray(part.jobs) || typeof part.jobs !== 'object')) {
            throw Error('全文索引格式异常。');
          }
          const jobs = Object.assign({}, ...parts.map((part) => part.jobs)) as Record<string, string>;
          if (requiredIds.some((id) => typeof jobs[id] !== 'string')) {
            if (useActiveOnly && allSearchPaths.length > searchPaths.length) {
              setFullScopeBaseKey(snapshotBaseKey);
              return;
            }
            throw Error('全文索引不完整，请点击刷新重试。');
          }
          fallbackEngineRef.current = {
            key: datasetKey,
            engine: new JobSearchIndexEngine(meta, jobs),
          };
          setSearchProgress(null);
          if (!useActiveOnly) {
            setFullScopeBaseKey(snapshotBaseKey);
          }
          setReadyKey(datasetKey);
        })
        .catch((e) => {
          if (!cancelled && !controller.signal.aborted && isCurrentData(data)) {
            setSearchProgress(null);
            setSearchError(e instanceof Error ? e.message : '全文索引读取失败');
          }
        });
    }, 0);

    return () => {
      cancelled = true;
      clearTimeout(timer);
      controller.abort();
      cleanupWorkerListeners?.();
    };
  }, [
    needsSearch,
    data,
    allJobs,
    searchPaths,
    allSearchPaths,
    snapshotBaseKey,
    useActiveOnly,
    datasetKey,
    readyKey,
    searchAttempt,
    ensureWorker,
    isCurrentData,
  ]);

  // Execute query inside the Worker whenever trimmedQuery changes and index is ready
  useEffect(() => {
    if (!needsSearch || !isIndexReady || !datasetKey) return;
    if (matchedState && matchedState.key === datasetKey && matchedState.query === trimmedQuery) {
      return;
    }

    const worker = workerRef.current;
    if (worker) {
      let cancelled = false;
      const reqId = ++queryReqRef.current;
      const onMessage = (event: MessageEvent) => {
        const msg = event.data;
        if (!msg || msg.reqId !== reqId || cancelled) return;
        if (msg.type === 'result' && msg.key === datasetKey) {
          worker.removeEventListener('message', onMessage);
          staleRecoveryRef.current = { key: datasetKey, count: 0 };
          setMatchedState({
            key: datasetKey,
            query: trimmedQuery,
            ids: new Set<string>(msg.matchedIds as string[]),
          });
        } else if (msg.type === 'stale' && msg.key === datasetKey) {
          worker.removeEventListener('message', onMessage);
          const attempts =
            staleRecoveryRef.current.key === datasetKey ? staleRecoveryRef.current.count : 0;
          if (attempts < 1) {
            staleRecoveryRef.current = { key: datasetKey, count: attempts + 1 };
            bypassCacheRef.current = true;
            setReadyKey(null);
            setMatchedState(null);
            setSearchAttempt((value) => value + 1);
          } else {
            setSearchError('全文索引状态已过期，请点击刷新重试。');
          }
        }
      };
      worker.addEventListener('message', onMessage);
      worker.postMessage({
        type: 'query',
        reqId,
        key: datasetKey,
        query: trimmedQuery,
      });
      return () => {
        cancelled = true;
        worker.removeEventListener('message', onMessage);
      };
    }

    if (fallbackEngineRef.current?.key === datasetKey) {
      const ids = fallbackEngineRef.current.engine.search(trimmedQuery);
      setMatchedState({ key: datasetKey, query: trimmedQuery, ids });
    }
  }, [needsSearch, isIndexReady, datasetKey, trimmedQuery, matchedState]);

  // Retry failed fetch on new non-empty word
  useEffect(() => {
    const previous = previousQueryRef.current;
    previousQueryRef.current = trimmedQuery;
    if (trimmedQuery !== previous && searchError) {
      setSearchError('');
      if (previous && trimmedQuery) setSearchAttempt((attempt) => attempt + 1);
    }
  }, [trimmedQuery, searchError]);

  const retrySearch = useCallback(() => {
    bypassCacheRef.current = true;
    setSearchError('');
    setSearchProgress(null);
    setReadyKey(null);
    setMatchedState(null);
    staleRecoveryRef.current = { key: '', count: 0 };
    setSearchAttempt((attempt) => attempt + 1);
  }, []);

  const resetSearch = useCallback(() => {
    bypassCacheRef.current = false;
    setReadyKey(null);
    setSearchError('');
    setSearchProgress(null);
    setFullScopeBaseKey(null);
    setMatchedState(null);
    staleRecoveryRef.current = { key: '', count: 0 };
    fallbackEngineRef.current = null;
  }, []);

  const hasCurrentMatch = Boolean(
    needsSearch &&
      isIndexReady &&
      datasetKey &&
      matchedState &&
      matchedState.key === datasetKey &&
      matchedState.query === trimmedQuery,
  );

  const searchPending = needsSearch && !searchError && (!isIndexReady || !hasCurrentMatch);

  return {
    searchPending,
    searchError,
    searchProgress: searchPending ? searchProgress : null,
    matchedQueryIds: hasCurrentMatch ? matchedState!.ids : null,
    retrySearch,
    resetSearch,
  };
}
