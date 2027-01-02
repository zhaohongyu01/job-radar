'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { loadReputationFile, shouldRefreshReputationRemote, shouldTryStaticReputationEntity } from '@/lib/reputation-loader';
import { mergeReputationIndexes } from '@/lib/reputation';
import type { ReputationEntity, ReputationIndex } from '@/lib/reputation';

export function useReputation() {
  const [enabled, setEnabled] = useState(false);
  const [now, setNow] = useState(Date.now);
  const [index, setIndex] = useState<ReputationIndex | null>(null), [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0), [loading, setLoading] = useState(false);
  const current = useRef<ReputationIndex | null>(null);
  const staticFiles = useRef(new Set<string>());
  const cache = useRef(new Map<string, Promise<ReputationEntity>>());
  const enable = useCallback(() => setEnabled(true), []);
  const retry = useCallback(() => { setEnabled(true); setAttempt(value => value + 1); }, []);
  useEffect(() => {
    if (!enabled) return;
    const timer = setInterval(() => setNow(Date.now()), 60000);
    return () => clearInterval(timer);
  }, [enabled]);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const forceRemote = attempt > 0;
    const accept = (candidate: ReputationIndex) => {
      if (controller.signal.aborted) return;
      const merged = mergeReputationIndexes(current.current, candidate);
      current.current = merged; setIndex(merged); setError('');
    };
    const timer = setTimeout(() => {
      setLoading(true);
      void (async () => {
        let staticIndex: ReputationIndex | null = null;
        try {
          staticIndex = await loadReputationFile('index.json', false, controller.signal) as ReputationIndex;
          staticFiles.current = new Set(staticIndex.entities.map(item => item.file));
          accept(staticIndex);
        } catch {
          staticIndex = null;
          staticFiles.current = new Set();
        }
        if (controller.signal.aborted) return;

        // Static-first: only hit the Worker API when static failed, is older than 6h,
        // or the user explicitly triggered a manual refresh (so independent reputation
        // branch updates still surface without waking the Worker on every fresh page load).
        if (!shouldRefreshReputationRemote(staticIndex, Date.now(), forceRemote)) {
          setLoading(false);
          return;
        }

        if (staticIndex) setLoading(false);
        try {
          const remoteIndex = await loadReputationFile('index.json', true, controller.signal) as ReputationIndex;
          accept(remoteIndex);
        } catch {
          if (!controller.signal.aborted && !staticIndex) {
            setError(current.current ? '暂时无法更新口碑，已保留上次资料。' : '口碑暂时无法读取，岗位仍可正常浏览。');
          }
        } finally {
          if (!controller.signal.aborted) setLoading(false);
        }
      })();
    }, 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [enabled, attempt]);
  const details = useCallback(async (file: string): Promise<ReputationEntity> => {
    if (!cache.current.has(file)) {
      // Content-addressed files are immutable: try static CDN only when the
      // static index actually contains this hash, avoiding noisy 404 probes for
      // entities published on the independent reputation branch.
      const pending = (
        shouldTryStaticReputationEntity(file, staticFiles.current)
          ? loadReputationFile(file, false).catch(() => loadReputationFile(file, true))
          : loadReputationFile(file, true)
      ).then(value => value as ReputationEntity);
      cache.current.set(file, pending);
      void pending.catch(() => cache.current.delete(file));
    }
    return cache.current.get(file)!;
  }, []);
  return { index, error, loading, enable, retry, details, now };
}
