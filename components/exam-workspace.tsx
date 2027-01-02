'use client';

import '@/app/exams.css';
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CalendarClock,
  ChevronLeft,
  ChevronRight,
  Command,
  Download,
  Radar,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Upload,
  X,
} from 'lucide-react';
import {
  DEFAULT_EXAM_FILTERS,
  evaluateExamPositionEligibility,
  EXAM_PERSONAL_STORAGE,
  filterExams,
  flattenAndFilterExamPositions,
  formatExamUrl,
  getTrackStageInfo,
  isExamProfileActive,
  parseExamUrl,
  validateExamPersonal,
} from '@/lib/exams';
import type {
  ExamAnnouncement,
  ExamFilters,
  ExamTrackStatus,
  FlattenedExamPosition,
} from '@/lib/exams';
import { ExamCard } from '@/components/exam-card';
import { ExamDetailDrawer } from '@/components/exam-detail-drawer';
import { ExamProfilePanel } from '@/components/exams/exam-profile-panel';
import {
  buildActiveExamFilters,
  ExamFilterSidebar,
} from '@/components/exams/exam-filter-sidebar';
import { ExamPositionTable } from '@/components/exams/exam-position-table';
import { ExamTrackerBoard } from '@/components/exams/exam-tracker-board';
import { ExamSourcesSheet } from '@/components/exams/exam-sources-sheet';
import { ShortcutsDialog } from '@/components/shortcuts-dialog';
import { BottomTabBar } from '@/components/bottom-tab-bar';
import { WorkspaceSwitch } from '@/components/workspace-switch';
import { PersonalReminders } from '@/components/personal-reminders';
import { FeedSubscribePopover } from '@/components/feed-subscribe-popover';
import { ThemeToggle } from '@/components/theme-toggle';
import { CommandPalette } from '@/components/command-palette';
import { StatusButton } from '@/components/jobs/app-header';
import { formatMonthDay } from '@/components/exam-ui';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { useToast } from '@/components/toast-provider';
import { useExamSnapshot } from '@/hooks/use-exam-snapshot';
import { useExamPersonal } from '@/hooks/use-exam-personal';
import { useBackup } from '@/hooks/use-backup';
import { report } from '@/lib/rum';

const LazyBackupImportSheet = lazy(() =>
  import('@/components/backup-import-sheet').then((m) => ({
    default: m.BackupImportSheet,
  })),
);

const PAGE_SIZE = 20;

const SORT_OPTIONS: [ExamFilters['sort'], string][] = [
  ['smart', '报名中优先'],
  ['published', '最新发布'],
  ['reg_end', '报名截止最近'],
  ['headcount', '招录人数最多'],
];

interface Milestone {
  exam: ExamAnnouncement;
  date: string;
  type: string;
  tone: 'urgent' | 'active' | 'info';
}

export function ExamWorkspace() {
  const { toast } = useToast();
  const setNotice = useCallback(
    (msg: string) => {
      if (msg) toast(msg);
    },
    [toast],
  );
  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(EXAM_PERSONAL_STORAGE);
      if (raw) validateExamPersonal(JSON.parse(raw));
    } catch {
      toast({ message: '本地考编记录格式异常，已重置为默认状态', tone: 'error' });
    }
  }, [toast]);
  const [selectedExam, setSelectedExam] = useState<ExamAnnouncement | null>(null);
  const [focusedRowId, setFocusedRowId] = useState<string | null>(null);
  const [linkedExamId, setLinkedExamId] = useState<string | null>(null);
  const [sourceOpen, setSourceOpen] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);
  const [nowMs, setNowMs] = useState(0);
  const [savedSubTab, setSavedSubTab] = useState<'announcements' | 'candidates' | 'hidden'>('announcements');
  const [page, setPage] = useState(1);

  useEffect(() => {
    const initTimer = window.setTimeout(() => {
      setNowMs(Date.now());
      const params = new URLSearchParams(window.location.search);
      const rawPos = params.get('pos');
      setFocusedRowId(rawPos && /^[\w:-]{1,96}$/.test(rawPos) ? rawPos : null);
      const urlState = parseExamUrl(window.location.search);
      setLinkedExamId(urlState.examId || null);
      if (urlState.page && urlState.page > 1) {
        setPage(urlState.page);
      }
    }, 0);
    const t = window.setInterval(() => setNowMs(Date.now()), 60_000);
    return () => {
      window.clearTimeout(initTimer);
      window.clearInterval(t);
    };
  }, []);

  function changePage(next: number) {
    setPage(next);
    const start = document.getElementById('exam-page-start');
    start?.focus({ preventScroll: true });
    start?.scrollIntoView({ block: 'start' });
  }

  const resetPage = useCallback(() => setPage(1), []);

  const {
    hydrated,
    profile,
    filters,
    setFilters,
    personal,
    updateProfile,
    clearProfile,
    updateFilters,
    resetFilters,
    updatePersonalRecord,
    toggleSaveExam,
    toggleHideExam,
    cleanupStalePositions,
    toggleCity,
    toggleCandidate,
    savedCount,
    trackedCount,
    hiddenCount,
  } = useExamPersonal({ onNotice: setNotice, onPageReset: resetPage });

  const needsEagerPositions =
    filters.view === 'positions' ||
    (filters.view === 'saved' && savedSubTab === 'candidates') ||
    Boolean(filters.query.trim()) ||
    Boolean(focusedRowId) ||
    profile.onlyMatchProfile ||
    isExamProfileActive(profile) ||
    Object.values(personal).some((rec) => (rec.savedPositionIds?.length || 0) > 0);

  const {
    snapshot,
    loading,
    positionsLoading,
    positionsReady,
    positionsError,
    error,
    today,
    reload,
    retryPositions,
    ensurePositionsLoaded,
    allExams,
    activeExamCount,
    endedExamCount,
    freshnessMeta,
  } = useExamSnapshot({ onNotice: setNotice, eagerPositions: needsEagerPositions });

  useEffect(() => {
    if (filters.query.trim()) {
      ensurePositionsLoaded();
    }
  }, [filters.query, ensurePositionsLoaded]);

  const [searchDraft, setSearchDraft] = useState('');
  const [searchBase, setSearchBase] = useState(filters.query);
  if (searchBase !== filters.query) {
    setSearchBase(filters.query);
    setSearchDraft(filters.query);
  }

  useEffect(() => {
    if (!linkedExamId || allExams.length === 0) return;
    if (selectedExam?.id === linkedExamId) return;
    const found = allExams.find((ex) => ex.id === linkedExamId);
    if (!found) return;
    const timer = window.setTimeout(() => {
      setSelectedExam(found);
      if (!personal[found.id]?.readAt) {
        updatePersonalRecord(found.id, { readAt: new Date().toISOString() });
      }
    }, 0);
    return () => window.clearTimeout(timer);
  }, [linkedExamId, allExams, selectedExam?.id, personal, updatePersonalRecord]);

  useEffect(() => {
    if (!hydrated || typeof window === 'undefined') return;
    const newQuery = formatExamUrl({ filters, examId: linkedExamId, page });
    if (window.location.search !== newQuery) {
      window.history.replaceState(
        window.history.state,
        '',
        `${window.location.pathname}${newQuery}${window.location.hash}`,
      );
    }
  }, [hydrated, filters, linkedExamId, page]);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onPopState = (event: PopStateEvent) => {
      const urlState = parseExamUrl(window.location.search);
      setFilters((prev) => ({
        ...prev,
        query: '',
        cities: DEFAULT_EXAM_FILTERS.cities,
        stage: DEFAULT_EXAM_FILTERS.stage,
        category: DEFAULT_EXAM_FILTERS.category,
        bianzhi: DEFAULT_EXAM_FILTERS.bianzhi,
        subject: DEFAULT_EXAM_FILTERS.subject,
        noticeRole: DEFAULT_EXAM_FILTERS.noticeRole,
        unlimitedMajorOnly: DEFAULT_EXAM_FILTERS.unlimitedMajorOnly,
        freshGradOnly: DEFAULT_EXAM_FILTERS.freshGradOnly,
        view: DEFAULT_EXAM_FILTERS.view,
        sort: DEFAULT_EXAM_FILTERS.sort,
        ...urlState.filters,
      }));
      setSearchDraft(urlState.filters?.query || '');
      setPage(urlState.page || 1);
      const nextExamId =
        event.state?.overlay === 'exam'
          ? urlState.examId || event.state.examId || null
          : urlState.examId || null;
      setLinkedExamId(nextExamId);
      if (!nextExamId) {
        setSelectedExam(null);
        setFocusedRowId(null);
      } else {
        const found = allExams.find((ex) => ex.id === nextExamId);
        if (found) setSelectedExam(found);
      }
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, [allExams, setFilters]);

  const openExam = useCallback(
    (exam: ExamAnnouncement, pushHistory = true, focusRowId?: string) => {
      report('event', 'open_detail');
      setSelectedExam(exam);
      setFocusedRowId(focusRowId ?? null);
      setLinkedExamId(exam.id);
      if (typeof window !== 'undefined' && pushHistory) {
        const newQuery = formatExamUrl({ filters, examId: exam.id, page });
        const newUrl = `${window.location.pathname}${newQuery}${window.location.hash}`;
        if (window.history.state?.overlay === 'exam') {
          window.history.replaceState({ overlay: 'exam', examId: exam.id, posId: focusRowId ?? null }, '', newUrl);
        } else {
          window.history.pushState({ overlay: 'exam', examId: exam.id, posId: focusRowId ?? null }, '', newUrl);
        }
      }
      if (!personal[exam.id]?.readAt) {
        updatePersonalRecord(exam.id, { readAt: new Date().toISOString() });
      }
    },
    [filters, page, personal, updatePersonalRecord],
  );

  const switchView = useCallback(
    (nextView: ExamFilters['view']) => {
      if (nextView === filters.view) return;
      const nextFilters = { ...filters, view: nextView };
      updateFilters({ view: nextView });
      window.scrollTo(0, 0);
      if (typeof window !== 'undefined') {
        const newQuery = formatExamUrl({ filters: nextFilters, examId: linkedExamId, page: 1 });
        window.history.pushState(
          { view: nextView },
          '',
          `${window.location.pathname}${newQuery}${window.location.hash}`,
        );
      }
    },
    [filters, linkedExamId, updateFilters],
  );

  const closeExam = useCallback(() => {
    if (typeof window !== 'undefined' && window.history.state?.overlay === 'exam') {
      window.history.back();
      return;
    }
    setSelectedExam(null);
    setFocusedRowId(null);
    setLinkedExamId(null);
  }, []);
  const {
    fileRef,
    triggerFilePicker,
    importPreview,
    setImportPreview,
    importing,
    exportPersonal,
    importPersonal,
    confirmImport,
  } = useBackup({ onNotice: setNotice });

  const searchInputRef = useRef<HTMLInputElement>(null);
  const searchDebounceTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const searchReportTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const handleResetFilters = useCallback(() => {
    clearTimeout(searchDebounceTimer.current);
    setSearchDraft('');
    resetFilters();
  }, [resetFilters]);

  useEffect(
    () => () => {
      clearTimeout(searchDebounceTimer.current);
      clearTimeout(searchReportTimer.current);
    },
    [],
  );

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.isContentEditable ||
          Boolean(target.closest('input, textarea, select, [contenteditable="true"]')))
      ) {
        return;
      }
      event.preventDefault();
      searchInputRef.current?.focus();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const flushSearchQuery = useCallback(
    (value: string) => {
      clearTimeout(searchDebounceTimer.current);
      updateFilters({ query: value });
    },
    [updateFilters],
  );

  const handleSearchInput = useCallback(
    (value: string) => {
      setSearchDraft(value);
      clearTimeout(searchDebounceTimer.current);
      searchDebounceTimer.current = setTimeout(() => {
        updateFilters({ query: value });
      }, 200);
      clearTimeout(searchReportTimer.current);
      if (value.trim()) {
        searchReportTimer.current = setTimeout(() => report('event', 'search'), 300);
      }
    },
    [updateFilters],
  );

  const closeSources = useCallback(() => setSourceOpen(false), []);

  const filteredExams = useMemo(
    () => filterExams(allExams, filters, profile, personal, today || undefined),
    [allExams, filters, profile, personal, today],
  );
  const announcementExams = useMemo(
    () =>
      filters.view === 'announcements'
        ? filteredExams
        : filterExams(
            allExams,
            { ...filters, view: 'announcements' },
            profile,
            personal,
            today || undefined,
          ),
    [allExams, filters, filteredExams, profile, personal, today],
  );
  const estimatedPositionCount = useMemo(
    () =>
      announcementExams.reduce(
        (sum, ex) => sum + (ex.positions?.length ?? ex.parsed_position_count ?? 0),
        0,
      ),
    [announcementExams],
  );
  const hasParsedPositionMeta = useMemo(
    () => allExams.some((ex) => ex.positions !== undefined || ex.parsed_position_count !== undefined),
    [allExams],
  );
  const fallbackPositionCount =
    estimatedPositionCount > 0 || hasParsedPositionMeta
      ? estimatedPositionCount
      : snapshot?.total_positions ?? 0;
  const flattenedPositions = useMemo(
    () =>
      positionsReady
        ? flattenAndFilterExamPositions(allExams, filters, profile, today || undefined)
        : [],
    [positionsReady, allExams, filters, profile, today],
  );

  const { validPositionRowIds, candidateRows, staleCandidateCount } = useMemo(() => {
    const validIds = new Set<string>();
    const cands: FlattenedExamPosition[] = [];
    if (!positionsReady) {
      return { validPositionRowIds: validIds, candidateRows: cands, staleCandidateCount: 0 };
    }
    for (const exam of allExams) {
      const savedSet = new Set(personal[exam.id]?.savedPositionIds || []);
      for (const pos of exam.positions || []) {
        validIds.add(pos.row_id);
        if (savedSet.has(pos.row_id)) {
          cands.push({
            ...pos,
            exam_title: exam.title,
            exam,
            eligibility: evaluateExamPositionEligibility(pos, profile),
          });
        }
      }
    }
    let stale = 0;
    if (allExams.length > 0 && positionsReady) {
      for (const rec of Object.values(personal)) {
        for (const id of rec.savedPositionIds || []) {
          if (!validIds.has(id)) stale += 1;
        }
      }
    }
    return { validPositionRowIds: validIds, candidateRows: cands, staleCandidateCount: stale };
  }, [allExams, personal, profile, positionsReady]);

  const savedAnnouncementExams = useMemo(
    () => filteredExams.filter((ex) => personal[ex.id]?.saved && !personal[ex.id]?.hidden),
    [filteredExams, personal],
  );
  const hiddenExams = useMemo(
    () => allExams.filter((ex) => Boolean(personal[ex.id]?.hidden)),
    [allExams, personal],
  );

  const milestones = useMemo<Milestone[]>(() => {
    if (!today) return [];
    const prioritizedIds = new Set<string>();
    const candidateExams: { exam: ExamAnnouncement; priority: number }[] = [];
    for (const ex of allExams) {
      const rec = personal[ex.id];
      if (rec?.saved || (rec?.status && rec.status !== 'none')) {
        prioritizedIds.add(ex.id);
        candidateExams.push({ exam: ex, priority: 0 });
      }
    }
    for (const ex of filteredExams) {
      if (!prioritizedIds.has(ex.id)) {
        candidateExams.push({ exam: ex, priority: 1 });
      }
    }

    const items: (Milestone & { priority: number })[] = [];
    for (const { exam: ex, priority } of candidateExams) {
      const s = ex.schedule;
      if (s.reg_end && ['registering', 'closing_soon', 'upcoming'].includes(ex.stage)) {
        items.push({
          exam: ex,
          date: s.reg_end,
          type: '报名截止',
          tone: ex.stage === 'closing_soon' ? 'urgent' : 'active',
          priority,
        });
      }
      if (s.payment_end) {
        items.push({ exam: ex, date: s.payment_end, type: '缴费截止', tone: 'urgent', priority });
      }
      if (s.admit_card_start) {
        items.push({ exam: ex, date: s.admit_card_start, type: '准考证打印', tone: 'info', priority });
      }
      if (s.written_exam_date) {
        items.push({ exam: ex, date: s.written_exam_date, type: '笔试', tone: 'info', priority });
      }
      if (s.interview_date) {
        items.push({ exam: ex, date: s.interview_date, type: '面试', tone: 'info', priority });
      }
    }
    return items
      .filter((m) => m.date.slice(0, 10) >= today)
      .sort((a, b) => (a.priority !== b.priority ? a.priority - b.priority : a.date.localeCompare(b.date)))
      .slice(0, 10);
  }, [allExams, filteredExams, personal, today]);

  const profileActive = isExamProfileActive(profile);

  const activeFilters = buildActiveExamFilters(filters, toggleCity, updateFilters);

  const isPositionListView =
    filters.view === 'positions' || (filters.view === 'saved' && savedSubTab === 'candidates');
  const countReady = isPositionListView ? positionsReady : Boolean(snapshot);
  const savedCandidateIdCount = useMemo(
    () =>
      Object.values(personal).reduce((sum, rec) => sum + (rec.savedPositionIds?.length || 0), 0),
    [personal],
  );

  const activeExamList =
    filters.view === 'saved'
      ? savedSubTab === 'hidden'
        ? hiddenExams
        : savedAnnouncementExams
      : filteredExams;
  const listLength =
    filters.view === 'positions'
      ? flattenedPositions.length
      : filters.view === 'saved' && savedSubTab === 'candidates'
        ? candidateRows.length
        : activeExamList.length;
  const totalPages = Math.max(1, Math.ceil(listLength / PAGE_SIZE));
  const currentPage = Math.min(page, totalPages);
  const pagedExams = activeExamList.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);
  const pagedPositions = flattenedPositions.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);

  const handleChangeTrackStatus = useCallback(
    (examId: string, status: ExamTrackStatus) => {
      updatePersonalRecord(examId, {
        status,
        saved: status !== 'none' ? true : personal[examId]?.saved,
      });
      if (status !== 'none') {
        setNotice(`报考进度：${getTrackStageInfo(status)?.label ?? status}`);
      }
    },
    [personal, setNotice, updatePersonalRecord],
  );

  const navTabs: { key: ExamFilters['view']; label: string; count: number | string }[] = [
    { key: 'announcements', label: '招考公告', count: announcementExams.length },
    {
      key: 'positions',
      label: '职位库',
      count:
        positionsError && !positionsReady
          ? '—'
          : !positionsReady && snapshot
            ? fallbackPositionCount
            : flattenedPositions.length,
    },
    { key: 'saved', label: '我的收藏', count: savedCount },
    { key: 'tracker', label: '报考进度', count: trackedCount },
  ];

  return (
    <>
      <header className="app-bar">
        <div className="app-bar-inner">
          <div className="brand-mark">
            <Radar size={26} />
            <div className="brand-text">
              <strong>职讯雷达</strong>
              <small>考公考编工作台</small>
            </div>
          </div>

          <WorkspaceSwitch active="exams" />

          <nav className="app-nav" aria-label="考编工作台导航">
            {navTabs.map((t) => (
              <button
                key={t.key}
                type="button"
                className="app-nav-item"
                aria-current={filters.view === t.key ? 'page' : undefined}
                onClick={() => switchView(t.key)}
              >
                {t.label}{' '}
                <span className="app-nav-count">{snapshot ? t.count : '—'}</span>
              </button>
            ))}
          </nav>

          <div className="app-bar-actions">
            <button
              type="button"
              className="btn btn-secondary btn-sm cmdk-trigger-btn"
              onClick={() => setCmdOpen(true)}
              aria-label="打开全局快捷命令与检索（Ctrl+K）"
              title="全局检索与操作（⌘K / Ctrl+K）"
            >
              <Command size={13} />
              <span>速查</span>
              <kbd className="kbd">⌘K</kbd>
            </button>
            <PersonalReminders
              now={nowMs}
              exams={allExams}
              examPersonal={personal}
              onSelectExam={(ex) => openExam(ex)}
            />
            <FeedSubscribePopover />
            <StatusButton
              hasData={Boolean(snapshot)}
              loading={loading || positionsLoading}
              stale={Boolean(freshnessMeta?.stale)}
              lastSuccessAt={snapshot?.last_success_at || snapshot?.generated_at}
              progressiveProgress={null}
              onClick={() => setSourceOpen(true)}
            />
            <ThemeToggle />
            <button
              type="button"
              className="icon-btn"
              aria-label="刷新考编数据"
              title="刷新考编数据"
              onClick={reload}
              disabled={loading}
            >
              <RefreshCw size={14} className={loading ? 'spinning' : ''} />
            </button>
          </div>
        </div>
        {(loading || positionsLoading) && (
          <div className="app-bar-progress" aria-hidden="true">
            <div className="app-bar-progress-fill is-indeterminate" />
          </div>
        )}
      </header>

      <main className="page">
        <div className="exw">
          {/* ---------- Compact Summary Header ---------- */}
          <header className="exw-head">
            <div className="exw-head-text">
              <h1 className="exw-title">考公考编</h1>
              <p className="exw-eyebrow">山东省 16 地市 · 国考省考 · 事业编 · 选调 · 教招医疗</p>
            </div>
            <div className="exw-stats">
              <div className="exw-stat">
                <strong>{snapshot ? activeExamCount : '—'}</strong>
                <span>在招公告</span>
              </div>
              <div className="exw-stat">
                <strong>{snapshot ? snapshot.total_positions : '—'}</strong>
                <span>岗位明细</span>
              </div>
              <div className={`exw-stat is-meta${freshnessMeta?.stale ? ' is-stale' : ''}`}>
                <strong>{freshnessMeta ? freshnessMeta.label : '—'}</strong>
                <span>{freshnessMeta?.stale ? '数据可能过期' : '更新状态'}</span>
              </div>
            </div>
            <div className="exw-head-actions">
              <input
                ref={fileRef}
                type="file"
                accept="application/json,.json"
                hidden
                onChange={(e) => void importPersonal(e.target.files?.[0])}
              />
              <button
                type="button"
                className="exw-icon-btn"
                aria-label="导出个人记录备份"
                title="导出个人记录备份（含考编与求职记录）"
                onClick={exportPersonal}
              >
                <Download size={15} />
              </button>
              <button
                type="button"
                className="exw-icon-btn"
                aria-label="导入个人记录备份"
                title="导入恢复个人记录备份"
                onClick={triggerFilePicker}
              >
                <Upload size={15} />
              </button>
            </div>
          </header>

          {/* ---------- Eligibility profile ---------- */}
          <ExamProfilePanel
            profile={profile}
            onUpdateProfile={updateProfile}
            onClearProfile={clearProfile}
          />

          {/* ---------- Toolbar ---------- */}
          <div className="exw-toolbar">
            <div className="exw-search">
          <Search size={16} />
          <input
            ref={searchInputRef}
            type="search"
            enterKeyHint="search"
            aria-label="搜索公告、单位、岗位或专业"
            placeholder="搜索公告、单位、岗位或专业"
            value={searchDraft}
            onChange={(e) => handleSearchInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                flushSearchQuery(searchDraft);
                e.currentTarget.blur();
              }
            }}
          />
          {searchDraft && (
            <button
              type="button"
              aria-label="清空搜索"
              onClick={() => {
                setSearchDraft('');
                flushSearchQuery('');
              }}
            >
              <X size={14} />
            </button>
          )}
        </div>
        <Select
          value={filters.sort}
          onValueChange={(v) => updateFilters({ sort: v as ExamFilters['sort'] })}
        >
          <SelectTrigger className="exw-select-trigger" aria-label="排序">
            <SelectValue>
              {SORT_OPTIONS.find(([v]) => v === filters.sort)?.[1] ?? SORT_OPTIONS[0][1]}
            </SelectValue>
          </SelectTrigger>
          <SelectContent align="end">
            {SORT_OPTIONS.map(([v, label]) => (
              <SelectItem key={v} value={v}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <button
          type="button"
          className="btn btn-secondary btn-sm exw-filter-toggle"
          aria-expanded={filtersOpen}
          onClick={() => setFiltersOpen((v) => !v)}
        >
          <SlidersHorizontal size={14} />
          筛选{activeFilters.length > 0 ? ` · ${activeFilters.length}` : ''}
        </button>
      </div>

      <div className="exw-layout">
        {/* ---------- Filters ---------- */}
        <ExamFilterSidebar
          filters={filters}
          filtersOpen={filtersOpen}
          activeFilterCount={activeFilters.length}
          resultCount={countReady ? listLength : undefined}
          onCloseMobile={() => setFiltersOpen(false)}
          onToggleCity={toggleCity}
          onUpdateFilters={updateFilters}
          onResetFilters={handleResetFilters}
          onExport={exportPersonal}
          onImport={triggerFilePicker}
        />

        {/* ---------- Results ---------- */}
        <section className="exw-results" id="exam-results" aria-label="检索结果">
          {error && (
            <div className="exw-alert">
              <span>{error}</span>
              <button type="button" className="btn btn-secondary btn-sm" onClick={reload}>
                重试
              </button>
            </div>
          )}

          {filters.view === 'announcements' && milestones.length > 0 && (
            <section className="exw-upcoming" aria-label="近期考务节点">
              <div className="exw-upcoming-head">
                <h2>
                  <CalendarClock size={15} />
                  近期考务节点
                </h2>
              </div>
              <div className="exw-upcoming-list">
                {milestones.map((m) => (
                  <button
                    key={`${m.exam.id}-${m.type}-${m.date}`}
                    type="button"
                    className={`exw-up is-${m.tone}`}
                    onClick={() => openExam(m.exam)}
                  >
                    <span className="exw-up-date">
                      <b>{formatMonthDay(m.date)}</b>
                      <small>{m.type}</small>
                    </span>
                    <span className="exw-up-title">{m.exam.title}</span>
                  </button>
                ))}
              </div>
            </section>
          )}

          {filters.view === 'saved' && (
            <div className="exw-tabs" role="tablist" aria-label="收藏子视图" style={{ marginBottom: 12 }}>
              <button
                type="button"
                role="tab"
                aria-selected={savedSubTab === 'announcements'}
                className={`exw-tab${savedSubTab === 'announcements' ? ' is-on' : ''}`}
                onClick={() => {
                  setSavedSubTab('announcements');
                  setPage(1);
                }}
              >
                <span>收藏公告</span>
                <span className="exw-tab-count">{savedAnnouncementExams.length}</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={savedSubTab === 'candidates'}
                className={`exw-tab${savedSubTab === 'candidates' ? ' is-on' : ''}`}
                onClick={() => {
                  setSavedSubTab('candidates');
                  setPage(1);
                }}
              >
                <span>候选岗位</span>
                <span className="exw-tab-count">
                  {positionsReady ? candidateRows.length : savedCandidateIdCount}
                </span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={savedSubTab === 'hidden'}
                className={`exw-tab${savedSubTab === 'hidden' ? ' is-on' : ''}`}
                onClick={() => {
                  setSavedSubTab('hidden');
                  setPage(1);
                }}
              >
                <span>已隐藏</span>
                <span className="exw-tab-count">{hiddenCount}</span>
              </button>
            </div>
          )}

          {filters.view !== 'tracker' && (
            <div id="exam-page-start" tabIndex={-1} className="exw-results-head">
              <p className="exw-count">
                共 <strong>{countReady ? listLength : '—'}</strong>{' '}
                {isPositionListView ? '个岗位' : '条公告'}
                {profile.onlyMatchProfile && <span className="exw-muted"> · 已按我的条件过滤</span>}
              </p>
              {activeFilters.length > 0 && (
                <div className="exw-active-filters">
                  {activeFilters.map((f) => (
                    <button key={f.key} type="button" className="exw-active-chip" onClick={f.clear}>
                      {f.label}
                      <X size={12} />
                    </button>
                  ))}
                  <button type="button" className="text-btn" onClick={handleResetFilters}>
                    清除
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Announcements & saved announcements / hidden */}
          {(filters.view === 'announcements' || (filters.view === 'saved' && savedSubTab !== 'candidates')) &&
            (loading && !snapshot ? (
              <div className="exw-skeleton-list" aria-label="加载中">
                {[0, 1, 2, 3].map((i) => (
                  <div key={i} className="exw-skeleton" />
                ))}
              </div>
            ) : pagedExams.length === 0 ? (
              <div className="exw-empty">
                <p>
                  {filters.view === 'saved'
                    ? savedSubTab === 'hidden'
                      ? '还没有隐藏的公告'
                      : '还没有收藏的公告'
                    : '没有符合条件的公告'}
                </p>
                {activeFilters.length > 0 && (
                  <button type="button" className="btn btn-secondary btn-sm" onClick={handleResetFilters}>
                    清除筛选条件
                  </button>
                )}
              </div>
            ) : (
              <div className="exw-list">
                {pagedExams.map((exam) => (
                  <ExamCard
                    key={exam.id}
                    exam={exam}
                    profile={profile}
                    personal={personal[exam.id]}
                    today={today}
                    onSelect={openExam}
                    onToggleSave={toggleSaveExam}
                    onToggleHide={toggleHideExam}
                  />
                ))}
              </div>
            ))}

          {/* Saved candidate compare */}
          {filters.view === 'saved' && savedSubTab === 'candidates' &&
            (loading && !snapshot ? (
              <div className="exw-skeleton-list" aria-label="加载岗位中">
                {[0, 1, 2].map((i) => (
                  <div key={i} className="exw-skeleton" />
                ))}
              </div>
            ) : !snapshot ? (
              <div className="exw-empty">
                <p>{error || '考公考编数据暂未加载'}</p>
                <button type="button" className="btn btn-secondary btn-sm" onClick={reload}>
                  重试
                </button>
              </div>
            ) : !positionsReady ? (
              positionsError && !positionsLoading ? (
                <div className="exw-empty" role="alert">
                  <p>职位表未加载，公告列表仍可正常查看</p>
                  <p className="exw-muted">{positionsError}</p>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={retryPositions}>
                    点击重试加载职位表
                  </button>
                </div>
              ) : (
                <div className="exw-skeleton-list" aria-label="加载岗位中">
                  {[0, 1, 2].map((i) => (
                    <div key={i} className="exw-skeleton" />
                  ))}
                </div>
              )
            ) : (
              <ExamPositionTable
                variant="candidates"
                rows={candidateRows}
                staleCount={staleCandidateCount}
                onCleanupStale={() => cleanupStalePositions(validPositionRowIds)}
                onSelectExam={(ex, focusRowId) => openExam(ex, true, focusRowId)}
                onToggleCandidate={toggleCandidate}
              />
            ))}

          {/* Positions */}
          {filters.view === 'positions' &&
            (loading && !snapshot ? (
              <div className="exw-skeleton-list" aria-label="加载职位库中">
                {[0, 1, 2, 3].map((i) => (
                  <div key={i} className="exw-skeleton" />
                ))}
              </div>
            ) : !snapshot ? (
              <div className="exw-empty">
                <p>{error || '考公考编数据暂未加载'}</p>
                <button type="button" className="btn btn-secondary btn-sm" onClick={reload}>
                  重试
                </button>
              </div>
            ) : !positionsReady ? (
              positionsError && !positionsLoading ? (
                <div className="exw-empty" role="alert">
                  <p>职位表未加载，公告列表仍可正常查看</p>
                  <p className="exw-muted">{positionsError}</p>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={retryPositions}>
                    点击重试加载职位表
                  </button>
                </div>
              ) : (
                <div className="exw-skeleton-list" aria-label="加载职位库中">
                  {[0, 1, 2, 3].map((i) => (
                    <div key={i} className="exw-skeleton" />
                  ))}
                </div>
              )
            ) : (
              <ExamPositionTable
                variant="workspace"
                rows={pagedPositions}
                profileActive={profileActive}
                personal={personal}
                onSelectExam={(ex, focusRowId) => openExam(ex, true, focusRowId)}
                onToggleCandidate={toggleCandidate}
              />
            ))}

          {/* Tracker */}
          {filters.view === 'tracker' && (
            <ExamTrackerBoard
              allExams={allExams}
              personal={personal}
              trackedCount={trackedCount}
              today={today}
              onSelectExam={openExam}
              onChangeStatus={handleChangeTrackStatus}
              onNotify={setNotice}
            />
          )}

          {filters.view !== 'tracker' && !(filters.view === 'saved' && savedSubTab === 'candidates') && totalPages > 1 && (
            <nav className="exw-pager" aria-label="分页">
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={currentPage <= 1}
                onClick={() => changePage(currentPage - 1)}
              >
                <ChevronLeft size={14} />
                上一页
              </button>
              <span>
                {currentPage} / {totalPages}
              </span>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={currentPage >= totalPages}
                onClick={() => changePage(currentPage + 1)}
              >
                下一页
                <ChevronRight size={14} />
              </button>
            </nav>
          )}

          {filters.view === 'announcements' && filters.stage !== '报名已结束' && endedExamCount > 0 && (
            <div className="exw-archive-bar">
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => updateFilters({ stage: '报名已结束' })}
              >
                查看往期公告（{endedExamCount} 条）
              </button>
            </div>
          )}
        </section>
      </div>

      <ExamDetailDrawer
        exam={selectedExam ? allExams.find((item) => item.id === selectedExam.id) || selectedExam : null}
        exams={filteredExams}
        detailShards={snapshot?.detail_shards}
        profile={profile}
        personal={selectedExam ? personal[selectedExam.id] : undefined}
        focusPositionId={focusedRowId}
        onClose={closeExam}
        onSelectExam={(nextExam) => openExam(nextExam, false)}
        onToggleSave={toggleSaveExam}
        onToggleHide={toggleHideExam}
        onUpdatePersonal={updatePersonalRecord}
        onChangeStatus={handleChangeTrackStatus}
        onNotify={setNotice}
      />

      <ExamSourcesSheet
        open={sourceOpen}
        onClose={closeSources}
        sources={snapshot?.sources || []}
      />

      {importPreview ? (
        <Suspense fallback={null}>
          <LazyBackupImportSheet
            importPreview={importPreview}
            importing={importing}
            examPersonal={personal}
            allJobs={[]}
            onClose={() => setImportPreview(null)}
            onExport={exportPersonal}
            onConfirm={(preferImported) => void confirmImport(preferImported)}
          />
        </Suspense>
      ) : null}

      <CommandPalette
        workspace="exams"
        open={cmdOpen}
        onOpenChange={setCmdOpen}
        exams={allExams}
        onSelectExam={(ex) => openExam(ex)}
        onApplyCity={(city) => {
          updateFilters({ cities: [city] });
        }}
        onApplySearch={(q) => {
          setSearchDraft(q);
          flushSearchQuery(q);
        }}
        onSwitchView={(v) => switchView(v as ExamFilters['view'])}
        onExportBackup={exportPersonal}
        onImportBackup={triggerFilePicker}
      />

      <ShortcutsDialog />

      <BottomTabBar
        workspace="exams"
        activeView={filters.view}
        onSwitchView={switchView}
        savedCount={savedCount}
        trackedCount={trackedCount}
      />
        </div>
      </main>
    </>
  );
}
