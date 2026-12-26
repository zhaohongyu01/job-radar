'use client';

import { useMemo, useState } from 'react';
import {
  ArrowUpRight,
  Building2,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  MapPin,
  Search,
  Star,
  X,
} from 'lucide-react';
import {
  buildEmployerCatalog,
  employerEvents,
  formatMonthlyK,
  summarizeEmployerHiringProfile,
} from '@/lib/employer-catalog';
import type { EmployerHiringProfile } from '@/lib/employer-catalog';
import { employerLabel } from '@/lib/employers';
import type { EmployerProfile } from '@/lib/employers';
import type { EmployerRecord, EmployerRecords } from '@/lib/employer-personal';
import {
  cardJobTitle,
  effectiveJobSectors,
  effectiveJobTypes,
  formatCompanyDisplay,
  isExpired,
  locationMatch,
  UNKNOWN_SECTOR,
} from '@/lib/jobs';
import type { Job } from '@/lib/jobs';
import { currentReputationScore, matchReputation } from '@/lib/reputation';
import type { ReputationIndex } from '@/lib/reputation';
import { employerPublicReferences } from '@/lib/reputation-references';
import { extractSalary } from '@/lib/salary-display';
import { classifyJobMajorTier } from '@/lib/job-major-matcher';
import { useEmployerOpen } from '@/components/employer-workspace';
import { useToast } from '@/components/toast-provider';

type SectorTab = 'all' | 'soe' | 'finance' | 'institution' | 'private';
type DirectorySort = 'active_desc' | 'salary_desc' | 'reputation_desc' | 'newest' | 'intent_desc';
type DirectoryCityScope = 'exact' | 'with_national' | 'all';

const PAGE_SIZE = 24;

interface DirectoryRow {
  id: string;
  profile: EmployerProfile;
  label: string;
  monogram: string;
  primaryJob: Job;
  activeJobs: Job[];
  hiringProfile: EmployerHiringProfile;
  sector: string;
  sectorBucket: Exclude<SectorTab, 'all'>;
  isDirect: boolean;
  citiesSet: Set<string>;
  upcomingTalkCount: number;
  latestTs: number;
  searchBlob: string;
  curatedRefCount: number;
}

function classifySectorBucket(sector: string): Exclude<SectorTab, 'all'> {
  if (sector === '国企') return 'soe';
  if (sector === '银行' || sector === '保险') return 'finance';
  if (sector === '事业单位' || sector === '公务员') return 'institution';
  return 'private';
}

function jobTimestamp(job: Job): number {
  const candidates = [job.published_at, job.updated_at, job.first_seen_at];
  for (const ts of candidates) {
    if (!ts) continue;
    const ms = Date.parse(ts);
    if (Number.isFinite(ms)) return ms;
  }
  return 0;
}

export interface EmployerDirectoryProps {
  jobs: Job[];
  now: number;
  loading: boolean;
  hasData: boolean;
  workCities: string[];
  selectedMajor?: string;
  employerRecords: EmployerRecords;
  reputationIndex: ReputationIndex | null;
  onOpenJob: (job: Job) => void;
  onFilterInDiscover: (companyName: string, keepCities: boolean) => void;
}

export function EmployerDirectory({
  jobs,
  now,
  loading,
  hasData,
  workCities,
  selectedMajor = '',
  employerRecords,
  reputationIndex,
  onOpenJob,
  onFilterInDiscover,
}: EmployerDirectoryProps) {
  const employerActions = useEmployerOpen();
  const { toast } = useToast();
  const majorQuery = (selectedMajor || '').trim();

  const [query, setQuery] = useState('');
  const [sectorTab, setSectorTab] = useState<SectorTab>('all');
  const [onlyDirect, setOnlyDirect] = useState(false);
  const [onlyReputation, setOnlyReputation] = useState(false);
  const [onlyStarred, setOnlyStarred] = useState(false);
  const [onlyMajorMatched, setOnlyMajorMatched] = useState(false);
  const [sortBy, setSortBy] = useState<DirectorySort>('active_desc');
  const [cityScope, setCityScope] = useState<DirectoryCityScope>(() =>
    workCities.length > 0 ? 'with_national' : 'all',
  );
  const [page, setPage] = useState(1);

  const effectiveCityScope: DirectoryCityScope = workCities.length > 0 ? cityScope : 'all';
  const cityLabel = useMemo(() => {
    if (!workCities.length) return '';
    return `${workCities.slice(0, 2).join('/')}${workCities.length > 2 ? `等${workCities.length}城` : ''}`;
  }, [workCities]);

  const catalogRows = useMemo<DirectoryRow[]>(() => {
    const catalog = buildEmployerCatalog(jobs);
    const rows: DirectoryRow[] = [];

    for (const [id, entry] of catalog.entries()) {
      const activeJobs = entry.jobs.filter((job) => !isExpired(job, now));
      if (activeJobs.length === 0) continue;

      const sortedActive = [...activeJobs].sort((a, b) => jobTimestamp(b) - jobTimestamp(a));
      const primaryJob = sortedActive[0];
      const hiringProfile = summarizeEmployerHiringProfile(entry.jobs, now);
      const label = employerLabel(entry.profile);
      const { monogram } = formatCompanyDisplay(
        primaryJob.company,
        primaryJob.title,
        primaryJob.source_id,
        primaryJob.employer_brand,
      );

      let sector = '';
      const citiesSet = new Set<string>();
      let latestTs = 0;

      for (const job of sortedActive) {
        const ts = jobTimestamp(job);
        if (ts > latestTs) latestTs = ts;
        if (!sector) {
          const found = effectiveJobSectors(job).find(
            (s) => s && s !== UNKNOWN_SECTOR && s !== '综合',
          );
          if (found) sector = found;
        }
        for (const c of job.cities || []) {
          if (c && c !== '其他' && c !== '地区待确认') citiesSet.add(c);
        }
      }

      const events = employerEvents(entry.jobs);
      let upcomingTalkCount = 0;
      for (const { event } of events) {
        if (event.status === 'cancelled') continue;
        const end = Date.parse(`${event.date}T${event.end_time || '23:59'}:00+08:00`);
        if (Number.isFinite(end) && end >= now) upcomingTalkCount += 1;
      }

      const curatedRefCount = employerPublicReferences(entry.profile).length;
      const searchParts = [
        label,
        entry.profile.brand || '',
        sector,
        ...hiringProfile.topCities.map((c) => c.city),
        ...hiringProfile.topMajors.map((m) => m.major),
        ...sortedActive.slice(0, 5).map((j) => j.title || ''),
      ];

      rows.push({
        id,
        profile: entry.profile,
        label,
        monogram,
        primaryJob,
        activeJobs: sortedActive,
        hiringProfile,
        sector: sector || '企业 / 其他',
        sectorBucket: classifySectorBucket(sector),
        isDirect: hiringProfile.officialDirectCount > 0,
        citiesSet,
        upcomingTalkCount,
        latestTs,
        searchBlob: searchParts.join(' ').toLowerCase(),
        curatedRefCount,
      });
    }

    return rows;
  }, [jobs, now]);

  const enrichedRows = useMemo(() => {
    return catalogRows.map((row) => {
      const match = matchReputation(row.profile, reputationIndex);
      const repScore = currentReputationScore(match, now);
      const evidenceCount = match
        ? match.item.experience_count + match.item.interview_count + match.item.question_count
        : 0;
      const interviewCount = match ? match.item.interview_count : 0;
      const experienceCount = match ? match.item.experience_count : 0;
      const record: EmployerRecord | undefined = employerRecords[row.id];
      const userRating = record?.rating ?? null;
      let directMajorCount = 0;
      let broadMajorCount = 0;
      let previewJobs = row.activeJobs.slice(0, 2);
      if (majorQuery) {
        const directList: Job[] = [];
        const broadList: Job[] = [];
        const otherList: Job[] = [];
        for (const job of row.activeJobs) {
          const tier = classifyJobMajorTier(job, majorQuery);
          if (tier === 'direct') {
            directMajorCount += 1;
            broadMajorCount += 1;
            directList.push(job);
          } else if (tier === 'unlimited') {
            broadMajorCount += 1;
            broadList.push(job);
          } else {
            otherList.push(job);
          }
        }
        previewJobs = [...directList, ...broadList, ...otherList].slice(0, 2);
      }
      let matchesExactCity = false;
      let matchesBroadCity = false;
      if (workCities.length > 0) {
        matchesExactCity =
          workCities.some((c) => row.citiesSet.has(c)) ||
          row.activeJobs.some((j) => workCities.some((c) => locationMatch(j, c) === 'exact'));
        if (!matchesExactCity) {
          matchesBroadCity =
            row.citiesSet.size === 0 ||
            row.activeJobs.some((j) =>
              workCities.some((c) => {
                const m = locationMatch(j, c);
                return m === 'possible' || m === 'unknown';
              }),
            );
        }
      }
      return {
        row,
        repScore,
        evidenceCount,
        interviewCount,
        experienceCount,
        hasReputation: evidenceCount > 0 || row.curatedRefCount > 0,
        userRating,
        record,
        directMajorCount,
        broadMajorCount,
        previewJobs,
        matchesExactCity,
        matchesBroadCity,
      };
    });
  }, [catalogRows, reputationIndex, employerRecords, now, majorQuery, workCities]);

  const cityScopeCounts = useMemo(() => {
    if (!workCities.length) {
      return { exact: enrichedRows.length, withNational: enrichedRows.length, all: enrichedRows.length };
    }
    let exact = 0;
    let withNational = 0;
    for (const item of enrichedRows) {
      if (item.matchesExactCity) {
        exact += 1;
        withNational += 1;
      } else if (item.matchesBroadCity) {
        withNational += 1;
      }
    }
    return { exact, withNational, all: enrichedRows.length };
  }, [enrichedRows, workCities.length]);

  const scopedRows = useMemo(() => {
    if (effectiveCityScope === 'all') return enrichedRows;
    if (effectiveCityScope === 'exact') {
      return enrichedRows.filter((item) => item.matchesExactCity);
    }
    return enrichedRows.filter((item) => item.matchesExactCity || item.matchesBroadCity);
  }, [enrichedRows, effectiveCityScope]);

  const sectorCounts = useMemo(() => {
    const counts: Record<SectorTab, number> = {
      all: scopedRows.length,
      soe: 0,
      finance: 0,
      institution: 0,
      private: 0,
    };
    for (const item of scopedRows) {
      counts[item.row.sectorBucket] += 1;
    }
    return counts;
  }, [scopedRows]);

  const directTotal = useMemo(
    () => scopedRows.filter((item) => item.row.isDirect).length,
    [scopedRows],
  );
  const reputationTotal = useMemo(
    () => scopedRows.filter((item) => item.hasReputation).length,
    [scopedRows],
  );
  const starredTotal = useMemo(
    () => scopedRows.filter((item) => item.userRating !== null).length,
    [scopedRows],
  );
  const majorMatchedTotal = useMemo(
    () => (majorQuery ? scopedRows.filter((item) => item.broadMajorCount > 0).length : 0),
    [scopedRows, majorQuery],
  );

  const filteredRows = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = scopedRows.filter((item) => {
      if (sectorTab !== 'all' && item.row.sectorBucket !== sectorTab) return false;
      if (onlyDirect && !item.row.isDirect) return false;
      if (onlyReputation && !item.hasReputation) return false;
      if (onlyStarred && item.userRating === null) return false;
      if (onlyMajorMatched && majorQuery && item.broadMajorCount === 0) return false;
      if (q && !item.row.searchBlob.includes(q)) return false;
      return true;
    });

    list.sort((a, b) => {
      // In "含全国 / 见公告" mode, always surface employers explicitly hiring in the selected city first.
      if (effectiveCityScope === 'with_national' && a.matchesExactCity !== b.matchesExactCity) {
        return a.matchesExactCity ? -1 : 1;
      }
      if (sortBy === 'salary_desc') {
        const salA = a.row.hiringProfile.salaryMax ?? -1;
        const salB = b.row.hiringProfile.salaryMax ?? -1;
        if (salB !== salA) return salB - salA;
      } else if (sortBy === 'reputation_desc') {
        const sA = a.repScore ?? -1;
        const sB = b.repScore ?? -1;
        if (sB !== sA) return sB - sA;
        if (b.evidenceCount !== a.evidenceCount) return b.evidenceCount - a.evidenceCount;
      } else if (sortBy === 'newest') {
        if (b.row.latestTs !== a.row.latestTs) return b.row.latestTs - a.row.latestTs;
      } else if (sortBy === 'intent_desc') {
        const rA = a.userRating ?? -1;
        const rB = b.userRating ?? -1;
        if (rB !== rA) return rB - rA;
      }
      // Default tie-breaker: active role count -> official direct -> newest
      if (b.row.hiringProfile.activeCount !== a.row.hiringProfile.activeCount) {
        return b.row.hiringProfile.activeCount - a.row.hiringProfile.activeCount;
      }
      if (Number(b.row.isDirect) !== Number(a.row.isDirect)) {
        return Number(b.row.isDirect) - Number(a.row.isDirect);
      }
      return b.row.latestTs - a.row.latestTs;
    });

    return list;
  }, [scopedRows, effectiveCityScope, sectorTab, onlyDirect, onlyReputation, onlyStarred, onlyMajorMatched, majorQuery, query, sortBy]);

  const totalPages = Math.max(1, Math.ceil(filteredRows.length / PAGE_SIZE));
  const currentPage = Math.min(page, totalPages);
  const pageItems = useMemo(
    () => filteredRows.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE),
    [filteredRows, currentPage],
  );

  const handleToggleTarget = async (
    id: string,
    label: string,
    record: EmployerRecord | undefined,
    primaryJob: Job,
  ) => {
    if (!employerActions) return;
    if (record?.rating != null && (record.rating !== 5 || Boolean(record.notes.trim()))) {
      employerActions.open(primaryJob);
      return;
    }
    const nextRating = record?.rating === 5 ? null : 5;
    const res = await employerActions.saveRecord(id, { rating: nextRating }, record);
    if (res.ok) {
      toast({
        message:
          nextRating === 5
            ? `已将「${label}」标为目标企业（意向 5/5）`
            : `已取消「${label}」目标标记`,
        tone: 'success',
      });
    } else if (res.message) {
      toast({ message: res.message, tone: 'error' });
    }
  };

  const resetDirectoryFilters = () => {
    setQuery('');
    setSectorTab('all');
    setOnlyDirect(false);
    setOnlyReputation(false);
    setOnlyStarred(false);
    setOnlyMajorMatched(false);
    setSortBy('active_desc');
    setPage(1);
  };

  const hasActiveFilters =
    Boolean(query.trim()) ||
    sectorTab !== 'all' ||
    onlyDirect ||
    onlyReputation ||
    onlyStarred ||
    onlyMajorMatched;

  return (
    <section className="emp-dir" aria-label="名企广场">
      <header className="emp-dir-hero">
        <div className="emp-dir-hero-main">
          <div className="emp-dir-title-row">
            <h1 className="page-title">名企广场</h1>
            <span className="emp-dir-count-pill">
              <Building2 size={13} />
              <strong>{filteredRows.length.toLocaleString()}</strong> 家在招单位
            </span>
          </div>
          <p className="emp-dir-lead">
            基于站内真实在招记录自动汇总各单位客观招聘画像、公开薪资区间、高频专业与公开口碑样本；点击任意单位可直达企业主页或切换回发现机会逐岗对比。
          </p>
        </div>

        <div className="emp-dir-hero-search">
          <div className="emp-dir-search-box">
            <Search size={15} />
            <input
              type="search"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setPage(1);
              }}
              placeholder="搜企业名、热门城市、专业或岗位关键词…"
              aria-label="搜索在招单位"
            />
            {query && (
              <button
                type="button"
                className="emp-dir-search-clear"
                aria-label="清空企业搜索"
                onClick={() => {
                  setQuery('');
                  setPage(1);
                }}
              >
                <X size={14} />
              </button>
            )}
          </div>
          <select
            className="emp-dir-sort"
            aria-label="企业排序方式"
            value={sortBy}
            onChange={(e) => {
              setSortBy(e.target.value as DirectorySort);
              setPage(1);
            }}
          >
            <option value="active_desc">在招规模优先</option>
            <option value="salary_desc">薪资上限优先</option>
            <option value="reputation_desc">口碑样本优先</option>
            <option value="newest">最近更新优先</option>
            <option value="intent_desc">我的意向优先</option>
          </select>
        </div>
      </header>

      <div className="emp-dir-toolbar">
        <fieldset className="seg emp-dir-sectors" aria-label="按单位性质筛选">
          {([
            ['all', '全部单位', sectorCounts.all],
            ['soe', '央国企', sectorCounts.soe],
            ['finance', '银行 / 保险', sectorCounts.finance],
            ['institution', '科研 / 事业', sectorCounts.institution],
            ['private', '企业 / 其他', sectorCounts.private],
          ] as const).map(([key, label, count]) => (
            <button
              key={key}
              type="button"
              aria-pressed={sectorTab === key}
              onClick={() => {
                setSectorTab(key);
                setPage(1);
              }}
            >
              <span>{label}</span>
              <span className="seg-count">{count}</span>
            </button>
          ))}
        </fieldset>

        <div className="emp-dir-toggles">
          {workCities.length > 0 && (
            <fieldset className="seg emp-dir-city-seg" aria-label="名企工作城市范围">
              <button
                type="button"
                aria-pressed={effectiveCityScope === 'exact'}
                onClick={() => {
                  setCityScope('exact');
                  setPage(1);
                }}
              >
                <MapPin size={12} />
                <span>明确在{cityLabel}</span>
                <span className="seg-count">{cityScopeCounts.exact}</span>
              </button>
              <button
                type="button"
                aria-pressed={effectiveCityScope === 'with_national'}
                onClick={() => {
                  setCityScope('with_national');
                  setPage(1);
                }}
                title="包含明确在本城招聘以及标注全国/地点见公告的单位（本城企业优先排前）"
              >
                <span>含全国 / 见公告</span>
                <span className="seg-count">{cityScopeCounts.withNational}</span>
              </button>
              <button
                type="button"
                aria-pressed={effectiveCityScope === 'all'}
                onClick={() => {
                  setCityScope('all');
                  setPage(1);
                }}
              >
                <span>全国全部</span>
                <span className="seg-count">{cityScopeCounts.all}</span>
              </button>
            </fieldset>
          )}
          {majorQuery && (
            <button
              type="button"
              className={`toggle-chip toggle-chip-sm${onlyMajorMatched ? ' is-city-scoped' : ''}`}
              aria-pressed={onlyMajorMatched}
              onClick={() => {
                setOnlyMajorMatched((v) => !v);
                setPage(1);
              }}
              title={`仅看包含「${majorQuery}」对口或不限专业岗位的单位`}
            >
              含「{majorQuery}」可投 ({majorMatchedTotal})
            </button>
          )}
          <button
            type="button"
            className="toggle-chip toggle-chip-sm"
            aria-pressed={onlyDirect}
            onClick={() => {
              setOnlyDirect((v) => !v);
              setPage(1);
            }}
          >
            仅看官网直招 ({directTotal})
          </button>
          <button
            type="button"
            className="toggle-chip toggle-chip-sm"
            aria-pressed={onlyReputation}
            onClick={() => {
              setOnlyReputation((v) => !v);
              setPage(1);
            }}
          >
            有口碑 / 面经 ({reputationTotal})
          </button>
          <button
            type="button"
            className="toggle-chip toggle-chip-sm"
            aria-pressed={onlyStarred}
            onClick={() => {
              setOnlyStarred((v) => !v);
              setPage(1);
            }}
          >
            已标目标 ({starredTotal})
          </button>
          {hasActiveFilters && (
            <button type="button" className="text-btn" onClick={resetDirectoryFilters}>
              重置
            </button>
          )}
        </div>
      </div>

      {loading && !hasData ? (
        <div className="emp-dir-grid" aria-busy="true">
          <div className="opp-skeleton" />
          <div className="opp-skeleton" />
          <div className="opp-skeleton" />
          <div className="opp-skeleton" />
        </div>
      ) : pageItems.length === 0 ? (
        <div className="empty-state emp-dir-empty">
          <Building2 size={28} />
          <p>当前条件下暂无匹配的在招单位</p>
          <div className="emp-dir-empty-actions">
            {effectiveCityScope !== 'all' && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => {
                  setCityScope('all');
                  setPage(1);
                }}
              >
                切换到全国范围查看
              </button>
            )}
            {hasActiveFilters && (
              <button type="button" className="btn btn-primary btn-sm" onClick={resetDirectoryFilters}>
                清空广场筛选
              </button>
            )}
          </div>
        </div>
      ) : (
        <>
          <div className="emp-dir-grid">
            {pageItems.map((item) => {
              const {
                row,
                repScore,
                evidenceCount,
                interviewCount,
                experienceCount,
                userRating,
                record,
                directMajorCount,
                broadMajorCount,
                previewJobs,
              } = item;
              const hp = row.hiringProfile;
              const salaryRange =
                hp.salaryMin && hp.salaryMax
                  ? hp.salaryMin === hp.salaryMax
                    ? `${formatMonthlyK(hp.salaryMin)}/月`
                    : `${formatMonthlyK(hp.salaryMin)}–${formatMonthlyK(hp.salaryMax)}`
                  : null;
              const typeSummary = hp.typeBreakdown
                .slice(0, 2)
                .map((t) => `${t.label} ${t.count}`)
                .join(' / ');
              const citySummary = hp.topCities
                .slice(0, 3)
                .map((c) => c.city)
                .join(' · ');

              return (
                <article key={row.id} className="emp-dir-card">
                  <div className="emp-dir-card-head">
                    <span className="opp-group-monogram" aria-hidden="true">
                      {row.monogram}
                    </span>
                    <div className="emp-dir-card-title-wrap">
                      <div className="emp-dir-card-title-row">
                        <button
                          type="button"
                          className="emp-dir-name-btn"
                          onClick={() => employerActions?.open(row.primaryJob)}
                        >
                          {row.label}
                        </button>
                        {row.isDirect && <span className="opp-group-badge is-brand">官网直招</span>}
                        {row.sector && row.sector !== '企业 / 其他' && (
                          <span className="opp-group-badge is-muted">{row.sector}</span>
                        )}
                        {majorQuery && broadMajorCount > 0 && (
                          <span
                            className="emp-dir-major-badge"
                            title={
                              directMajorCount > 0
                                ? `含 ${directMajorCount} 个专业对口岗（共 ${broadMajorCount} 个可投）`
                                : `含 ${broadMajorCount} 个不限专业可投岗`
                            }
                          >
                            {directMajorCount > 0
                              ? `含 ${directMajorCount} 个对口岗`
                              : `含 ${broadMajorCount} 个不限专业岗`}
                          </span>
                        )}
                      </div>
                      <div className="emp-dir-card-sub">
                        {citySummary ? (
                          <span>
                            {citySummary}
                            {hp.totalCities > 3 ? ` 等 ${hp.totalCities} 城` : ''}
                          </span>
                        ) : (
                          <span>工作地点见原公告</span>
                        )}
                        {hp.topMajors.length > 0 && (
                          <span>
                            热招专业：{hp.topMajors.slice(0, 3).map((m) => m.major).join(' / ')}
                          </span>
                        )}
                      </div>
                    </div>

                    <button
                      type="button"
                      className={`emp-dir-target-btn${userRating !== null ? ' is-starred' : ''}`}
                      aria-pressed={userRating !== null}
                      onClick={() => void handleToggleTarget(row.id, row.label, record, row.primaryJob)}
                      title={
                        userRating !== null
                          ? '已设置个人意向；点击调整或取消目标标记'
                          : '标为我的目标企业（意向 5/5）'
                      }
                    >
                      <Star size={13} fill={userRating !== null ? 'currentColor' : 'none'} />
                      <span>{userRating !== null ? `目标 ${userRating}/5` : '标为目标'}</span>
                    </button>
                  </div>

                  <div className="emp-dir-kpis" aria-label={`${row.label}客观招聘指标`}>
                    <div className="emp-dir-kpi">
                      <span className="emp-dir-kpi-label">在招机会</span>
                      <strong className="emp-dir-kpi-val">{hp.activeCount} 条</strong>
                      <small>{hp.totalCities > 0 ? `覆盖 ${hp.totalCities} 城` : '以公告为准'}</small>
                    </div>
                    <div className="emp-dir-kpi">
                      <span className="emp-dir-kpi-label">参考薪资</span>
                      <strong className={`emp-dir-kpi-val${salaryRange ? '' : ' is-muted'}`}>
                        {salaryRange || '面议/待核'}
                      </strong>
                      <small>
                        {hp.salaryDisclosedCount > 0 ? `公开率 ${hp.salaryDisclosureRate}%` : '暂未写明'}
                      </small>
                    </div>
                    <div className="emp-dir-kpi">
                      <span className="emp-dir-kpi-label">招聘结构</span>
                      <strong className="emp-dir-kpi-val is-text">
                        {typeSummary || '综合招聘'}
                      </strong>
                      <small>
                        {hp.educationBreakdown[0]?.label || '学历见公告'}
                      </small>
                    </div>
                    <div className="emp-dir-kpi">
                      <span className="emp-dir-kpi-label">口碑样本</span>
                      <strong
                        className={`emp-dir-kpi-val${repScore != null || evidenceCount > 0 || row.curatedRefCount > 0 ? '' : ' is-muted'}`}
                      >
                        {repScore != null
                          ? `${repScore.toFixed(1)} / 5`
                          : interviewCount > 0
                            ? `${interviewCount} 条面经`
                            : experienceCount > 0
                              ? `${experienceCount} 条评价`
                              : evidenceCount > 0
                                ? `${evidenceCount} 条讨论`
                                : row.curatedRefCount > 0
                                  ? '公开面经'
                                  : '暂无收录'}
                      </strong>
                      <small>
                        {repScore != null
                          ? '近期体验参考'
                          : evidenceCount > 0
                            ? '可点主页查看'
                            : '支持外链检索'}
                      </small>
                    </div>
                  </div>

                  <div className="emp-dir-roles" aria-label={`${row.label}代表性在招岗位`}>
                    {previewJobs.map((job) => {
                      const { cleanTitle, salary } = extractSalary(job);
                      const roleTitle =
                        cardJobTitle(cleanTitle || job.title, job.company, row.label, job)
                          .replace(/^[\s\-—–_·•|:：/]+/, '')
                          .trim() ||
                        cleanTitle ||
                        job.title;
                      const types = effectiveJobTypes(job).join('/');
                      const city = job.cities?.[0] || '';
                      return (
                        <button
                          key={job.id}
                          type="button"
                          className="emp-dir-role-line"
                          onClick={() => onOpenJob(job)}
                        >
                          <span className="emp-dir-role-name">{roleTitle}</span>
                          <span className="emp-dir-role-meta">
                            {[city, types].filter(Boolean).join(' · ')}
                          </span>
                          <span className={`emp-dir-role-sal${salary ? '' : ' is-muted'}`}>
                            {salary || '薪资见详情'}
                          </span>
                        </button>
                      );
                    })}
                  </div>

                  <div className="emp-dir-card-foot">
                    <div className="emp-dir-foot-meta">
                      {row.upcomingTalkCount > 0 && (
                        <span className="emp-dir-talk-tag">
                          <CalendarDays size={12} />
                          <span>近期宣讲 {row.upcomingTalkCount} 场</span>
                        </span>
                      )}
                      {hp.asOfDate && <span>核验 {hp.asOfDate}</span>}
                    </div>
                    <div className="emp-dir-foot-actions">
                      <button
                        type="button"
                        className="emp-dir-foot-link"
                        onClick={() =>
                          onFilterInDiscover(
                            row.profile.name,
                            effectiveCityScope === 'exact' ||
                              (effectiveCityScope === 'with_national' && item.matchesExactCity),
                          )
                        }
                      >
                        在发现机会看全部
                      </button>
                      <button
                        type="button"
                        className="emp-dir-foot-link is-primary"
                        onClick={() => employerActions?.open(row.primaryJob)}
                      >
                        <span>企业主页</span>
                        <ArrowUpRight size={13} />
                      </button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>

          {totalPages > 1 && (
            <div className="pager emp-dir-pager">
              <span className="pager-range" aria-live="polite">
                第 {(currentPage - 1) * PAGE_SIZE + 1}–
                {Math.min(currentPage * PAGE_SIZE, filteredRows.length)} 家 / 共{' '}
                {filteredRows.length.toLocaleString()} 家单位
              </span>
              <div className="emp-dir-pager-btns">
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={currentPage === 1}
                  onClick={() => {
                    setPage((p) => Math.max(1, p - 1));
                    window.scrollTo({ top: 0, behavior: 'smooth' });
                  }}
                >
                  <ChevronLeft size={14} /> 上一页
                </button>
                <span className="pager-num">
                  {currentPage} / {totalPages}
                </span>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  disabled={currentPage === totalPages}
                  onClick={() => {
                    setPage((p) => Math.min(totalPages, p + 1));
                    window.scrollTo({ top: 0, behavior: 'smooth' });
                  }}
                >
                  下一页 <ChevronRight size={14} />
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
