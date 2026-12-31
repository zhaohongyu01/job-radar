'use client';
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  SlidersHorizontal,
  CalendarDays,
  Clock3,
  ChevronDown,
  ArrowUp,
  Info,
} from 'lucide-react';
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetDescription,
} from '@/components/ui/sheet';
import {
  defaultFilters,
  filterJobs,
  filterJobsByContentWithLocationCounts,
  applyPersonalView,
  eventDisplayTitle,
  isExpired,
  mergeDuplicateOpportunities,
  resetFilters as resetJobFilters,
  selectedWorkCities,
  workCitiesLabel,
  parseSalaryRange,
  salaryThreshold,
  UNKNOWN_SECTOR,
} from '@/lib/jobs';
import { assessOpportunityValidity, validityReferenceTime } from '@/lib/opportunity-validity';
import { classifyJobMajorTier, jobMatchesMajor } from '@/lib/job-major-matcher';
import { matchesEducationRequirement, positionMatches } from '@/lib/eligibility';
import type { Job, Filters, Snapshot } from '@/lib/jobs';
import { restoreBrowsing } from '@/lib/browsing';
import { buildGroupNavigationIds, groupJobs, resolveGroupedPageForJob } from '@/lib/grouping';
import type { JobGroup } from '@/lib/grouping';
import { FilterSidebar } from '@/components/filter-sidebar';
import { ActionRail } from '@/components/action-rail';
import { JobTable } from '@/components/job-table';
import { personalViewFilters } from '@/lib/workspace';
import { computePersonalCounts } from '@/lib/personal-counts';
import { patchPersonalRecord } from '@/lib/personal-store';
import { EmployerWorkspace, useEmployerRecords, useEmployerReputation, useEmployerNavigation } from '@/components/employer-workspace';
import { filterByReputation } from '@/lib/reputation';
import { ApplicationOverview } from '@/components/application-overview';
import { ResultsPagination, ResultsToolbar } from '@/components/jobs/results-toolbar';
import { GroupedResults } from '@/components/jobs/grouped-results';
import { JobsEmptyStates } from '@/components/jobs/empty-states';
import { AppHeader } from '@/components/jobs/app-header';
import { SavedViewHeader } from '@/components/jobs/saved-view-header';
import { BottomTabBar } from '@/components/bottom-tab-bar';
import { OnboardingCard } from '@/components/jobs/onboarding-card';
import { JobSearchField } from '@/components/jobs/job-search-field';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { JobSplitPreview } from '@/components/jobs/job-split-preview';
import { CommandPalette } from '@/components/command-palette';
import { ShortcutsDialog } from '@/components/shortcuts-dialog';
import { ToastProvider, useToast } from '@/components/toast-provider';
import { loadRadarPresets, RADAR_ACTIVE_PRESET_STORAGE, saveRadarPresets } from '@/lib/radar';
import {
  jobFiltersToUnified,
  readUnifiedProfile,
  writeUnifiedProfileFromWorkspace,
} from '@/lib/unified-profile';
import { useJobSnapshot } from '@/hooks/use-job-snapshot';
import { useJobSearch } from '@/hooks/use-job-search';
import { usePersonalRecords } from '@/hooks/use-personal-records';
import { useJobDetail } from '@/hooks/use-job-detail';
import { useBackup } from '@/hooks/use-backup';
import { PAGE_SIZE_STORAGE, PAGE_SIZES, useUrlSync, useVisibleOpportunitiesTool } from '@/hooks/use-url-sync';

const LazyDetailDrawer = lazy(() =>
  import('@/components/detail-drawer').then((m) => ({ default: m.DetailDrawer })),
);
const LazyBackupImportSheet = lazy(() =>
  import('@/components/backup-import-sheet').then((m) => ({ default: m.BackupImportSheet })),
);
const LazySourceStatusSheet = lazy(() =>
  import('@/components/source-status-sheet').then((m) => ({ default: m.SourceStatusSheet })),
);
const LazyEmployerDirectory = lazy(() =>
  import('@/components/jobs/employer-directory').then((m) => ({ default: m.EmployerDirectory })),
);

export default function Home() {
  return (
    <ToastProvider>
      <EmployerWorkspace>
        <HomeContent />
      </EmployerWorkspace>
    </ToastProvider>
  );
}

function HomeContent() {
  const { toast } = useToast();
  const setNotice = useCallback((msg: string) => {
    if (msg) toast(msg);
  }, [toast]);
  const employerRecords = useEmployerRecords();
  const reputation = useEmployerReputation();
  const { register: registerEmployerCatalog, selectId: selectEmployerId, requestedId: requestedEmployerId, missing: missingEmployer } = useEmployerNavigation();
  const [ready, setReady] = useState(false);
  const [sourceOpen, setSourceOpen] = useState(false);
  const [mobileFilterOpen, setMobileFilterOpen] = useState(false);
  const agendaTitleRef = useRef<HTMLHeadingElement>(null);
  const [mobileAgendaOpen, setMobileAgendaOpen] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);
  const [splitView, setSplitView] = useState(false);
  const [splitFullOpen, setSplitFullOpen] = useState(false);
  const [agendaCollapsed, setAgendaCollapsed] = useState(false);
  const [isDesktopSplit, setIsDesktopSplit] = useState(false);
  const resultsTopRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const mq = window.matchMedia?.('(min-width: 1200px)');
    const updateMq = () => setIsDesktopSplit(Boolean(mq?.matches));
    const initTimer = window.setTimeout(() => {
      try {
        setSplitView(window.localStorage.getItem('job-radar-split-view-v1') === 'true');
        setAgendaCollapsed(window.localStorage.getItem('job-radar-agenda-collapsed-v1') === 'true');
      } catch {
        // ignore
      }
      updateMq();
    }, 0);
    mq?.addEventListener?.('change', updateMq);
    return () => {
      window.clearTimeout(initTimer);
      mq?.removeEventListener?.('change', updateMq);
    };
  }, []);

  const toggleAgendaCollapsed = useCallback(() => {
    setAgendaCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem('job-radar-agenda-collapsed-v1', String(next));
      } catch {
        // ignore
      }
      return next;
    });
  }, []);
  const resetSearchRef = useRef<() => void>(() => {});

  const {
    personal,
    setPersonal,
    syncPersonal,
    save,
    setRead,
    markRead,
    toggle,
    changeStage,
  } = usePersonalRecords({ ready, onNotice: setNotice });

  const {
    selected,
    linkedJobId,
    setLinkedJobId,
    detailLoading,
    detailError,
    detailNavIds,
    setDetailNavIds,
    initialChannelKey,
    focusChannelsNonce,
    loadJobDetail,
    openDetail,
    closeDetail,
    dismissDetailSilently,
    resetDetailOnPopState,
    activateDetailSnapshot,
    resolveDeepLink,
  } = useJobDetail({ markRead, onNotice: setNotice });

  const closeSplitView = useCallback(() => {
    setSplitView(false);
    try {
      window.localStorage.setItem('job-radar-split-view-v1', 'false');
    } catch {
      // ignore
    }
    if (!splitFullOpen && selected) {
      closeDetail();
    }
  }, [splitFullOpen, selected, closeDetail]);

  const toggleSplitView = useCallback(() => {
    const next = !splitView;
    setSplitView(next);
    setSplitFullOpen(false);
    try {
      window.localStorage.setItem('job-radar-split-view-v1', String(next));
    } catch {
      // ignore
    }
    if (!next && !splitFullOpen && selected) {
      closeDetail();
    }
  }, [splitView, splitFullOpen, selected, closeDetail]);

  const handleActivateSnapshot = useCallback(
    (snapshot: Snapshot | null) => {
      activateDetailSnapshot(snapshot);
      resetSearchRef.current();
    },
    [activateDetailSnapshot],
  );

  const refreshRef = useRef<() => Promise<void>>(() => Promise.resolve());
  const preferredCitiesRef = useRef<string[]>([]);
  const getPreferredCities = useCallback(() => preferredCitiesRef.current, []);
  const handlePartialSnapshot = useCallback(
    (loaded: number, total: number) => {
      toast({
        message: `部分数据加载失败，已显示 ${loaded}/${total} 条`,
        tone: 'error',
        action: {
          label: '重试',
          onClick: () => {
            void refreshRef.current();
          },
        },
      });
    },
    [toast],
  );

  const {
    data,
    previewData,
    previewTalks,
    loading,
    error,
    progress: progressiveProgress,
    serverFacets,
    refresh,
    refreshIfIdle,
    coverage,
    isCurrentData,
  } = useJobSnapshot({
    onActivateSnapshot: handleActivateSnapshot,
    onPartial: handlePartialSnapshot,
    getPreferredCities,
  });
  useEffect(() => {
    refreshRef.current = refresh;
  }, [refresh]);

  const {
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
    today,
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
  } = useUrlSync({
    ready,
    setReady,
    refresh,
    selectEmployerId,
    requestedEmployerId,
    linkedJobId,
    setLinkedJobId,
    resetDetailOnPopState,
    setPersonal,
    onNotice: setNotice,
  });

  const {
    fileRef,
    triggerFilePicker,
    importPreview,
    setImportPreview,
    importing,
    presetRevision,
    exportPersonal,
    importPersonal,
    confirmImport,
    copyJob,
  } = useBackup({
    syncPersonal,
    onApplyBrowsing: handleApplyBrowsing,
    onNotice: setNotice,
  });

  const reputationEnabled = !!data;
  const enableReputation = reputation.enable;
  useEffect(() => {
    if (!reputationEnabled) return;
    const timer = setTimeout(enableReputation, 0);
    return () => clearTimeout(timer);
  }, [reputationEnabled, enableReputation]);

  useEffect(() => {
    if (!ready) return;
    preferredCitiesRef.current = selectedWorkCities(filters);
    refreshIfIdle();
  }, [filters, ready, refreshIfIdle]);

  useEffect(() => {
    if (!ready) return;
    return resolveDeepLink(data, previewData, loading);
  }, [ready, data, previewData, loading, resolveDeepLink]);

  const allJobs = useMemo(
    () =>
      mergeDuplicateOpportunities(
        (data?.jobs ?? []).filter((j) => j.source_id !== 'sdei-civil-exams'),
      ),
    [data?.jobs],
  );
  const agendaJobs = data ? allJobs : previewTalks;
  const agendaIndexReady = Boolean(data) || previewTalks.length > 0;
  const agendaIsPreview = !data && previewTalks.length > 0;
  const agendaIsPartial = Boolean(data?.partial);
  const employerCatalogReady = !!data;
  useEffect(() => {
    registerEmployerCatalog({
      jobs: allJobs,
      complete: employerCatalogReady,
      selectedMajor: filters.major || '',
      onDetail: (job) => {
        void openDetail(job);
      },
      onOpenEmployer: dismissDetailSilently,
    });
  }, [allJobs, openDetail, dismissDetailSilently, registerEmployerCatalog, employerCatalogReady, filters.major]);
  const previewGroups = useMemo(() => {
    if (data || filters.view !== 'all' || (filters.query.trim() && previewData?.search_url)) {
      return [] as JobGroup[];
    }
    const previewFiltered = filterJobs(
      mergeDuplicateOpportunities(
        (previewData?.jobs || []).filter((j) => j.source_id !== 'sdei-civil-exams'),
      ),
      filters,
      personal,
      since,
      now,
    );
    return groupJobs(previewFiltered, groupCompanies).slice(0, 10);
  }, [data, previewData, filters, personal, since, now, groupCompanies]);

  const previewDisplayBlocks = useMemo(
    () =>
      previewGroups.map((group) => ({
        ...group,
        jobs: [...group.jobs],
        grouped: group.jobs.length > 1,
      })),
    [previewGroups],
  );
  const personalCounts = useMemo(
    () => computePersonalCounts(allJobs, personal, now),
    [allJobs, personal, now],
  );

  const {
    searchPending,
    searchError,
    searchProgress,
    matchedQueryIds,
    retrySearch,
    resetSearch,
  } = useJobSearch(data, allJobs, filters.query, isCurrentData, filters.showExpired);

  useEffect(() => {
    resetSearchRef.current = resetSearch;
  }, [resetSearch]);

  const { contentFiltered, locationCounts } = useMemo(
    () =>
      filterJobsByContentWithLocationCounts(
        allJobs,
        filters,
        personal,
        now,
        since,
        undefined,
        matchedQueryIds,
      ),
    [allJobs, filters, personal, now, since, matchedQueryIds],
  );
  const baseFiltered = useMemo(
    () => applyPersonalView(contentFiltered, filters, personal, now),
    [contentFiltered, filters, personal, now],
  );
  const reputationFiltered = useMemo(
    () => filterByReputation(baseFiltered, filters, reputation.index, employerRecords, today),
    [baseFiltered, filters, reputation.index, employerRecords, today],
  );

  // When any widened/uncertain-inclusive filter is active under default newest sorting,
  // stably rank explicitly verified matches ahead of broadened/unstated tiers so page 1
  // always surfaces highest-clarity opportunities without hiding negotiable or unstated ones.
  const filtered = useMemo(() => {
    const majorQuery = (filters.major || '').trim();
    const hasWidenedMajor = Boolean(
      majorQuery && (filters.includeUnlimitedMajor || filters.includeUnstatedMajor),
    );
    const hasWidenedSalary = Boolean(
      filters.salary !== '全部' && filters.includeUnstatedSalary,
    );
    const hasWidenedCohort = Boolean(
      filters.type === '校招' && filters.year !== '全部' && filters.includeUncertain,
    );
    const hasWidenedEdu = Boolean(filters.education && filters.includeUncertain);
    if (
      filters.sort !== 'newest' ||
      (!hasWidenedMajor && !hasWidenedSalary && !hasWidenedCohort && !hasWidenedEdu)
    ) {
      return reputationFiltered;
    }
    const rankOf = (job: Job): number => {
      let score = 0;
      if (hasWidenedMajor) {
        const tier = classifyJobMajorTier(job, majorQuery);
        score += tier === 'direct' ? 0 : tier === 'unlimited' ? 100 : 200;
      }
      if (hasWidenedSalary && !parseSalaryRange(job)) {
        score += 10;
      }
      if (hasWidenedCohort && !job.graduation_years.includes(filters.year)) {
        score += 2;
      }
      if (
        hasWidenedEdu &&
        !matchesEducationRequirement(job.education, filters.education, false)
      ) {
        score += 1;
      }
      return score;
    };
    return [...reputationFiltered].sort((a, b) => rankOf(a) - rankOf(b));
  }, [
    reputationFiltered,
    filters.major,
    filters.includeUnlimitedMajor,
    filters.includeUnstatedMajor,
    filters.salary,
    filters.includeUnstatedSalary,
    filters.type,
    filters.year,
    filters.education,
    filters.includeUncertain,
    filters.sort,
  ]);

  const salaryScopeCounts = useMemo(() => {
    if (filters.view !== 'all' || filters.salary === '全部') return null;
    const baseNoSalary: Filters = {
      ...filters,
      salary: '全部',
      includeUnstatedSalary: false,
    };
    const contentBase = filterJobsByContentWithLocationCounts(
      allJobs,
      baseNoSalary,
      personal,
      now,
      since,
      undefined,
      matchedQueryIds,
    ).contentFiltered;
    const viewBase = applyPersonalView(contentBase, baseNoSalary, personal, now);
    const pool = filterByReputation(viewBase, baseNoSalary, reputation.index, employerRecords, today);
    const threshold = salaryThreshold(filters.salary);
    let explicit = 0;
    let withUnstated = 0;
    for (const job of pool) {
      const sal = parseSalaryRange(job);
      if (!sal) {
        withUnstated += 1;
      } else if (sal.max >= threshold) {
        explicit += 1;
        withUnstated += 1;
      }
    }
    return { explicit, withUnstated };
  }, [allJobs, filters, personal, now, since, matchedQueryIds, reputation.index, employerRecords, today]);

  const unknownSectorCount = useMemo(() => {
    if (
      filters.view !== 'all' ||
      filters.sector === '全部' ||
      [UNKNOWN_SECTOR, '综合', '综合（高校 / 平台公告）', '企业 / 其他'].includes(filters.sector)
    ) {
      return 0;
    }
    const baseUnknown: Filters = { ...filters, sector: UNKNOWN_SECTOR };
    const contentBase = filterJobsByContentWithLocationCounts(
      allJobs,
      baseUnknown,
      personal,
      now,
      since,
      undefined,
      matchedQueryIds,
    ).contentFiltered;
    const viewBase = applyPersonalView(contentBase, baseUnknown, personal, now);
    return filterByReputation(viewBase, baseUnknown, reputation.index, employerRecords, today).length;
  }, [allJobs, filters, personal, now, since, matchedQueryIds, reputation.index, employerRecords, today]);

  const majorScopeCounts = useMemo(() => {
    const majorQuery = (filters.major || '').trim();
    if (filters.view !== 'all' || !majorQuery) return null;
    const baseNoMajor: Filters = {
      ...filters,
      major: '',
      includeUnlimitedMajor: false,
      includeUnstatedMajor: false,
    };
    const contentBase = filterJobsByContentWithLocationCounts(
      allJobs,
      baseNoMajor,
      personal,
      now,
      since,
      undefined,
      matchedQueryIds,
    ).contentFiltered;
    const viewBase = applyPersonalView(contentBase, baseNoMajor, personal, now);
    const pool = filterByReputation(viewBase, baseNoMajor, reputation.index, employerRecords, today);
    const cities = selectedWorkCities(filters);
    const year = filters.type === '校招' ? filters.year : '全部';

    let direct = 0;
    let unlimited = 0;
    let unstated = 0;
    for (const job of pool) {
      const pos = job.positions?.length
        ? job.positions
        : job.position_matches?.length
          ? job.position_matches
          : null;
      if (pos) {
        const matchTier = (includeUnlimitedMajor: boolean, includeUnstatedNotices: boolean) =>
          pos.some((p) =>
            positionMatches(p, {
              cities,
              education: filters.education,
              major: majorQuery,
              year,
              includeUnknown: filters.includeUncertain,
              includeUnlimitedMajor,
              includeUnstatedNotices,
            }),
          );
        if (matchTier(false, false)) {
          direct += 1;
          unlimited += 1;
          unstated += 1;
        } else if (matchTier(true, false)) {
          unlimited += 1;
          unstated += 1;
        } else if (job.kind === '招聘公告' && matchTier(true, true)) {
          unstated += 1;
        }
      } else {
        if (jobMatchesMajor(job, majorQuery, { includeUnlimited: false, includeUnstatedNotices: false })) {
          direct += 1;
          unlimited += 1;
          unstated += 1;
        } else if (jobMatchesMajor(job, majorQuery, { includeUnlimited: true, includeUnstatedNotices: false })) {
          unlimited += 1;
          unstated += 1;
        } else if (jobMatchesMajor(job, majorQuery, { includeUnlimited: true, includeUnstatedNotices: true })) {
          unstated += 1;
        }
      }
    }
    return { direct, unlimited, unstated };
  }, [allJobs, filters, personal, now, since, matchedQueryIds, reputation.index, employerRecords, today]);

  const groups = useMemo(() => groupJobs(filtered, groupCompanies), [filtered, groupCompanies]);

  const filteredRef = useRef<Job[]>(filtered);
  useEffect(() => {
    filteredRef.current = filtered;
  }, [filtered]);

  const groupsRef = useRef<JobGroup[]>(groups);
  useEffect(() => {
    groupsRef.current = groups;
  }, [groups]);

  const openDetailFromList = useCallback(
    (job: Job) => {
      setDetailNavIds(
        groupCompanies
          ? buildGroupNavigationIds(groupsRef.current, job.id)
          : filteredRef.current.map((j) => j.id),
      );
      void openDetail(job);
    },
    [groupCompanies, openDetail, setDetailNavIds],
  );

  const openDetailWithChannels = useCallback(
    (job: Job, channelKey: string | null = null, focusChannels = true) => {
      setDetailNavIds(
        groupCompanies
          ? buildGroupNavigationIds(groupsRef.current, job.id)
          : filteredRef.current.map((j) => j.id),
      );
      void openDetail(job, job.id, true, { channelKey, focusChannels });
    },
    [groupCompanies, openDetail, setDetailNavIds],
  );

  const selectSiblingJob = useCallback(
    (job: Job) => {
      if (groupCompanies) {
        setDetailNavIds(buildGroupNavigationIds(groupsRef.current, job.id));
      }
      void openDetail(job, job.id, false);
    },
    [groupCompanies, openDetail, setDetailNavIds],
  );

  const selectedIndex = useMemo(() => {
    if (!selected) return -1;
    if (detailNavIds) return detailNavIds.indexOf(selected.id);
    if (groupCompanies) {
      return groups.findIndex((g) => g.jobs.some((j) => j.id === selected.id));
    }
    return filtered.findIndex((j) => j.id === selected.id);
  }, [selected, detailNavIds, groupCompanies, groups, filtered]);

  const navigateDetail = useCallback(
    (delta: -1 | 1) => {
      if (selectedIndex < 0) return;
      const navIds =
        detailNavIds ??
        (groupCompanies
          ? buildGroupNavigationIds(groups, selected?.id)
          : filtered.map((j) => j.id));
      const nextIdx = selectedIndex + delta;
      const nextId = navIds[nextIdx];
      if (!nextId) return;
      const nextJob = allJobs.find((j) => j.id === nextId) ?? filtered.find((j) => j.id === nextId);
      if (!nextJob) return;
      void openDetail(nextJob, nextJob.id, false);
      const nextPage = groupCompanies
        ? (resolveGroupedPageForJob(groups, nextId, pageSize) ?? Math.floor(nextIdx / pageSize) + 1)
        : (() => {
            const filteredIdx = filtered.findIndex((j) => j.id === nextId);
            const pageIdx = filters.onlyUnread || filteredIdx < 0 ? nextIdx : filteredIdx;
            return Math.floor(pageIdx / pageSize) + 1;
          })();
      if (nextPage !== page) setPage(nextPage);
    },
    [
      selectedIndex,
      detailNavIds,
      groupCompanies,
      groups,
      selected?.id,
      filtered,
      allJobs,
      openDetail,
      filters.onlyUnread,
      pageSize,
      page,
      setPage,
    ],
  );

  // Snapshot-wide facts used to hide filters that currently cannot match and
  // to explain filters that only apply to explicitly stated values.
  // Keep reputation.index out of the 38k-job scan so async reputation arrival never rescans allJobs.
  const factsClock = validityReferenceTime(today, now, data?.generated_at);
  const { baseFilterFacts, cityCounts } = useMemo(() => {
    let verified = 0, salaryKnown = 0;
    const cCounts: Record<string, number> = {};
    for (const job of allJobs) {
      const status = assessOpportunityValidity(job, factsClock).status;
      if (status === 'confirmed_open' || status === 'long_term') verified++;
      if (parseSalaryRange(job)) salaryKnown++;
      if (!isExpired(job, factsClock)) {
        for (const c of job.cities || []) {
          if (c) cCounts[c] = (cCounts[c] || 0) + 1;
        }
      }
    }
    return {
      baseFilterFacts: {
        verified,
        salaryKnown,
        total: allJobs.length,
      },
      cityCounts: !data && serverFacets ? serverFacets.cities : cCounts,
    };
  }, [allJobs, data, serverFacets, factsClock]);

  const hasReputationScores = useMemo(
    () => !!reputation.index?.entities.some((item) => item.score !== null && Date.parse(item.valid_until) > today),
    [reputation.index, today],
  );

  const filterFacts = useMemo(
    () => ({ ...baseFilterFacts, hasReputationScores }),
    [baseFilterFacts, hasReputationScores],
  );

  const handleFilterChange = useCallback(
    <K extends keyof Filters>(key: K, value: Filters[K]) => {
      change(key, value);
      if (key === 'workCities' || key === 'city' || key === 'education' || key === 'major') {
        try {
          const existingUnified = readUnifiedProfile();
          const nextFilters: Filters =
            key === 'city'
              ? { ...filters, city: value as string, workCities: undefined }
              : key === 'workCities'
                ? {
                    ...filters,
                    workCities: value as string[],
                    city: (value as string[]).length === 1 ? (value as string[])[0] : '全部城市',
                  }
                : { ...filters, [key]: value };
          writeUnifiedProfileFromWorkspace('jobs', {
            ...jobFiltersToUnified(nextFilters, existingUnified),
            gradIdentity: existingUnified.gradIdentity,
          });
        } catch {
          // ignore storage quota errors
        }
      }
    },
    [change, filters],
  );

  const handleResetFilters = useCallback(() => {
    resetFilters();
    try {
      const existingUnified = readUnifiedProfile();
      const nextFilters = resetJobFilters(filters, ['city', 'workCities', 'view']);
      writeUnifiedProfileFromWorkspace('jobs', {
        ...jobFiltersToUnified(nextFilters, existingUnified),
        gradIdentity: existingUnified.gradIdentity,
      });
    } catch {
      // ignore storage quota errors
    }
  }, [resetFilters, filters]);

  const workCities = useMemo(() => selectedWorkCities(filters), [filters]);

  const locationOptions = useMemo(() => {
    if (!workCities.length) return [];
    const labelSuffix = workCitiesLabel(filters);
    return (['exact', 'possible', 'unknown'] as const).map((scope) => ({
      scope,
      label:
        scope === 'exact'
          ? `明确在${labelSuffix}`
          : scope === 'possible'
            ? '全省 / 全国通用'
            : '地点待核实',
      count: locationCounts[scope],
    }));
  }, [workCities, filters, locationCounts]);

  const selectedGroupJobs = useMemo(() => {
    if (!selected || !groupCompanies) return [];
    const matchedGroup = groups.find((g) => g.jobs.some((j) => j.id === selected.id));
    return matchedGroup && matchedGroup.jobs.length > 1 ? matchedGroup.jobs : [];
  }, [selected, groupCompanies, groups]);
  const pages = Math.max(1, Math.ceil(groups.length / pageSize));
  const currentPage = Math.min(page, pages);
  const visibleGroups = useMemo(
    () => groups.slice((currentPage - 1) * pageSize, currentPage * pageSize),
    [groups, currentPage, pageSize],
  );

  const splitFallbackJob = visibleGroups[0]?.jobs[0] ?? filtered[0] ?? null;
  const splitGroupJobs = useMemo(() => {
    if (!groupCompanies) return [];
    const anchor = selected ?? splitFallbackJob;
    if (!anchor) return [];
    const matchedGroup = groups.find((g) => g.jobs.some((j) => j.id === anchor.id));
    return matchedGroup && matchedGroup.jobs.length > 1 ? matchedGroup.jobs : [];
  }, [groupCompanies, selected, splitFallbackJob, groups]);

  const displayBlocks = useMemo(
    () =>
      visibleGroups.map((group) => ({
        ...group,
        jobs: [...group.jobs],
        grouped: group.jobs.length > 1,
      })),
    [visibleGroups],
  );

  const returnToResults = () => {
    resultsTopRef.current?.focus({ preventScroll: true });
    resultsTopRef.current?.scrollIntoView({ block: 'start' });
  };

  const changePage = (next: number) => {
    setPage(Math.max(1, Math.min(next, pages)));
    returnToResults();
  };

  const changePageSize = (next: number) => {
    if (!PAGE_SIZES.includes(next) || next === pageSize) return;
    setPage(Math.floor(((currentPage - 1) * pageSize) / next) + 1);
    setPageSize(next);
    try {
      localStorage.setItem(PAGE_SIZE_STORAGE, String(next));
    } catch {
      setNotice('每页条数已切换；浏览器未允许保存设置，下次打开会恢复默认值。');
    }
    returnToResults();
  };

  const newCount = useMemo(() => (data?.jobs ?? []).filter(
    (j) =>
      since &&
      (Date.parse(j.first_seen_at) > Date.parse(since) ||
        Date.parse(j.updated_at) > Date.parse(since)),
  ).length, [data?.jobs, since]);

  const years = useMemo(() => [
    '全部',
    ...Array.from(
      new Set([
        '2027',
        ...(data?.jobs ?? []).flatMap((j) => j.graduation_years),
      ]),
    )
      .filter((y) => y >= '2024' && y <= '2030')
      .sort()
      .reverse(),
  ], [data?.jobs]);

  const stale =
    !!data?.last_success_at &&
    now - Date.parse(data.last_success_at) > 36 * 3600000;

  useVisibleOpportunitiesTool(filtered);

  return (
    <>
      <a className="skip-to-results" href="#opportunities">跳到招聘结果</a>
      <input type="file" accept="application/json,.json" ref={fileRef} hidden onChange={(e) => void importPersonal(e.target.files?.[0])} />
      <AppHeader
        activeView={filters.view}
        onOpenView={openView}
        hasData={Boolean(data)}
        pendingCount={personalCounts.pending}
        trackingCount={personalCounts.tracking}
        loading={loading}
        stale={stale}
        lastSuccessAt={data?.last_success_at}
        progressiveProgress={progressiveProgress}
        onOpenSources={() => setSourceOpen(true)}
        onRefresh={() => {
          reputation.retry();
          void refresh();
        }}
        onOpenCommandPalette={() => setCmdOpen(true)}
        jobs={allJobs}
        personal={personal}
        now={now}
        ready={ready && !!data}
        onDetail={(job) => void openDetail(job)}
        formatJobTitle={eventDisplayTitle}
      />

      <main className="page">
        <SavedViewHeader
          view={filters.view}
          personalCounts={personalCounts}
          allJobs={allJobs}
          personal={personal}
          now={now}
          onOpenView={openView}
        />

        {error && (
          <div className="inline-alert is-danger" role="alert">
            <span>{error} {data ? '（已保留上次完整结果）' : '（未完成的预览已撤下，请重试）'}</span>
            <button className="btn btn-secondary btn-sm" onClick={() => void refresh()}>
              重试
            </button>
          </div>
        )}
        {data && missingEmployer && <output className="inline-alert">这个企业暂不在当前索引中，企业链接已保留，可刷新后再查看。
          <button type="button" className="text-btn" onClick={() => selectEmployerId(null)}>关闭企业链接</button>
        </output>}

        {data && stale && (
          <div className="inline-alert is-warn">
            <Clock3 size={16} />
            <span>信息已超过 36 小时未更新，请在原公告核对是否仍可报名。</span>
          </div>
        )}

        {filters.view === 'companies' ? (
          <Suspense
            fallback={
              <div className="emp-dir-grid" aria-busy="true">
                <div className="opp-skeleton" />
                <div className="opp-skeleton" />
              </div>
            }
          >
            <LazyEmployerDirectory
              jobs={allJobs}
              now={factsClock || now}
              loading={loading}
              hasData={Boolean(data)}
              workCities={workCities}
              selectedMajor={filters.major || ''}
              employerRecords={employerRecords}
              reputationIndex={reputation.index}
              onOpenJob={(job) => void openDetail(job)}
              onFilterInDiscover={(companyName, keepCities) => {
                const base = resetJobFilters(filters, keepCities ? ['city', 'workCities'] : []);
                setFilters({
                  ...base,
                  ...(keepCities ? {} : { city: '全部城市', workCities: [] }),
                  view: 'all',
                  type: '全部',
                  year: '全部',
                  query: companyName,
                });
                setPage(1);
                window.scrollTo(0, 0);
              }}
            />
          </Suspense>
        ) : (
        <div
          className={
            'page-grid' +
            (splitView && isDesktopSplit
              ? ' is-split'
              : agendaCollapsed
                ? ' is-agenda-collapsed'
                : '')
          }
        >
          <FilterSidebar
            className="filters-desktop"
            filters={filters}
            data={data}
            years={years}
            facts={filterFacts}
            cityCounts={cityCounts}
            ready={ready}
            onChange={handleFilterChange}
            onReset={handleResetFilters}
            onExport={exportPersonal}
            onImport={triggerFilePicker}
          />

          <section className="results-col" id="opportunities" aria-label="招聘机会">
            <div className="search-box-wrap">
              <div className="search-row">
                <JobSearchField
                  inputRef={searchRef}
                  value={queryDraft}
                  onChange={updateQuery}
                />
                <button
                  type="button"
                  className="btn btn-secondary filters-trigger"
                  onClick={() => setMobileFilterOpen(true)}
                  aria-label="打开筛选面板"
                >
                  <SlidersHorizontal size={16} />
                  <span>筛选</span>
                  {activeFilterCount > 0 && (
                    <span className="filters-trigger-badge">{activeFilterCount}</span>
                  )}
                </button>
                <button
                  type="button"
                  className="btn btn-secondary agenda-trigger"
                  onClick={() => setMobileAgendaOpen(true)}
                  aria-label="打开校园日程"
                  title="查看宣讲会与校园活动日程"
                >
                  <CalendarDays size={16} />
                  <span>日程</span>
                </button>
              </div>
            </div>
            {filters.view === 'all' && (
              <div className="discovery-nav">
                <fieldset aria-label="机会速选" className="discovery-tabs">
                  {([
                    ['none', '全部机会', '全部'],
                    ['today', '今日上新', '今日上新'],
                    ['urgent', '3 天内截止', '3天内截止'],
                    ['supplement', '补录机会', '补录'],
                    ['change', '近期变更', '变更'],
                  ] as const).map(([value, label, shortLabel]) => (
                    <button key={value} type="button" aria-pressed={filters.radarFocus === value}
                      title={value === 'today' ? '今天发布、首次收录或实质更新的机会' : label}
                      onClick={() => handleFilterChange('radarFocus', value)}>
                      <span>{label}</span><span>{shortLabel}</span>
                    </button>
                  ))}
                </fieldset>
                {showOnboarding && (
                  <Popover>
                    <PopoverTrigger className="text-btn preferences-trigger">
                      <span>快速</span>偏好<ChevronDown size={14} />
                    </PopoverTrigger>
                    <PopoverContent align="end" className="preferences-popup">
                      <OnboardingCard
                        onDismiss={dismissOnboarding}
                        onComplete={(patch) => {
                          const next = restoreBrowsing({
                            filters: { ...defaultFilters, ...filters, ...patch, view: 'all' },
                          }).filters;
                          setFilters(next);
                          setPage(1);
                          try {
                            writeUnifiedProfileFromWorkspace(
                              'jobs',
                              jobFiltersToUnified(next, readUnifiedProfile()),
                            );
                          } catch {
                            // ignore
                          }
                          const currentPresets = loadRadarPresets();
                          const defaultPreset = {
                            id: `preset-default-${Date.now()}`,
                            name: '我的默认方案',
                            filters: next,
                            createdAt: new Date().toISOString(),
                          };
                          saveRadarPresets([defaultPreset, ...currentPresets]);
                          try {
                            localStorage.setItem(RADAR_ACTIVE_PRESET_STORAGE, defaultPreset.id);
                          } catch {
                            // ignore
                          }
                          dismissOnboarding();
                        }}
                      />
                    </PopoverContent>
                  </Popover>
                )}
              </div>
            )}

            {filters.view !== 'all' && (
              <p className="note-line">
                <Info size={15} />
                <span>{filters.view === 'planned' ? '待投递仅含已收藏、未投递、未隐藏且未截止的机会，按截止时间排列。' : '个人列表默认不限城市，并保留已截止记录。'}返回「发现机会」会恢复之前的筛选。投递后请手动标记状态。</span>
              </p>
            )}

            {(filters.view === 'pipeline' || filters.view === 'applied') && (
              <ApplicationOverview
                jobs={allJobs}
                personal={personal}
                stage={filters.applicationStage}
                activeView={filters.view}
                onViewChange={openView}
                onStage={(stage) => {
                  setFilters({ ...personalViewFilters('pipeline'), applicationStage: stage });
                  setPage(1);
                }}
              />
            )}
            <ResultsToolbar
              data={data}
              loading={loading}
              progressiveProgress={progressiveProgress}
              searchPending={searchPending}
              searchProgress={searchProgress}
              searchError={searchError}
              onRetrySearch={retrySearch}
              filtered={filtered}
              groupsCount={groups.length}
              filters={filters}
              since={since}
              newCount={newCount}
              dueSoonCount={personalCounts.dueSoon}
              presetRevision={presetRevision}
              onApplyPreset={(presetFilters, presetName) => {
                const previousFilters = { ...filters };
                setFilters(
                  restoreBrowsing(
                    { filters: { ...filters, ...presetFilters, view: 'all', radarFocus: 'none' } },
                    false,
                  ).filters,
                );
                setPage(1);
                if (presetName) {
                  toast({
                    message: `已应用方案「${presetName}」`,
                    tone: 'success',
                    action: {
                      label: '撤销',
                      onClick: () => {
                        setFilters(previousFilters);
                        setPage(1);
                      },
                    },
                  });
                }
              }}
              groupCompanies={groupCompanies}
              onToggleGroupCompanies={() => {
                setGroupCompanies(!groupCompanies);
                setPage(1);
              }}
              onOpenView={openView}
              onChange={handleFilterChange}
              onRemoveWorkCity={(c) => {
                const nextCities = (filters.workCities || []).filter((item) => item !== c);
                handleFilterChange('workCities', nextCities);
              }}
              onResetFilters={handleResetFilters}
              hasReputationScores={filterFacts.hasReputationScores}
              viewMode={viewMode}
              onViewModeChange={setViewMode}
              cardDensity={cardDensity}
              onCardDensityChange={changeCardDensity}
              pages={pages}
              currentPage={currentPage}
              onPageChange={changePage}
              locationOptions={locationOptions}
              majorScopeCounts={majorScopeCounts}
              onSelectMajorScope={(tier) => {
                setFilters((prev) => ({
                  ...prev,
                  includeUnlimitedMajor: tier === 'unlimited' || tier === 'unstated',
                  includeUnstatedMajor: tier === 'unstated',
                }));
                setPage(1);
              }}
              salaryScopeCounts={salaryScopeCounts}
              onSelectSalaryScope={(includeUnstated) => {
                setFilters((prev) => ({
                  ...prev,
                  includeUnstatedSalary: includeUnstated,
                }));
                setPage(1);
              }}
              unknownSectorCount={unknownSectorCount}
              onSelectUnknownSector={() => handleFilterChange('sector', UNKNOWN_SECTOR)}
              onApplySearchQuery={(q) => updateQuery(q, true)}
              onSwitchToMajorFromSearch={(major) => {
                updateQuery('', true);
                setFilters((prev) => ({
                  ...prev,
                  query: '',
                  major,
                  includeUnlimitedMajor: true,
                }));
                setPage(1);
              }}
              splitView={splitView}
              onToggleSplitView={toggleSplitView}
              agendaCollapsed={agendaCollapsed}
              onToggleAgendaCollapsed={toggleAgendaCollapsed}
            />
            {(filters.reputationMin !== 'all' || filters.sort === 'reputation_desc') && <output className="note-line">
              {reputation.index ? '仅对准确名称匹配且近期样本充足的企业应用参考分；集团参考不套用到子公司或部门。'
                : '口碑索引暂未就绪，口碑条件尚未应用；当前继续展示岗位筛选结果。'}
              {reputation.error && <button className="text-btn" onClick={reputation.retry}>重试口碑</button>}
            </output>}

            {filters.onlyNew && !since && (
              <p className="note-line">
                这是你首次访问，尚无上次查看时间。关闭此筛选可查看全部收录。
              </p>
            )}

            {filters.onlyNew && since && newCount > 0 && (
              <p className="note-line">
                全库有 {newCount}{' '}
                条自上次访问以来首次收录或内容变更；首次收录不代表刚发布。
              </p>
            )}

            {loading && !data ? (
              <div className="opp-list" aria-label="首批预览" aria-busy="true">
                {previewDisplayBlocks.length > 0 ? (
                  viewMode === 'table' ? (
                    <JobTable
                      jobs={previewGroups.flatMap((g) => g.jobs)}
                      groups={groupCompanies ? previewGroups : undefined}
                      city={workCities}
                      personal={personal}
                      ready={ready}
                      now={now}
                      onDetail={openDetailFromList}
                      onRead={markRead}
                      onReadChange={setRead}
                      onToggle={toggle}
                    />
                  ) : (
                    <GroupedResults
                      displayBlocks={previewDisplayBlocks}
                      viewMode={viewMode}
                      filters={filters}
                      personal={personal}
                      ready={ready}
                      now={now}
                      since={since}
                      cardDensity={cardDensity}
                      selectedId={selected?.id ?? null}
                      onDetail={openDetailFromList}
                      onLoadDetail={loadJobDetail}
                      onOpenChannels={openDetailWithChannels}
                      onRead={markRead}
                      onReadChange={setRead}
                      onToggle={toggle}
                      onStageChange={changeStage}
                      onCopy={copyJob}
                    />
                  )
                ) : (
                  <>
                    <div className="opp-skeleton" />
                    <div className="opp-skeleton" />
                  </>
                )}
              </div>
            ) : (
              <>
                <div className="results-start" ref={resultsTopRef} tabIndex={-1} />
                <div className="opp-list">
                  {viewMode === 'table' && visibleGroups.length > 0 ? (
                    <JobTable
                      jobs={visibleGroups.flatMap((g) => g.jobs)}
                      groups={groupCompanies ? visibleGroups : undefined}
                      city={workCities}
                      personal={personal}
                      ready={ready}
                      now={now}
                      onDetail={openDetailFromList}
                      onRead={markRead}
                      onReadChange={setRead}
                      onToggle={toggle}
                    />
                  ) : (
                    <GroupedResults
                      displayBlocks={displayBlocks}
                      viewMode={viewMode}
                      filters={filters}
                      personal={personal}
                      ready={ready}
                      now={now}
                      since={since}
                      cardDensity={cardDensity}
                      selectedId={selected?.id ?? null}
                      onDetail={openDetailFromList}
                      onLoadDetail={loadJobDetail}
                      onOpenChannels={openDetailWithChannels}
                      onRead={markRead}
                      onReadChange={setRead}
                      onToggle={toggle}
                      onStageChange={changeStage}
                      onCopy={copyJob}
                    />
                  )}
                  <JobsEmptyStates
                    data={data}
                    filteredCount={filtered.length}
                    loading={loading}
                    searchPending={searchPending}
                    error={error || searchError}
                    filters={filters}
                    locationOptions={locationOptions}
                    onOpenView={openView}
                    onSelectLocationScope={(scope) => {
                      setFilters({ ...filters, locationScope: scope });
                      setPage(1);
                    }}
                    onRelaxFilters={(nextFilters) => {
                      setFilters(nextFilters);
                      setPage(1);
                    }}
                  />
                </div>
              </>
            )}

            {visibleGroups.length > 0 && !searchPending && (
              <ResultsPagination page={currentPage} pageSize={pageSize} total={groups.length} grouped={groupCompanies} position="bottom" onPageChange={changePage} onPageSizeChange={changePageSize} />
            )}

            <details className="help-fold">
              <summary>
                <Info size={14} />
                <span>筛选与阅读说明</span>
                <ChevronDown size={14} />
              </summary>
              <div className="help-fold-body">
                <p>{({
                  newest: '当前按来源发布 / 收录时间从新到旧排列，日期不明确的排在最后。',
                  deadline_asc: '当前按截止时间由近到远排列，已截止和未写截止日期的排在后面。',
                  salary_desc: '当前按写明的薪资从高到低排列，未写薪资的排在后面。',
                  reputation_desc: '当前按企业体验参考分排列，没有参考分的按发布时间排在后面。',
                  employer_intent_desc: '当前按你对企业的意向评分排列，未评分的按发布时间排在后面。',
                } as Record<string, string>)[filters.sort]}查看详情或投递入口后标为已读，内容更新后重新提示未读。表格可左右滑动。</p>
                <p>合并仅折叠同名企业、同届别、同招聘类型的信息，提前批、春招、秋招等明确批次分开展示；届别未写明的只与同样未写明的合并并标注。所有岗位和来源均保留，每组显示最新一条，其余可展开逐条投递或收藏。</p>
              </div>
            </details>
          </section>
          <div className="plan-desktop">
            {splitView && isDesktopSplit ? (
              <JobSplitPreview
                selected={selected}
                fallbackJob={splitFallbackJob}
                detailLoading={detailLoading}
                detailError={detailError}
                personal={personal}
                ready={ready}
                now={now}
                currentIndex={selectedIndex}
                totalCount={detailNavIds ? detailNavIds.length : groupCompanies ? groups.length : filtered.length}
                siblingJobs={splitGroupJobs}
                initialChannelKey={initialChannelKey}
                onSelectJob={openDetailFromList}
                onSelectSibling={selectSiblingJob}
                onNavigate={navigateDetail}
                onToggle={toggle}
                onStageChange={changeStage}
                onRead={markRead}
                onExpandFull={(job) => {
                  if (!selected || selected.id !== job.id) {
                    void openDetail(job);
                  }
                  setSplitFullOpen(true);
                }}
                onCloseSplit={closeSplitView}
              />
            ) : !agendaCollapsed ? (
              <ActionRail
                indexReady={agendaIndexReady}
                isPreview={agendaIsPreview}
                isPartial={agendaIsPartial}
                onRetry={() => void refresh()}
                coverage={coverage}
                jobs={agendaJobs}
                personal={personal}
                city={filters.city}
                now={now}
                ready={ready && agendaIndexReady}
                onDetail={(job) => void openDetail(job)}
                onView={openView}
                onCollapse={toggleAgendaCollapsed}
              />
            ) : null}
          </div>
        </div>
        )}
      </main>


      <Sheet open={mobileFilterOpen} onOpenChange={setMobileFilterOpen}>
        <SheetContent side="left" className="mobile-filter-sheet">
          <SheetHeader className="detail-header">
            <SheetTitle>筛选条件</SheetTitle>
            <SheetDescription>
              调整筛选后立即生效，关闭即可浏览岗位
            </SheetDescription>
          </SheetHeader>
          <div className="mobile-filter-scroll">
            <details className="mobile-display-options">
              <summary>显示与排序 · {viewMode === 'table' ? '表格' : cardDensity === 'compact' ? '紧凑卡片' : '标准卡片'}</summary>
              <label className="field">
                <span className="field-label">排序</span>
                <select className="field-select" aria-label="排序方式（筛选面板）" value={filters.sort}
                  onChange={(event) => change('sort', event.target.value as Filters['sort'])}>
                  <option value="newest">最新发布</option>
                  <option value="deadline_asc">即将截止优先</option>
                  <option value="salary_desc">薪资从高到低</option>
                  {(filterFacts.hasReputationScores || filters.sort === 'reputation_desc') && <option value="reputation_desc">企业体验参考优先</option>}
                  <option value="employer_intent_desc">我的企业意向优先</option>
                </select>
              </label>
              <div className="field">
                <span className="field-label">显示方式</span>
                <fieldset className="seg seg-block" aria-label="显示方式（筛选面板）">
                  <button type="button" aria-pressed={viewMode === 'cards'} onClick={() => setViewMode('cards')}>卡片</button>
                  <button type="button" aria-pressed={viewMode === 'table'} onClick={() => setViewMode('table')}>表格</button>
                </fieldset>
              </div>
              {viewMode === 'cards' && (
                <div className="field">
                  <span className="field-label">卡片密度</span>
                  <fieldset className="seg seg-block" aria-label="卡片密度（筛选面板）">
                    <button type="button" aria-pressed={cardDensity === 'standard'} onClick={() => changeCardDensity('standard')}>标准</button>
                    <button type="button" aria-pressed={cardDensity === 'compact'} onClick={() => changeCardDensity('compact')}>紧凑</button>
                  </fieldset>
                </div>
              )}
              <label className="check-row">
                <input type="checkbox" checked={groupCompanies} onChange={(event) => { setGroupCompanies(event.target.checked); setPage(1); }} />
                <span>合并同企业</span>
              </label>
            </details>
            <FilterSidebar
              className="mobile-filter-panel"
              filters={filters}
              data={data}
              years={years}
              facts={filterFacts}
              cityCounts={cityCounts}
              ready={ready}
              onChange={handleFilterChange}
              onReset={handleResetFilters}
              onExport={exportPersonal}
              onImport={triggerFilePicker}
            />
          </div>
          <div className="mobile-filter-footer">
            <button type="button" className="btn btn-primary" onClick={() => {
              setMobileFilterOpen(false);
              document.getElementById('opportunities')?.scrollIntoView({ block: 'start' });
            }}>
              {data && !searchPending && !searchError ? `查看 ${filtered.length} 条结果` : '查看结果'}
            </button>
          </div>
        </SheetContent>
      </Sheet>

      <Sheet open={mobileAgendaOpen} onOpenChange={setMobileAgendaOpen}>
        <SheetContent side="right" className="mobile-agenda-sheet" initialFocus={agendaTitleRef}>
          <SheetHeader className="detail-header">
            <SheetTitle ref={agendaTitleRef} tabIndex={-1}>校园日程</SheetTitle>
            <SheetDescription>
              按举办地点筛选 · 北京时间
            </SheetDescription>
          </SheetHeader>
          <div className="mobile-agenda-scroll">
            {mobileAgendaOpen && (
              <ActionRail
                indexReady={agendaIndexReady}
                isPreview={agendaIsPreview}
                isPartial={agendaIsPartial}
                onRetry={() => void refresh()}
                coverage={coverage}
                jobs={agendaJobs}
                personal={personal}
                city={filters.city}
                now={now}
                ready={ready && agendaIndexReady}
                onDetail={(job) => {
                  setMobileAgendaOpen(false);
                  void openDetail(job);
                }}
                onView={(view) => {
                  setMobileAgendaOpen(false);
                  openView(view);
                }}
              />
            )}
          </div>
        </SheetContent>
      </Sheet>

      {(splitView && isDesktopSplit && filters.view !== 'companies' && !splitFullOpen ? null : selected) ? (
        <Suspense fallback={null}>
          <LazyDetailDrawer
            selected={splitView && isDesktopSplit && filters.view !== 'companies' && !splitFullOpen ? null : selected}
            filters={filters}
            city={workCities}
            now={now}
            personal={personal}
            ready={ready}
            detailLoading={detailLoading}
            detailError={detailError}
            currentIndex={selectedIndex}
            totalCount={detailNavIds ? detailNavIds.length : groupCompanies ? groups.length : filtered.length}
            onNavigate={navigateDetail}
            siblingJobs={selectedGroupJobs}
            onSelectJob={selectSiblingJob}
            initialChannelKey={initialChannelKey}
            focusChannelsNonce={focusChannelsNonce}
            onClose={() => {
              if (splitFullOpen) {
                setSplitFullOpen(false);
              } else {
                closeDetail();
              }
            }}
            onRead={markRead}
            onReadChange={setRead}
            onToggle={toggle}
            onCopy={copyJob}
            setNotice={setNotice}
            onPersonalSave={(job, patch, expected) => save((latest) => patchPersonalRecord(latest, job, patch, new Date().toISOString(), expected))}
          />
        </Suspense>
      ) : null}

      {showBackTop && (
        <button
          type="button"
          className="back-to-top-btn"
          onClick={returnToResults}
          aria-label="回到列表顶部"
          title="回到列表顶部"
        >
          <ArrowUp size={15} />
          <span>顶部</span>
        </button>
      )}

      {importPreview ? (
        <Suspense fallback={null}>
          <LazyBackupImportSheet
            importPreview={importPreview}
            importing={importing}
            personal={personal}
            employerRecords={employerRecords}
            allJobs={allJobs}
            onClose={() => setImportPreview(null)}
            onExport={exportPersonal}
            onConfirm={(preferImported) => void confirmImport(preferImported)}
          />
        </Suspense>
      ) : null}

      {sourceOpen ? (
        <Suspense fallback={null}>
          <LazySourceStatusSheet
            open={sourceOpen}
            onOpenChange={setSourceOpen}
            data={data}
          />
        </Suspense>
      ) : null}

      <CommandPalette
        workspace="jobs"
        open={cmdOpen}
        onOpenChange={setCmdOpen}
        jobs={allJobs}
        onSelectJob={(job) => openDetailFromList(job)}
        onApplyCity={(city) => {
          handleFilterChange('workCities', [city]);
        }}
        onApplySearch={(q) => {
          if (filters.view === 'companies') {
            setFilters((prev) => ({ ...prev, view: 'all', query: q }));
            setPage(1);
          } else {
            updateQuery(q, true);
          }
        }}
        onSwitchView={(v) => openView(v as Filters['view'])}
        onExportBackup={exportPersonal}
        onImportBackup={triggerFilePicker}
      />

      <ShortcutsDialog />

      <BottomTabBar
        workspace="jobs"
        activeView={filters.view}
        onOpenView={openView}
        hasData={!!data}
        pendingCount={personalCounts.pending}
        trackingCount={personalCounts.tracking}
      />
    </>
  );
}
