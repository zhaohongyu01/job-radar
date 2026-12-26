'use client';

import { useEffect, useMemo, useState } from 'react';
import { Bell, Building2, CalendarDays, Check, ChevronDown, ChevronLeft, ChevronRight, Columns2, List, Plus, X } from 'lucide-react';
import {
  Pagination,
  PaginationContent,
  PaginationItem,
} from '@/components/ui/pagination';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover';
import { selectedWorkCities, UNKNOWN_SECTOR } from '@/lib/jobs';
import type { Filters, Job, Snapshot } from '@/lib/jobs';
import { getSearchSuggestion } from '@/lib/search-suggestions';
import type { CardDensity, ViewMode } from '@/lib/browsing';
import {
  loadRadarPresets,
  RADAR_ACTIVE_PRESET_STORAGE,
  saveRadarPresets,
  type RadarPreset,
} from '@/lib/radar';
import { PAGE_SIZES } from '@/hooks/use-url-sync';

export function ResultsPagination({
  page,
  pageSize,
  total,
  position,
  onPageChange,
  onPageSizeChange,
  grouped = false,
}: {
  page: number;
  pageSize: number;
  total: number;
  grouped?: boolean;
  position: 'top' | 'bottom';
  onPageChange: (page: number) => void;
  onPageSizeChange: (size: number) => void;
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const unit = grouped ? '组' : '条';
  return (
    <div className="pager">
      <div className="pager-size">
        <span id={`page-size-label-${position}`}>每页显示</span>
        <Select
          value={String(pageSize)}
          onValueChange={(value) => {
            const size = Number(value);
            if (PAGE_SIZES.includes(size)) onPageSizeChange(size);
          }}
        >
          <SelectTrigger aria-labelledby={`page-size-label-${position}`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {PAGE_SIZES.map((size) => (
              <SelectItem key={size} value={String(size)}>
                {size} {unit}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <span className="pager-range" aria-live="polite">
          {total
            ? `第 ${(page - 1) * pageSize + 1}–${Math.min(page * pageSize, total)} ${unit} / 共 ${total} ${unit}`
            : `共 0 ${unit}`}
        </span>
      </div>
      {pages > 1 && (
        <Pagination
          className="pager-nav"
          aria-label={position === 'top' ? '招聘结果顶部分页' : '招聘结果底部分页'}
        >
          <PaginationContent>
            <PaginationItem>
              <button
                className="btn btn-secondary btn-sm"
                disabled={page === 1}
                onClick={() => onPageChange(page - 1)}
              >
                <ChevronLeft size={14} /> 上一页
              </button>
            </PaginationItem>
            <PaginationItem>
              {pages <= 500 ? (
                <Select value={String(page)} onValueChange={(value) => onPageChange(Number(value))}>
                  <SelectTrigger
                    className="pager-jump"
                    aria-label={`跳转页码，当前第 ${page} 页，共 ${pages} 页`}
                  >
                    <SelectValue>
                      {page} / {pages}
                    </SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {Array.from({ length: pages }, (_, index) => (
                      <SelectItem key={index + 1} value={String(index + 1)}>
                        第 {index + 1} 页
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              ) : (
                <span className="pager-num">
                  {page} / {pages}
                </span>
              )}
            </PaginationItem>
            <PaginationItem>
              <button
                className="btn btn-secondary btn-sm"
                disabled={page === pages}
                onClick={() => onPageChange(page + 1)}
              >
                下一页 <ChevronRight size={14} />
              </button>
            </PaginationItem>
          </PaginationContent>
        </Pagination>
      )}
    </div>
  );
}

function PresetDropdown({
  currentFilters,
  onApplyPreset,
}: {
  currentFilters: Filters;
  onApplyPreset: (presetFilters: Partial<Filters>, presetName: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [presets, setPresets] = useState<RadarPreset[]>([]);
  const [activePresetId, setActivePresetId] = useState<string | null>(null);
  const [newName, setNewName] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    const timer = setTimeout(() => {
      const loaded = loadRadarPresets();
      setPresets(loaded);
      try {
        const savedActive = window.localStorage.getItem(RADAR_ACTIVE_PRESET_STORAGE);
        if (savedActive && loaded.some((p) => p.id === savedActive)) {
          setActivePresetId(savedActive);
        }
      } catch {
        // ignore
      }
    }, 0);
    return () => clearTimeout(timer);
  }, []);

  const handleSelect = (preset: RadarPreset) => {
    setActivePresetId(preset.id);
    try {
      window.localStorage.setItem(RADAR_ACTIVE_PRESET_STORAGE, preset.id);
    } catch {
      // ignore
    }
    onApplyPreset(preset.filters, preset.name);
    setOpen(false);
  };

  const handleSaveCurrent = () => {
    const name = newName.trim();
    if (!name) return;
    const created: RadarPreset = {
      id: `preset-${Date.now()}`,
      name,
      filters: {
        ...currentFilters,
        view: 'all',
        radarFocus: 'none',
        onlyNew: false,
        onlyUnread: false,
      },
      createdAt: new Date().toISOString(),
    };
    const updated = [...presets, created];
    if (!saveRadarPresets(updated)) {
      setError('浏览器未允许保存，请检查存储设置后重试。');
      return;
    }
    setError('');
    setPresets(updated);
    setActivePresetId(created.id);
    try {
      window.localStorage.setItem(RADAR_ACTIVE_PRESET_STORAGE, created.id);
    } catch {
      // ignore
    }
    setNewName('');
  };

  const handleDelete = (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    const updated = presets.filter((p) => p.id !== id);
    if (!saveRadarPresets(updated)) {
      setError('浏览器未允许保存，请检查存储设置后重试。');
      return;
    }
    setError('');
    setPresets(updated);
    if (activePresetId === id) {
      setActivePresetId(updated[0]?.id ?? null);
    }
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger className="btn btn-secondary btn-sm preset-dropdown-trigger">
        <span>方案</span>
        <ChevronDown size={13} />
      </PopoverTrigger>
      <PopoverContent align="end" className="preset-dropdown-popover">
        <div className="preset-dropdown-head">
          <strong>我的筛选方案</strong>
        </div>
        {error && <output className="focus-error">{error}</output>}
        {presets.length === 0 ? (
          <p className="small muted">暂无保存的方案，可将当前筛选保存为快捷方案。</p>
        ) : (
          <ul className="preset-dropdown-list">
            {presets.map((preset) => {
              const isActive = activePresetId === preset.id;
              return (
                <li key={preset.id} className="preset-dropdown-item">
                  <button
                    type="button"
                    className={`preset-dropdown-btn ${isActive ? 'is-active' : ''}`}
                    onClick={() => handleSelect(preset)}
                  >
                    <span>{preset.name}</span>
                    {isActive && <Check size={13} />}
                  </button>
                  <button
                    type="button"
                    className="icon-btn preset-dropdown-del"
                    aria-label={`删除方案 ${preset.name}`}
                    title={`删除方案 ${preset.name}`}
                    onClick={(e) => handleDelete(preset.id, e)}
                  >
                    <X size={13} />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        <div className="preset-dropdown-create">
          <input
            type="text"
            className="field-input"
            aria-label="筛选方案名称"
            maxLength={32}
            placeholder="保存当前条件为方案…"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') handleSaveCurrent();
            }}
          />
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={!newName.trim()}
            onClick={handleSaveCurrent}
          >
            <Plus size={14} />
            保存
          </button>
        </div>
      </PopoverContent>
    </Popover>
  );
}

export type LocationScopeOption = {
  scope: 'exact' | 'possible' | 'unknown';
  label: string;
  count: number;
};

export type MajorScopeCounts = {
  direct: number;
  unlimited: number;
  unstated: number;
};

export type SalaryScopeCounts = {
  explicit: number;
  withUnstated: number;
};

export interface ResultsToolbarProps {
  data: Snapshot | null;
  loading: boolean;
  progressiveProgress: { loaded: number; total: number } | null;
  searchPending: boolean;
  searchProgress?: { loaded: number; total: number; cached: number } | null;
  searchError: string;
  onRetrySearch: () => void;
  filtered: Job[];
  groupsCount: number;
  filters: Filters;
  since: string | null;
  newCount: number;
  dueSoonCount: number;
  presetRevision: number;
  onApplyPreset: (presetFilters: Partial<Filters>, presetName: string) => void;
  groupCompanies: boolean;
  onToggleGroupCompanies: () => void;
  onOpenView: (view: Filters['view']) => void;
  onChange: <K extends keyof Filters>(key: K, value: Filters[K]) => void;
  onRemoveWorkCity: (city: string) => void;
  onResetFilters: () => void;
  hasReputationScores: boolean;
  viewMode: ViewMode;
  onViewModeChange: (mode: ViewMode) => void;
  cardDensity: CardDensity;
  onCardDensityChange: (density: CardDensity) => void;
  pages: number;
  currentPage: number;
  onPageChange: (page: number) => void;
  locationOptions: LocationScopeOption[];
  majorScopeCounts?: MajorScopeCounts | null;
  onSelectMajorScope?: (tier: 'direct' | 'unlimited' | 'unstated') => void;
  salaryScopeCounts?: SalaryScopeCounts | null;
  onSelectSalaryScope?: (includeUnstated: boolean) => void;
  unknownSectorCount?: number;
  onSelectUnknownSector?: () => void;
  onApplySearchQuery?: (query: string) => void;
  onSwitchToMajorFromSearch?: (major: string) => void;
  splitView?: boolean;
  onToggleSplitView?: () => void;
  agendaCollapsed?: boolean;
  onToggleAgendaCollapsed?: () => void;
}

export function ResultsToolbar({
  data,
  loading,
  progressiveProgress,
  searchPending,
  searchProgress,
  searchError,
  onRetrySearch,
  filtered,
  groupsCount,
  filters,
  since,
  newCount,
  dueSoonCount,
  presetRevision,
  onApplyPreset,
  groupCompanies,
  onToggleGroupCompanies,
  onOpenView,
  onChange,
  onRemoveWorkCity,
  onResetFilters,
  hasReputationScores,
  viewMode,
  onViewModeChange,
  cardDensity,
  onCardDensityChange,
  pages,
  currentPage,
  onPageChange,
  locationOptions,
  majorScopeCounts = null,
  onSelectMajorScope,
  salaryScopeCounts = null,
  onSelectSalaryScope,
  unknownSectorCount = 0,
  onSelectUnknownSector,
  onApplySearchQuery,
  onSwitchToMajorFromSearch,
  splitView = false,
  onToggleSplitView,
  agendaCollapsed = false,
  onToggleAgendaCollapsed,
}: ResultsToolbarProps) {
  const showCohortStat = filters.type === '校招' && filters.year !== '全部';
  const toolbarStats = useMemo(() => {
    let roleCount = 0;
    let noticeCount = 0;
    let talkCount = 0;
    let cohortExactCount = 0;
    let cohortUncertainCount = 0;
    for (const j of filtered) {
      if (j.kind === '具体岗位') roleCount++;
      else if (j.kind === '宣讲会') talkCount++;
      else noticeCount++;
      if (showCohortStat) {
        if (j.graduation_years.includes(filters.year)) cohortExactCount++;
        if (j.graduation_years.length === 0) cohortUncertainCount++;
      }
    }
    return {
      roleCount,
      noticeCount,
      talkCount,
      cohortExactCount,
      cohortUncertainCount,
    };
  }, [filtered, showCohortStat, filters.year]);
  const hasMultiRoleCompany = useMemo(() => {
    if (groupCompanies || filtered.length < 2) return false;
    const seen = new Set<string>();
    for (const j of filtered) {
      const key = (j.company || '').trim();
      if (!key) continue;
      if (seen.has(key)) return true;
      seen.add(key);
    }
    return false;
  }, [groupCompanies, filtered]);
  const hasSelectedCities = useMemo(() => selectedWorkCities(filters).length > 0, [filters]);
  const searchSuggestion = useMemo(
    () => (filters.view === 'all' ? getSearchSuggestion(filters.query, filters.major) : null),
    [filters.view, filters.query, filters.major],
  );

  return (
    <>
      <div className="result-bar">
        <div className="result-bar-left">
          <div className="result-count" aria-live="polite">
            {!data ? (
              <output className={loading ? 'progressive-pill' : undefined}>
                {loading
                  ? progressiveProgress
                    ? `已加载 ${progressiveProgress.loaded.toLocaleString()} / ${progressiveProgress.total.toLocaleString()} 条，完整结果仍在加载`
                    : '正在加载完整索引…'
                  : '索引未完成，请重试加载'}
              </output>
            ) : searchError ? (
              <div role="alert">
                <span>{searchError} 当前仅显示标题、企业等字段匹配的 {filtered.length} 条。</span>{' '}
                <button className="btn btn-secondary btn-sm" onClick={onRetrySearch}>
                  重试全文搜索
                </button>
              </div>
            ) : searchPending ? (
              <output>
                {searchProgress && searchProgress.total > 1
                  ? `正在读取全文索引（${searchProgress.loaded} / ${searchProgress.total} 片），先显示标题/企业/岗位名称匹配的 ${filtered.length} 条，完整结果稍后更新…`
                  : `正在读取全文索引，先显示标题/企业/岗位名称匹配的 ${filtered.length} 条，完整结果稍后更新…`}
              </output>
            ) : (
              <>
                <div className="result-count-main">
                  <span className="result-count-num">{filtered.length}</span>
                  <span className="result-count-unit">条机会</span>
                  {progressiveProgress && (
                    <span className="progressive-pill" title="更新完成前保留上次完整结果">
                      正在更新 {progressiveProgress.loaded.toLocaleString()} / {progressiveProgress.total.toLocaleString()} 条
                    </span>
                  )}
                </div>
                <span
                  className="result-count-breakdown"
                  title={
                    showCohortStat
                      ? `明确${filters.year}届 ${toolbarStats.cohortExactCount} 条${filters.includeUncertain ? `（含 ${toolbarStats.cohortUncertainCount} 条届别未明确）` : ''}`
                      : undefined
                  }
                >
                  （{toolbarStats.roleCount} 岗位 / {toolbarStats.noticeCount} 公告{toolbarStats.talkCount > 0 && ` / ${toolbarStats.talkCount} 宣讲`}{groupCompanies ? ` · ${groupsCount} 组` : ''}）
                </span>
                {showCohortStat && (
                  <span className="result-cohort-stat" title="明确写明对应届别的机会已优先排在前面">
                    明确{filters.year}届 <strong>{toolbarStats.cohortExactCount}</strong>
                    {filters.includeUncertain && toolbarStats.cohortUncertainCount > 0 && (
                      <span className="text-muted"> · 未写届别 {toolbarStats.cohortUncertainCount}</span>
                    )}
                  </span>
                )}
                {filters.view === 'all' && dueSoonCount > 0 && (
                  <button
                    type="button"
                    className="chip chip-amber due-soon-chip"
                    onClick={() => onOpenView('planned')}
                    title="点击查看 7 天内截止的待投递机会"
                  >
                    <Bell size={12} />
                    <span>7 天内截止 {dueSoonCount}</span>
                  </button>
                )}
                {filters.salary !== '全部' && (
                  <span className="chip chip-brand">
                    薪资 {filters.salary}
                    {filters.includeUnstatedSalary ? ' · 含面议' : ''}
                  </span>
                )}
              </>
            )}
          </div>

          <div className="result-toggles">
            {filters.view === 'all' && (
              <fieldset className="seg seg-view-grain" aria-label="列表展示粒度">
                <button
                  type="button"
                  aria-pressed={groupCompanies}
                  onClick={() => {
                    if (!groupCompanies) onToggleGroupCompanies();
                  }}
                >
                  <Building2 size={13} />
                  <span>按企业看</span>
                </button>
                <button
                  type="button"
                  aria-pressed={!groupCompanies}
                  onClick={() => {
                    if (groupCompanies) onToggleGroupCompanies();
                  }}
                >
                  <List size={13} />
                  <span>按岗位看</span>
                </button>
              </fieldset>
            )}
            <button
              type="button"
              className="toggle-chip toggle-chip-sm"
              aria-pressed={filters.onlyUnread}
              onClick={() => onChange('onlyUnread', !filters.onlyUnread)}
            >
              只看未读
            </button>
            {(since || filters.onlyNew) && (
              <button
                type="button"
                className="toggle-chip toggle-chip-sm"
                aria-pressed={filters.onlyNew}
                onClick={() => onChange('onlyNew', !filters.onlyNew)}
                title={
                  since && newCount > 0
                    ? `全库有 ${newCount} 条自上次访问以来首次收录或内容变更；首次收录不代表刚发布`
                    : undefined
                }
              >
                上次访问后更新
              </button>
            )}
          </div>
        </div>

        <div className="result-tools">
          {filters.view === 'all' && (
            <PresetDropdown
              key={presetRevision}
              currentFilters={filters}
              onApplyPreset={onApplyPreset}
            />
          )}

          <Select value={filters.sort} onValueChange={(v) => onChange('sort', v as Filters['sort'])}>
            <SelectTrigger className="sort-trigger" aria-label="排序方式">
              <SelectValue>
                {filters.sort === 'deadline_asc'
                  ? '即将截止优先'
                  : filters.sort === 'salary_desc'
                    ? '薪资从高到低'
                    : filters.sort === 'reputation_desc'
                      ? '企业体验参考优先'
                      : filters.sort === 'employer_intent_desc'
                        ? '我的企业意向优先'
                        : '最新发布'}
              </SelectValue>
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="newest">最新发布</SelectItem>
              <SelectItem value="deadline_asc">即将截止优先</SelectItem>
              <SelectItem value="salary_desc">薪资从高到低</SelectItem>
              {(hasReputationScores || filters.sort === 'reputation_desc') && (
                <SelectItem value="reputation_desc">企业体验参考优先</SelectItem>
              )}
              <SelectItem value="employer_intent_desc">我的企业意向优先</SelectItem>
            </SelectContent>
          </Select>

          <fieldset className="seg" aria-label="招聘信息显示方式">
            <button
              type="button"
              aria-pressed={viewMode === 'cards'}
              onClick={() => onViewModeChange('cards')}
            >
              卡片
            </button>
            <button
              type="button"
              aria-pressed={viewMode === 'table'}
              onClick={() => onViewModeChange('table')}
            >
              表格
            </button>
          </fieldset>

          {viewMode === 'cards' && (
            <fieldset className="seg seg-density" aria-label="卡片密度">
              <button
                type="button"
                aria-pressed={cardDensity === 'standard'}
                onClick={() => onCardDensityChange('standard')}
              >
                标准
              </button>
              <button
                type="button"
                aria-pressed={cardDensity === 'compact'}
                onClick={() => onCardDensityChange('compact')}
              >
                紧凑
              </button>
            </fieldset>
          )}

          {onToggleSplitView && (
            <button
              type="button"
              className="btn btn-secondary btn-sm split-toggle-btn"
              aria-pressed={splitView}
              onClick={onToggleSplitView}
              title="桌面端左右分栏速览，支持 J / K 键极速翻阅"
            >
              <Columns2 size={14} />
              <span>分栏速览</span>
            </button>
          )}

          {!splitView && agendaCollapsed && onToggleAgendaCollapsed && (
            <button
              type="button"
              className="btn btn-ghost btn-sm split-toggle-btn"
              onClick={onToggleAgendaCollapsed}
              title="展开右侧校园宣讲日程栏"
            >
              <CalendarDays size={14} />
              <span>校园日程</span>
            </button>
          )}

          {pages > 1 && !searchPending && (
            <div className="pager-mini">
              <button
                className="icon-btn"
                disabled={currentPage === 1}
                onClick={() => onPageChange(currentPage - 1)}
                aria-label="上一页"
              >
                <ChevronLeft size={16} />
              </button>
              <span>{currentPage} / {pages}</span>
              <button
                className="icon-btn"
                disabled={currentPage === pages}
                onClick={() => onPageChange(currentPage + 1)}
                aria-label="下一页"
              >
                <ChevronRight size={16} />
              </button>
            </div>
          )}
        </div>
      </div>

      {filters.view === 'all' &&
        data &&
        !searchPending &&
        !searchSuggestion &&
        ((groupCompanies &&
          (filters.type === '社招' ||
            filters.sort === 'salary_desc' ||
            Boolean(filters.query.trim()))) ||
          (!groupCompanies &&
            filters.type === '校招' &&
            !filters.query.trim() &&
            filters.sort === 'newest' &&
            hasMultiRoleCompany)) && (
          <div className="view-grain-hint">
            <span>
              {groupCompanies ? (
                <>
                  {filters.query.trim()
                    ? `正在检索「${filters.query.trim()}」`
                    : filters.sort === 'salary_desc'
                      ? '正在按薪资从高到低比对'
                      : '当前为社招视角'}
                  ，切到 <strong>按岗位看</strong> 可直接横向比对薪资与岗位职责。
                </>
              ) : (
                <>
                  当前有同企业多个岗位平铺，切到 <strong>按企业看</strong> 可合并为单层企业卡，避免单家刷屏。
                </>
              )}
            </span>
            <button
              type="button"
              className="view-grain-hint-btn"
              onClick={onToggleGroupCompanies}
            >
              {groupCompanies ? '切到按岗位看' : '切回按企业看'}
            </button>
          </div>
        )}

      {searchSuggestion && (onSwitchToMajorFromSearch || onApplySearchQuery) && (
        <section className="search-synonym-bar" aria-label="检索扩展建议">
          <span className="search-synonym-hint">{searchSuggestion.hint}</span>
          <div className="search-synonym-actions">
            {searchSuggestion.majorAction && onSwitchToMajorFromSearch && (
              <button
                type="button"
                className="search-synonym-btn is-primary"
                onClick={() => onSwitchToMajorFromSearch(searchSuggestion.majorAction!.major)}
              >
                {searchSuggestion.majorAction.label}
              </button>
            )}
            {searchSuggestion.aliasQueries &&
              onApplySearchQuery &&
              searchSuggestion.aliasQueries.map((item) => (
                <button
                  key={item.query}
                  type="button"
                  className="search-synonym-btn"
                  onClick={() => onApplySearchQuery(item.query)}
                >
                  搜「{item.label}」
                </button>
              ))}
          </div>
        </section>
      )}

      {filters.view === 'all' && (
        <div className="result-subbar">
          <div className="scope-bars-group">
            {hasSelectedCities && (
              <div className="scope-bar">
                <fieldset className="seg" aria-label="工作地点匹配范围">
                  {locationOptions.map((option) => (
                    <button
                      key={option.scope}
                      type="button"
                      aria-pressed={filters.locationScope === option.scope}
                      onClick={() => onChange('locationScope', option.scope)}
                    >
                      {option.label}
                      <span className="seg-count">{data ? option.count : '…'}</span>
                    </button>
                  ))}
                </fieldset>
              </div>
            )}

            {Boolean(filters.major?.trim()) && majorScopeCounts && onSelectMajorScope && (
              <div className="scope-bar major-scope-bar">
                <fieldset className="seg" aria-label="专业匹配放宽层级">
                  {([
                    ['direct', '专业对口', majorScopeCounts.direct],
                    ['unlimited', '含专业不限', majorScopeCounts.unlimited],
                    ['unstated', '含综合简章', majorScopeCounts.unstated],
                  ] as const).map(([tier, label, count]) => {
                    const activeTier = filters.includeUnstatedMajor
                      ? 'unstated'
                      : filters.includeUnlimitedMajor
                        ? 'unlimited'
                        : 'direct';
                    return (
                      <button
                        key={tier}
                        type="button"
                        aria-pressed={activeTier === tier}
                        onClick={() => onSelectMajorScope(tier)}
                      >
                        {label}
                        <span className="seg-count">{data ? count : '…'}</span>
                      </button>
                    );
                  })}
                </fieldset>
              </div>
            )}

            {filters.salary !== '全部' && salaryScopeCounts && onSelectSalaryScope && (
              <div className="scope-bar salary-scope-bar">
                <fieldset className="seg" aria-label="薪资匹配范围">
                  <button
                    type="button"
                    aria-pressed={!filters.includeUnstatedSalary}
                    onClick={() => onSelectSalaryScope(false)}
                  >
                    写明 {filters.salary}
                    <span className="seg-count">{data ? salaryScopeCounts.explicit : '…'}</span>
                  </button>
                  <button
                    type="button"
                    aria-pressed={Boolean(filters.includeUnstatedSalary)}
                    onClick={() => onSelectSalaryScope(true)}
                  >
                    含面议 / 未写
                    <span className="seg-count">{data ? salaryScopeCounts.withUnstated : '…'}</span>
                  </button>
                </fieldset>
              </div>
            )}
          </div>

          <div className="filter-chips" aria-label="已选筛选条件">
            <span>当前筛选</span>
            {filters.workCities && filters.workCities.length > 0 ? (
              filters.workCities.map((c) => (
                <button
                  key={`workCity-${c}`}
                  className="filter-chip"
                  onClick={() => onRemoveWorkCity(c)}
                  aria-label={`移除城市：${c}`}
                >
                  {c}
                  <X size={12} />
                </button>
              ))
            ) : filters.city !== '全部城市' ? (
              <button
                key="city"
                className="filter-chip"
                onClick={() => onChange('city', '全部城市')}
                aria-label={`移除城市：${filters.city}`}
              >
                {filters.city}
                <X size={12} />
              </button>
            ) : null}
            {([
              ['type', filters.type, '全部', filters.type],
              ...(filters.type === '校招' ? [['year', filters.year, '全部', `${filters.year}届`]] : []),
              ['sector', filters.sector, '全部', filters.sector],
              ['direction', filters.direction, '全部', filters.direction],
              ['salary', filters.salary, '全部', `薪资${filters.salary}${filters.includeUnstatedSalary ? '（含面议）' : ''}`],
              ['education', filters.education, '', `学历：${filters.education}`],
              [
                'major',
                filters.major || '',
                '',
                (() => {
                  const mods = [
                    filters.includeUnlimitedMajor ? '含不限' : '',
                    filters.includeUnstatedMajor ? '含未注简章' : '',
                  ]
                    .filter(Boolean)
                    .join('·');
                  return `专业：${filters.major}${mods ? `（${mods}）` : ''}`;
                })(),
              ],
              [
                'employmentType',
                filters.employmentType || 'all',
                'all',
                ({ full_time: '全职', internship: '实习', part_time: '兼职' } as Record<string, string>)[
                  filters.employmentType || ''
                ] || '',
              ],
              ['provenance', filters.provenance, '全部', filters.provenance],
              ['kind', filters.kind, '全部', filters.kind],
              ['changeType', filters.changeType, '全部', filters.changeType],
              [
                'validity',
                filters.validity || 'all',
                'all',
                ({
                  confirmed_open: '近期核验在招',
                  long_term: '原文长期招聘',
                  unconfirmed: '有效性待核实',
                } as Record<string, string>)[filters.validity || ''] || '',
              ],
              ['reputationMin', filters.reputationMin || 'all', 'all', `体验参考≥${filters.reputationMin}分`],
            ] as [keyof Filters, string, string, string][])
              .filter(([, value, empty]) => value !== empty)
              .map(([key, , empty, label]) => (
                <button
                  key={key}
                  className="filter-chip"
                  onClick={() => onChange(key, empty as never)}
                  aria-label={`移除筛选：${label}`}
                >
                  {label}
                  <X size={12} />
                </button>
              ))}
            {filters.showExpired && (
              <button
                type="button"
                className="filter-chip"
                onClick={() => onChange('showExpired', false)}
                aria-label="移除筛选：含已截止"
              >
                含已截止
                <X size={12} />
              </button>
            )}
            {!filters.includeUncertain && (
              <button
                type="button"
                className="filter-chip"
                onClick={() => onChange('includeUncertain', true)}
                aria-label="移除筛选：不含信息未明确的公告"
              >
                不含信息未明确的公告
                <X size={12} />
              </button>
            )}
            {filters.includeRelatedTalks && (
              <button
                type="button"
                className="filter-chip"
                onClick={() => onChange('includeRelatedTalks', false)}
                aria-label="移除筛选：含本城宣讲关联"
              >
                含本城宣讲关联
                <X size={12} />
              </button>
            )}
            {filters.reputationMin !== 'all' && filters.includeUnrated === false && (
              <button
                type="button"
                className="filter-chip"
                onClick={() => onChange('includeUnrated', true)}
              >
                仅看样本充分的企业
                <X size={12} />
              </button>
            )}
            <button className="text-btn" onClick={onResetFilters}>
              重置条件
            </button>
          </div>
        </div>
      )}

      {filters.view === 'all' &&
        data &&
        !searchPending &&
        filters.sector !== '全部' &&
        ![UNKNOWN_SECTOR, '综合', '综合（高校 / 平台公告）', '企业 / 其他'].includes(filters.sector) &&
        unknownSectorCount > 0 && (
          <div className="sector-unknown-hint">
            <span>
              当前条件下另有 <strong>{unknownSectorCount}</strong> 条单位性质待核实的公告未计入「{filters.sector}」
            </span>
            <div className="sector-unknown-actions">
              {onSelectUnknownSector && (
                <button
                  type="button"
                  className="text-btn"
                  onClick={onSelectUnknownSector}
                >
                  查看待核实
                </button>
              )}
              <button
                type="button"
                className="text-btn"
                onClick={() => onChange('sector', '全部')}
              >
                看全部单位
              </button>
            </div>
          </div>
        )}
    </>
  );
}
