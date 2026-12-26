'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import {
  chinaDayStart,
  countActiveFilters,
  defaultFilters,
  resetFilters as resetJobFilters,
   validatePersonal,
} from '@/lib/jobs';
import type { Filters, Job, Personal } from '@/lib/jobs';
import {
  formatUrlQuery,
  parseUrlState,
  restoreBrowsing,
  restoreCardDensity,
} from '@/lib/browsing';
import type { CardDensity, ViewMode } from '@/lib/browsing';
import { personalViewFilters } from '@/lib/workspace';
import { subscribeStore } from '@/lib/local-store';
import {
  readUnifiedProfile,
  readWorkspaceUnifiedSync,
  recordWorkspaceUnifiedSync,
  shouldApplyUnifiedSync,
  UNIFIED_PROFILE_STORAGE,
  unifiedToJobFiltersSyncPatch,
} from '@/lib/unified-profile';
import { report } from '@/lib/rum';

export const BROWSING_STORAGE = 'job-radar-browsing-v1';
export const CARD_DENSITY_STORAGE = 'job-radar-card-density-v1';
export const STORAGE = 'quancheng-personal-v1';
export const VISIT = 'quancheng-last-visit-v1';
export const PAGE_SIZE_STORAGE = 'job-radar-page-size-v1';
export const PAGE_SIZES = [20, 50, 100];

export interface UseUrlSyncOptions {
  ready: boolean;
  setReady: Dispatch<SetStateAction<boolean>>;
  refresh: () => Promise<void>;
  selectEmployerId: (id: string | null) => void;
  requestedEmployerId: string | null;
  linkedJobId: string | null;
  setLinkedJobId: Dispatch<SetStateAction<string | null>>;
  resetDetailOnPopState: (jobId: string | null) => void;
  setPersonal: Dispatch<SetStateAction<Personal>>;
  onNotice: (message: string) => void;
}

export function useUrlSync({
  ready,
  setReady,
  refresh,
  selectEmployerId,
  requestedEmployerId,
  linkedJobId,
  setLinkedJobId,
  resetDetailOnPopState,
  setPersonal,
  onNotice,
}: UseUrlSyncOptions) {
  const [filters, setFilters] = useState<Filters>(defaultFilters);
  const [since, setSince] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [viewMode, setViewMode] = useState<ViewMode>('cards');
  const [cardDensity, setCardDensity] = useState<CardDensity>('standard');
  const [groupCompanies, setGroupCompanies] = useState(true);
  const [now, setNow] = useState(0);
  const [dayKey, setDayKey] = useState(0);

  const discoveryFilters = useRef<Filters>(defaultFilters);
  const preferencesWarning = useRef(false);
  const searchRef = useRef<HTMLInputElement>(null);
  const [showBackTop, setShowBackTop] = useState(false);
  const [showOnboarding, setShowOnboarding] = useState(false);

  const dismissOnboarding = useCallback(() => {
    setShowOnboarding(false);
    try {
      localStorage.setItem('job-radar-onboarded-v1', '1');
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    const focusSearch = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement;
      if (
        event.key === '/' &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.altKey &&
        !target.closest('input, textarea, [contenteditable="true"], [role="dialog"]')
      ) {
        event.preventDefault();
        searchRef.current?.focus();
      }
    };
    window.addEventListener('keydown', focusSearch);
    return () => window.removeEventListener('keydown', focusSearch);
  }, []);

  useEffect(() => {
    const onScroll = () => {
      const scrolled = window.scrollY > 600;
      setShowBackTop((prev) => (prev === scrolled ? prev : scrolled));
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    onScroll();
    return () => window.removeEventListener('scroll', onScroll);
  }, []);

  // Browser storage is read after hydration; SSR has no access to this device state.
  useEffect(() => {
    const initialRead = setTimeout(() => {
      const searchParams = new URLSearchParams(window.location.search);
      if (searchParams.get('workspace') === 'exams' || searchParams.get('mode') === 'exams') {
        window.location.replace('/exams');
        return;
      }
      void refresh();
      const currentMs = Date.now();
      setNow(currentMs);
      setDayKey(chinaDayStart(currentMs));
      try {
        const storedSize = Number(localStorage.getItem(PAGE_SIZE_STORAGE));
        if (PAGE_SIZES.includes(storedSize)) setPageSize(storedSize);
        setCardDensity(restoreCardDensity(localStorage.getItem(CARD_DENSITY_STORAGE)));
      } catch {
        // A blocked preference store must not prevent browsing or personal-record loading.
      }
      let restored = restoreBrowsing(null);
      let hasStoredBrowsing = false;
      try {
        const rawBrowsing = localStorage.getItem(BROWSING_STORAGE);
        hasStoredBrowsing = Boolean(rawBrowsing);
        restored = restoreBrowsing(JSON.parse(rawBrowsing || 'null'));
      } catch {
        /* A shared link still works when preferences cannot be read. */
      }
      const urlState = parseUrlState(window.location.search);
      selectEmployerId(urlState.employerId || null);
      setLinkedJobId(urlState.jobId || null);
      let initialFilters = urlState.filters
        ? restoreBrowsing({ filters: urlState.filters }).filters
        : restored.filters;
      if (!urlState.filters) {
        const unified = readUnifiedProfile();
        const lastSync = readWorkspaceUnifiedSync('jobs');
        if (shouldApplyUnifiedSync(unified, lastSync)) {
          initialFilters = restoreBrowsing({
            filters: { ...initialFilters, ...unifiedToJobFiltersSyncPatch(unified) },
          }).filters;
          recordWorkspaceUnifiedSync('jobs', unified.updatedAt);
        }
      }
      setFilters(initialFilters);
      if (urlState.page) setPage(urlState.page);
      setViewMode(restored.viewMode);
      setGroupCompanies(urlState.groupCompanies ?? restored.groupCompanies);
      try {
        const records = validatePersonal(JSON.parse(localStorage.getItem(STORAGE) || '{}'));
        setPersonal(records);
        const old = localStorage.getItem(VISIT);
        setSince(old && !Number.isNaN(Date.parse(old)) ? old : null);
        localStorage.setItem(VISIT, new Date().toISOString());
        const hasOnboarded = Boolean(localStorage.getItem('job-radar-onboarded-v1'));
        const hasUrlFilters = Boolean(urlState.filters || urlState.jobId || urlState.employerId);
        if (
          !hasStoredBrowsing &&
          Object.keys(records).length === 0 &&
          !hasUrlFilters &&
          !hasOnboarded
        ) {
          setShowOnboarding(true);
        }
      } catch {
        onNotice('本机记录暂时无法读取；你仍可浏览招聘机会。');
      }
      setReady(true);
    }, 0);
    const timer = setInterval(() => {
      const currentMs = Date.now();
      setNow(currentMs);
      const nextDay = chinaDayStart(currentMs);
      setDayKey((prev) => (prev === nextDay ? prev : nextDay));
    }, 60000);
    return () => {
      clearTimeout(initialRead);
      clearInterval(timer);
    };
  }, [refresh, selectEmployerId, setPersonal, setLinkedJobId, setReady, onNotice]);

  useEffect(() => {
    if (!ready || typeof window === 'undefined') return;
    const newQuery = formatUrlQuery(filters, linkedJobId, requestedEmployerId, page, groupCompanies);
    const currentSearch = window.location.search;
    if (currentSearch !== newQuery) {
      const newUrl = `${window.location.pathname}${newQuery}${window.location.hash}`;
      window.history.replaceState({ ...window.history.state, jobId: linkedJobId }, '', newUrl);
    }
  }, [ready, filters, linkedJobId, requestedEmployerId, page, groupCompanies]);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onPopState = (event: PopStateEvent) => {
      const urlState = parseUrlState(window.location.search);
      selectEmployerId(urlState.employerId || null);
      const nextJobId =
        event.state?.overlay === 'job'
          ? urlState.jobId || event.state.jobId || null
          : urlState.jobId || null;
      resetDetailOnPopState(nextJobId);
      setFilters(
        urlState.filters
          ? restoreBrowsing({ filters: urlState.filters }).filters
          : { ...defaultFilters },
      );
      if (typeof urlState.groupCompanies === 'boolean') {
        setGroupCompanies(urlState.groupCompanies);
      }
      setPage(urlState.page || 1);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, [selectEmployerId, resetDetailOnPopState]);

  useEffect(() => {
    if (!ready) return;
    try {
      localStorage.setItem(
        BROWSING_STORAGE,
        JSON.stringify({ filters, viewMode, groupCompanies }),
      );
      preferencesWarning.current = false;
    } catch {
      if (!preferencesWarning.current) {
        const timer = setTimeout(() => {
          preferencesWarning.current = true;
          onNotice('筛选已生效，但浏览器不允许保存设置，下次打开将恢复默认条件。');
        }, 0);
        return () => clearTimeout(timer);
      }
    }
  }, [ready, filters, viewMode, groupCompanies, onNotice]);

  useEffect(() => {
    if (!ready) return;
    return subscribeStore(UNIFIED_PROFILE_STORAGE, () => {
      const unified = readUnifiedProfile();
      const lastSync = readWorkspaceUnifiedSync('jobs');
      if (!shouldApplyUnifiedSync(unified, lastSync)) return;
      recordWorkspaceUnifiedSync('jobs', unified.updatedAt);
      setFilters((prev) =>
        prev.view === 'all'
          ? restoreBrowsing({ filters: { ...prev, ...unifiedToJobFiltersSyncPatch(unified) } }).filters
          : prev,
      );
    });
  }, [ready]);

  const change = useCallback(<K extends keyof Filters>(key: K, value: Filters[K]) => {
    setFilters((f) => {
      if (key === 'city') return { ...f, city: value as string, workCities: undefined };
      if (key === 'workCities') {
        const cities = value as string[];
        return { ...f, workCities: cities, city: cities.length === 1 ? cities[0] : '全部城市' };
      }
      if (key === 'salary' && value === '全部') {
        return { ...f, salary: '全部', includeUnstatedSalary: false };
      }
      if (key === 'major' && !String(value || '').trim()) {
        return { ...f, major: '', includeUnlimitedMajor: false, includeUnstatedMajor: false };
      }
      return { ...f, [key]: value };
    });
    setPage(1);
  }, []);

  // The search box updates instantly; the expensive filtering, URL and
  // localStorage writes follow 250 ms after typing pauses (Enter commits now).
  // External changes (presets, reset, history) replace the draft.
  const [queryDraft, setQueryDraft] = useState(filters.query);
  const [queryBase, setQueryBase] = useState(filters.query);
  if (queryBase !== filters.query) {
    setQueryBase(filters.query);
    setQueryDraft(filters.query);
  }
  const queryTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const updateQuery = useCallback(
    (value: string, immediate = false) => {
      setQueryDraft(value);
      clearTimeout(queryTimer.current);
      const commit = () => {
        change('query', value);
        if (value.trim()) report('event', 'search');
      };
      if (immediate) commit();
      else queryTimer.current = setTimeout(commit, 250);
    },
    [change],
  );
  useEffect(() => () => clearTimeout(queryTimer.current), []);

  // Reset conditions but keep the user's chosen work cities and current list.
  const resetFilters = useCallback(() => {
    clearTimeout(queryTimer.current);
    setQueryDraft('');
    setFilters((f) => resetJobFilters(f, ['city', 'workCities', 'view']));
    setPage(1);
  }, []);

  const changeCardDensity = useCallback((next: CardDensity) => {
    setCardDensity(next);
    try {
      localStorage.setItem(CARD_DENSITY_STORAGE, next);
    } catch {
      // Ignore storage write error when blocked
    }
  }, []);

  const openView = useCallback(
    (view: Filters['view']) => {
      if (view === filters.view && (view === 'all' || view === 'companies')) return;
      if (filters.view === 'all') discoveryFilters.current = filters;
      const nextFilters =
        view === 'all'
          ? { ...discoveryFilters.current, view: 'all' }
          : view === 'companies'
            ? { ...discoveryFilters.current, view: 'companies' }
            : personalViewFilters(view);
      clearTimeout(queryTimer.current);
      setQueryDraft(nextFilters.query);
      setFilters(nextFilters);
      setPage(1);
      window.scrollTo(0, 0);
      if (typeof window !== 'undefined') {
        const newQuery = formatUrlQuery(nextFilters, linkedJobId, requestedEmployerId, 1, groupCompanies);
        const newUrl = `${window.location.pathname}${newQuery}${window.location.hash}`;
        window.history.pushState({ view, jobId: linkedJobId }, '', newUrl);
      }
    },
    [filters, linkedJobId, requestedEmployerId, groupCompanies],
  );

  const handleApplyBrowsing = useCallback(
    (browsing: { filters: Filters; viewMode: ViewMode; groupCompanies: boolean }) => {
      clearTimeout(queryTimer.current);
      setQueryDraft(browsing.filters.query);
      setFilters(browsing.filters);
      setViewMode(browsing.viewMode);
      setGroupCompanies(browsing.groupCompanies);
    },
    [],
  );

  const activeFilterCount = useMemo(() => countActiveFilters(filters), [filters]);

  return {
    filters,
    setFilters,
    since,
    page,
    setPage,
    pageSize,
    setPageSize,
    viewMode,
    setViewMode,
    cardDensity,
    changeCardDensity,
    groupCompanies,
    setGroupCompanies,
    now,
    today: dayKey,
    queryDraft,
    updateQuery,
    change,
    resetFilters,
    openView,
    handleApplyBrowsing,
    activeFilterCount,
    searchRef,
    showBackTop,
    showOnboarding,
    dismissOnboarding,
  };
}

export function useVisibleOpportunitiesTool(filtered: Job[]): void {
  const filteredRef = useRef<Job[]>(filtered);
  useEffect(() => {
    filteredRef.current = filtered;
  }, [filtered]);

  useEffect(() => {
    const context = (
      document as unknown as {
        modelContext?: {
          registerTool: (
            tool: unknown,
            options: { signal: AbortSignal },
          ) => Promise<void> | void;
        };
      }
    ).modelContext;
    if (!context?.registerTool) return;
    const controller = new AbortController();
    Promise.resolve(
      context.registerTool(
        {
          name: 'list_visible_opportunities',
          description: '读取当前筛选结果及原始公告地址；不会提交申请。',
          inputSchema: {
            type: 'object',
            properties: {},
            additionalProperties: false,
          },
          annotations: { readOnlyHint: true, untrustedContentHint: true },
          execute: (input: unknown) => {
            if (!input || typeof input !== 'object' || Object.keys(input).length) {
              throw Error('Expected an empty object');
            }
            const current = filteredRef.current;
            return {
              count: current.length,
              jobs: current.slice(0, 50).map((j) => ({
                id: j.id,
                title: j.title,
                url: j.source_url,
                application_url: j.application_url,
              })),
            };
          },
        },
        { signal: controller.signal },
      ),
    ).catch(() => {});
    return () => controller.abort();
  }, []);
}
