'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowUpRight,
  CalendarDays,
  Check,
  ChevronDown,
  Search,
  Share2,
  SlidersHorizontal,
  Star,
  X,
} from 'lucide-react';
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetDescription } from '@/components/ui/sheet';
import { employerLabel, employerResearchLinks } from '@/lib/employers';
import type { EmployerProfile } from '@/lib/employers';
import type { EmployerPatch, EmployerRecord } from '@/lib/employer-personal';
import type { Job } from '@/lib/jobs';
import {
  cardJobTitle,
  defaultFilters,
  effectiveJobSectors,
  effectiveJobTypes,
  formatCompanyDisplay,
  formatEducationDisplay,
  getDeadlineCountdown,
  isExpired,
  locationSummary,
  sanitizeDisplayExcerpt,
  UNKNOWN_SECTOR,
} from '@/lib/jobs';
import { announcementAction, applyActiveChannel } from '@/lib/job-sources';
import { classifyJobMajorTier } from '@/lib/job-major-matcher';
import type { MajorMatchTier } from '@/lib/job-major-matcher';
import { cardSummaryFor } from '@/lib/card-summary';
import { extractSalary } from '@/lib/salary-display';
import { formatUrlQuery } from '@/lib/browsing';
import { employerEvents, formatMonthlyK, summarizeEmployerHiringProfile } from '@/lib/employer-catalog';
import { matchReputation, REPUTATION_PROVIDERS } from '@/lib/reputation';
import { employerPublicReferences } from '@/lib/reputation-references';
import { useEmployerReputation } from '@/components/employer-workspace';
import { ReputationPanel, PublicEmployerReferences } from '@/components/reputation-panel';
import { OutLink } from '@/components/job-card';
import { report } from '@/lib/rum';

type Edits = Partial<Record<'rating' | 'notes', { value: string; base: string }>>;
const labels = { rating: '意向评分', notes: '个人备注' };

const RATING_OPTIONS: { value: string; short: string; label: string }[] = [
  { value: '1', short: '1分', label: '暂不考虑' },
  { value: '2', short: '2分', label: '兴趣较低' },
  { value: '3', short: '3分', label: '了解后决定' },
  { value: '4', short: '4分', label: '愿意投递' },
  { value: '5', short: '5分', label: '优先投递' },
];

export default function EmployerDrawer({
  profile,
  jobs,
  now,
  complete,
  onDetail,
  open,
  onClose,
  record,
  ready,
  error,
  onSave,
  selectedMajor = '',
  focusReputationNonce = 0,
}: {
  profile: EmployerProfile;
  open: boolean;
  onClose: () => void;
  jobs: Job[];
  now: number;
  onDetail: (job: Job) => void;
  complete: boolean;
  record?: EmployerRecord;
  ready: boolean;
  error: string;
  selectedMajor?: string;
  focusReputationNonce?: number;
  onSave: (
    patch: EmployerPatch,
    expected?: EmployerRecord,
    overwrite?: boolean,
  ) => Promise<{ ok: boolean; message?: string }>;
}) {
  const reputation = useEmployerReputation();
  const displayName = employerLabel(profile);

  const [keyword, setKeyword] = useState(profile.name);
  const [editKeywordOpen, setEditKeywordOpen] = useState(false);
  const [roleQuery, setRoleQuery] = useState('');
  const [city, setCity] = useState('全部城市');
  const [includeUnknown, setIncludeUnknown] = useState(true);
  const [history, setHistory] = useState(false);
  const [filterOpen, setFilterOpen] = useState(false);
  const [limit, setLimit] = useState(8);
  const [shareCopied, setShareCopied] = useState(false);
  const [shareMessage, setShareMessage] = useState('');
  const [eventLimit, setEventLimit] = useState(10);
  const reputationSectionRef = useRef<HTMLElement | null>(null);
  const lastFocusNonceRef = useRef(0);

  useEffect(() => {
    if (!open || !focusReputationNonce || focusReputationNonce === lastFocusNonceRef.current) {
      return;
    }
    lastFocusNonceRef.current = focusReputationNonce;
    const timer = window.setTimeout(() => {
      reputationSectionRef.current?.scrollIntoView({
        behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
        block: 'start',
      });
    }, 80);
    return () => window.clearTimeout(timer);
  }, [open, focusReputationNonce]);

  const cities = useMemo(
    () =>
      [...new Set(jobs.flatMap((row) => row.cities || []))]
        .filter((c) => c && c !== '其他' && c !== '地区待确认')
        .sort(),
    [jobs],
  );

  const majorQuery = (selectedMajor || '').trim();
  const opportunitiesWithTier = useMemo(() => {
    const q = roleQuery.trim().toLowerCase();
    const matched = jobs.filter((row) => {
      if (!history && isExpired(row, now)) return false;
      if (
        city !== '全部城市' &&
        !(row.cities || []).includes(city) &&
        !(includeUnknown && !(row.cities || []).length)
      ) {
        return false;
      }
      if (q) {
        const hay = [
          row.title,
          ...(row.cities || []),
          ...(row.majors || []),
          ...(row.sample_positions || []),
          ...(row.positions || []).flatMap((p) => [p.name || p.position_name || '', ...(p.majors || [])]),
          row.education || '',
          row.source_name || '',
        ]
          .join(' ')
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const tagged = matched.map((row): { row: Job; tier: MajorMatchTier } => ({
      row,
      tier: majorQuery ? classifyJobMajorTier(row, majorQuery) : 'none',
    }));

    if (majorQuery) {
      const rank: Record<MajorMatchTier, number> = { direct: 0, unlimited: 1, unstated: 2, none: 3 };
      tagged.sort((a, b) => rank[a.tier] - rank[b.tier]);
    }
    return tagged;
  }, [jobs, roleQuery, history, now, city, includeUnknown, majorQuery]);

  const opportunities = useMemo(
    () => opportunitiesWithTier.map((item) => item.row),
    [opportunitiesWithTier],
  );
  const matchedMajorCount = useMemo(
    () => opportunitiesWithTier.filter((item) => item.tier === 'direct' || item.tier === 'unlimited').length,
    [opportunitiesWithTier],
  );

  const events = useMemo(() => employerEvents(jobs), [jobs]);
  const hiringProfile = useMemo(() => summarizeEmployerHiringProfile(jobs, now), [jobs, now]);
  const upcoming = useMemo(
    () =>
      events.filter(
        ({ event }) =>
          event.status !== 'cancelled' &&
          Date.parse(`${event.date}T${event.end_time || '23:59'}:00+08:00`) >= now,
      ),
    [events, now],
  );

  const primaryJob = jobs[0];
  const { monogram } = useMemo(() => {
    if (!primaryJob) return { monogram: displayName.slice(0, 2) };
    return formatCompanyDisplay(
      primaryJob.company,
      primaryJob.title,
      primaryJob.source_id,
      primaryJob.employer_brand,
    );
  }, [primaryJob, displayName]);

  const primarySector = useMemo(() => {
    for (const job of jobs) {
      const found = effectiveJobSectors(job).find(
        (s) => s && s !== UNKNOWN_SECTOR && s !== '综合' && s !== '企业 / 其他',
      );
      if (found) return found;
    }
    return '';
  }, [jobs]);

  const companyIntro = useMemo(() => {
    for (const job of jobs) {
      const summary = cardSummaryFor(job);
      if (summary.kind === 'company') {
        const clean = sanitizeDisplayExcerpt(summary.text);
        if (clean && clean.length >= 16) return clean;
      }
    }
    return '';
  }, [jobs]);

  const repMatch = useMemo(
    () => matchReputation(profile, reputation.index),
    [profile, reputation.index],
  );
  const curatedRefs = useMemo(() => employerPublicReferences(profile), [profile]);
  const hasInSiteReputation = Boolean(repMatch) || curatedRefs.length > 0;

  const hasExpiredJobs = hiringProfile.totalCount > hiringProfile.activeCount;
  const showRoleSearch = jobs.length > 3;
  const showCitySelect = cities.length > 1;
  const showRoleFilters = showRoleSearch || showCitySelect || hasExpiredJobs;
  const activeRoleFilterCount =
    (roleQuery.trim() ? 1 : 0) +
    (city !== '全部城市' ? 1 : 0) +
    (history ? 1 : 0) +
    (!includeUnknown ? 1 : 0);

  const copyCompany = async () => {
    const url = new URL(window.location.href);
    url.search = formatUrlQuery(defaultFilters, null, profile.id);
    url.hash = '';
    try {
      await navigator.clipboard.writeText(url.href);
      setShareCopied(true);
      setShareMessage('企业链接已复制（不含个人备注）');
      window.setTimeout(() => setShareCopied(false), 2000);
    } catch {
      setShareMessage('复制失败，请从浏览器地址栏复制链接');
    }
  };

  const [edits, setEdits] = useState<Edits>({});
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const [hasError, setHasError] = useState(false);
  const debounceTimerRef = useRef<number | null>(null);
  const current = {
    rating: record?.rating == null ? '' : String(record.rating),
    notes: record?.notes || '',
  };
  const value = (key: keyof Edits, sourceEdits: Edits = edits) =>
    sourceEdits[key]?.value ?? current[key];
  const conflicts = (Object.keys(edits) as (keyof Edits)[]).filter(
    (key) => edits[key]!.base !== current[key] && edits[key]!.value !== current[key],
  );

  const clearDebounce = () => {
    if (debounceTimerRef.current !== null) {
      window.clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
  };

  useEffect(() => {
    return () => {
      if (debounceTimerRef.current !== null) {
        window.clearTimeout(debounceTimerRef.current);
      }
    };
  }, []);

  const formatSavedTime = () =>
    new Date().toLocaleTimeString('zh-CN', {
      timeZone: 'Asia/Shanghai',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    });

  const submitWithEdits = async (targetEdits: Edits, overwrite = false) => {
    const activeConflicts = (Object.keys(targetEdits) as (keyof Edits)[]).filter(
      (key) => targetEdits[key]!.base !== current[key] && targetEdits[key]!.value !== current[key],
    );
    if (!ready || saving || (activeConflicts.length && !overwrite)) return;
    const patch: EmployerPatch = {};
    if (targetEdits.rating && value('rating', targetEdits) !== current.rating) {
      patch.rating = value('rating', targetEdits) ? Number(value('rating', targetEdits)) : null;
    }
    if (targetEdits.notes && value('notes', targetEdits) !== current.notes) {
      patch.notes = value('notes', targetEdits);
    }
    if (!Object.keys(patch).length) {
      setEdits({});
      return;
    }
    setSaving(true);
    try {
      const result = await onSave(patch, record, overwrite);
      if (result.ok) {
        setEdits((prev) => {
          const remaining = { ...prev };
          if (patch.rating !== undefined && remaining.rating?.value === targetEdits.rating?.value)
            delete remaining.rating;
          if (patch.notes !== undefined && remaining.notes?.value === targetEdits.notes?.value)
            delete remaining.notes;
          return remaining;
        });
        setHasError(false);
        setMessage(`已保存 · ${formatSavedTime()}`);
      } else {
        setHasError(true);
        setMessage(result.message || '未保存，草稿已保留。');
      }
    } catch {
      setHasError(true);
      setMessage('未保存，草稿已保留，请稍后重试。');
    } finally {
      setSaving(false);
    }
  };

  const changeRating = (input: string) => {
    setMessage('');
    const nextEdits: Edits = { ...edits };
    if (input === current.rating) delete nextEdits.rating;
    else nextEdits.rating = { value: input, base: edits.rating?.base ?? current.rating };
    setEdits(nextEdits);
    void submitWithEdits(nextEdits);
  };

  const changeNotes = (input: string) => {
    setMessage('');
    const nextEdits: Edits = { ...edits };
    if (input === current.notes) delete nextEdits.notes;
    else nextEdits.notes = { value: input, base: edits.notes?.base ?? current.notes };
    setEdits(nextEdits);
    clearDebounce();
    if (input !== current.notes) {
      debounceTimerRef.current = window.setTimeout(() => {
        debounceTimerRef.current = null;
        void submitWithEdits(nextEdits);
      }, 800);
    }
  };

  const flushNotes = () => {
    clearDebounce();
    void submitWithEdits(edits);
  };

  const scopeText =
    profile.scope === 'department'
      ? '本档案仅对应所列品牌下的招聘部门，不代表其他子公司或部门。'
      : profile.scope === 'brand'
        ? '这是集团品牌参考，不代表某家子公司或某个团队的工作体验。'
        : profile.scope === 'source'
          ? '企业简称或名称范围尚未明确，本档案仅对应当前招聘来源。'
          : '按招聘中的完整企业名称对应，保留分公司名称；尚未作工商主体核验。';

  const salaryRange =
    hiringProfile.salaryMin != null && hiringProfile.salaryMax != null
      ? hiringProfile.salaryMin === hiringProfile.salaryMax
        ? `${formatMonthlyK(hiringProfile.salaryMin)}/月`
        : `${formatMonthlyK(hiringProfile.salaryMin)}–${formatMonthlyK(hiringProfile.salaryMax)}`
      : null;

  const typeSummary = hiringProfile.typeBreakdown
    .slice(0, 2)
    .map((item) => `${item.label} ${item.count}`)
    .join(' / ');

  const citySummary = hiringProfile.topCities
    .slice(0, 2)
    .map((c) => c.city)
    .join(' · ');

  const currentRatingVal = value('rating');
  const currentNotesVal = value('notes');
  const hasPersonalData = Boolean(currentRatingVal || currentNotesVal.trim());

  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!next && !saving) onClose();
      }}
    >
      <SheetContent className="employer-sheet emp-drawer" showCloseButton={false}>
        <SheetHeader className="emp-drawer-header">
          <div className="emp-drawer-head-row">
            <span className="opp-group-monogram emp-drawer-monogram" aria-hidden="true">
              {monogram}
            </span>
            <div className="emp-drawer-head-main">
              <SheetTitle className="emp-drawer-title">{displayName}</SheetTitle>
              <div className="emp-drawer-tags">
                {hiringProfile.officialDirectCount > 0 && (
                  <span className="opp-group-badge is-brand">官网直招</span>
                )}
                {primarySector && <span className="opp-group-badge is-muted">{primarySector}</span>}
                {profile.brand && profile.scope !== 'brand' && (
                  <span className="opp-group-badge is-muted">集团：{profile.brand}</span>
                )}
                {hiringProfile.asOfDate && (
                  <span className="emp-drawer-updated">更新 {hiringProfile.asOfDate}</span>
                )}
              </div>
            </div>
            <div className="emp-drawer-head-actions">
              <button
                type="button"
                className="btn btn-secondary btn-sm emp-drawer-share-btn"
                onClick={() => void copyCompany()}
                title="复制企业主页分享链接（不含个人评分与备注）"
              >
                {shareCopied ? <Check size={13} /> : <Share2 size={13} />}
                <span>{shareCopied ? '已复制' : '分享'}</span>
              </button>
              <button
                type="button"
                className="icon-btn emp-drawer-close-btn"
                aria-label="关闭"
                title="关闭企业主页"
                disabled={saving}
                onClick={onClose}
              >
                <X size={16} />
              </button>
            </div>
          </div>
          <SheetDescription className="sr-only">
            {scopeText}
            {profile.brand && profile.scope !== 'brand'
              ? `（集团参考：${profile.brand}，个人评分分别保存）`
              : ''}
          </SheetDescription>
          {shareMessage && !shareCopied && (
            <output className="emp-drawer-share-note">{shareMessage}</output>
          )}
        </SheetHeader>

        <div className="emp-drawer-body">
          {/* Compact 4-cell objective summary bar (single-layer, no Box-in-Box) */}
          <section className="emp-drawer-overview" aria-label="企业招聘画像">
            <dl className="emp-drawer-kpis">
              <div className="emp-drawer-kpi">
                <dt>在招机会</dt>
                <dd>
                  <strong>{hiringProfile.activeCount} 条</strong>
                  <small>
                    {hiringProfile.totalCount > hiringProfile.activeCount
                      ? `历史共 ${hiringProfile.totalCount} 条`
                      : complete
                        ? '站内当前在招'
                        : '预览样本'}
                  </small>
                </dd>
              </div>
              <div className="emp-drawer-kpi">
                <dt>参考月薪</dt>
                <dd>
                  <strong className={salaryRange ? 'is-brand' : 'is-muted'}>
                    {salaryRange || '面议/待核'}
                  </strong>
                  <small>
                    {hiringProfile.salaryDisclosedCount > 0
                      ? `公开率 ${hiringProfile.salaryDisclosureRate}%`
                      : '公告未写明'}
                  </small>
                </dd>
              </div>
              <div className="emp-drawer-kpi">
                <dt>招聘结构</dt>
                <dd>
                  <strong>{typeSummary || '综合招聘'}</strong>
                  <small>{hiringProfile.educationBreakdown[0]?.label || '学历见公告'}</small>
                </dd>
              </div>
              <div className="emp-drawer-kpi">
                <dt>工作城市</dt>
                <dd>
                  <strong>{citySummary || '见原公告'}</strong>
                  <small>
                    {hiringProfile.totalCities > 2
                      ? `等 ${hiringProfile.totalCities} 城`
                      : hiringProfile.unknownCityCount > 0 && hiringProfile.topCities.length > 0
                        ? `另有 ${hiringProfile.unknownCityCount} 条未标`
                        : '以公告为准'}
                  </small>
                </dd>
              </div>
            </dl>

            {(companyIntro || hiringProfile.topMajors.length > 0) && (
              <div className="emp-drawer-facts">
                {companyIntro && <p className="emp-drawer-intro">{companyIntro}</p>}
                {hiringProfile.topMajors.length > 0 && (
                  <p className="emp-drawer-majors">
                    <span>高频专业：</span>
                    {hiringProfile.topMajors
                      .slice(0, 6)
                      .map((m) => (m.count > 1 ? `${m.major}(${m.count})` : m.major))
                      .join(' · ')}
                  </p>
                )}
              </div>
            )}
          </section>

          {/* Clickable jump strip when in-site interviews/experiences exist so users spot them immediately */}
          {hasInSiteReputation && (
            <button
              type="button"
              className="emp-drawer-rep-banner"
              onClick={() =>
                reputationSectionRef.current?.scrollIntoView({
                  behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
                    ? 'auto'
                    : 'smooth',
                  block: 'start',
                })
              }
            >
              <span>
                站内已收录{' '}
                <strong>
                  {[
                    repMatch && repMatch.item.interview_count > 0
                      ? `${repMatch.item.interview_count} 条面经`
                      : '',
                    repMatch && repMatch.item.experience_count > 0
                      ? `${repMatch.item.experience_count} 条工作体验`
                      : '',
                    repMatch && repMatch.item.question_count > 0
                      ? `${repMatch.item.question_count} 条讨论`
                      : '',
                    curatedRefs.length > 0 ? `${curatedRefs.length} 条公开面经参考` : '',
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </strong>
              </span>
              <span className="emp-drawer-rep-banner-cta">
                直达查看 <ChevronDown size={13} />
              </span>
            </button>
          )}

          {/* Primary C-Position: Actionable Open Opportunities with direct apply links */}
          <section className="emp-drawer-block" aria-label="企业全部机会">
            <div className="emp-drawer-block-head">
              <div className="emp-drawer-block-title">
                <h3>{complete ? '在招岗位与公告' : '企业机会预览'}</h3>
                <span className="emp-drawer-count">{opportunities.length}</span>
                {majorQuery && matchedMajorCount > 0 && (
                  <span className="emp-drawer-major-pill">
                    含 {matchedMajorCount} 条匹配「{majorQuery}」
                  </span>
                )}
              </div>
              {showRoleFilters && (
                <button
                  type="button"
                  className={`emp-drawer-ghost-btn${filterOpen || activeRoleFilterCount > 0 ? ' is-active' : ''}`}
                  aria-expanded={filterOpen}
                  onClick={() => setFilterOpen((v) => !v)}
                >
                  <SlidersHorizontal size={12} />
                  <span>筛选{activeRoleFilterCount > 0 ? ` (${activeRoleFilterCount})` : ''}</span>
                </button>
              )}
            </div>

            {!complete && (
              <p className="emp-drawer-hint">
                完整索引加载中，当前先展示已读取的预览记录。
              </p>
            )}

            {showRoleFilters && filterOpen && (
              <div className="emp-drawer-role-filters">
                {showRoleSearch && (
                  <div className="emp-drawer-role-search">
                    <Search size={13} />
                    <input
                      type="text"
                      aria-label="在企业岗位中搜索"
                      value={roleQuery}
                      onChange={(event) => {
                        setRoleQuery(event.target.value);
                        setLimit(8);
                      }}
                      placeholder={`在 ${jobs.length} 条岗位中搜名称、专业或城市…`}
                    />
                    {roleQuery && (
                      <button
                        type="button"
                        className="emp-drawer-role-search-clear"
                        aria-label="清空企业岗位搜索"
                        onClick={() => {
                          setRoleQuery('');
                          setLimit(8);
                        }}
                      >
                        <X size={12} />
                      </button>
                    )}
                  </div>
                )}
                {showCitySelect && (
                  <label className="emp-drawer-filter-field">
                    <span>工作城市</span>
                    <select
                      aria-label="企业岗位工作城市"
                      value={city}
                      onChange={(event) => {
                        setCity(event.target.value);
                        setLimit(8);
                      }}
                    >
                      <option>全部城市</option>
                      {cities.map((c) => (
                        <option key={c}>{c}</option>
                      ))}
                    </select>
                  </label>
                )}
                {hasExpiredJobs && (
                  <label className="check-row">
                    <input
                      type="checkbox"
                      checked={history}
                      onChange={(event) => {
                        setHistory(event.target.checked);
                        setLimit(8);
                      }}
                    />
                    <span>含已截止 ({hiringProfile.totalCount - hiringProfile.activeCount})</span>
                  </label>
                )}
                {showCitySelect && (
                  <label className="check-row">
                    <input
                      type="checkbox"
                      checked={includeUnknown}
                      onChange={(event) => {
                        setIncludeUnknown(event.target.checked);
                        setLimit(8);
                      }}
                    />
                    <span>含城市未明确</span>
                  </label>
                )}
              </div>
            )}

            {opportunities.length === 0 ? (
              <div className="emp-drawer-empty">
                <p>当前筛选下暂无在招岗位。</p>
                {activeRoleFilterCount > 0 && (
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() => {
                      setRoleQuery('');
                      setCity('全部城市');
                      setIncludeUnknown(true);
                      setHistory(false);
                      setLimit(8);
                    }}
                  >
                    重置筛选
                  </button>
                )}
                {hasExpiredJobs && !history && (
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() => setHistory(true)}
                  >
                    查看已截止的历史记录 ({hiringProfile.totalCount})
                  </button>
                )}
              </div>
            ) : (
              <div className="emp-drawer-roles">
                {opportunitiesWithTier.slice(0, limit).map(({ row, tier }) => {
                  const { cleanTitle, salary } = extractSalary(row);
                  const roleTitle =
                    cardJobTitle(cleanTitle || row.title, row.company, displayName, row)
                      .replace(/^[\s\-—–_·•|:：/]+/, '')
                      .trim() ||
                    cleanTitle ||
                    row.title;
                  const expired = isExpired(row, now);
                  const countdown = !expired ? getDeadlineCountdown(row.deadline, now) : null;
                  const types = effectiveJobTypes(row).join('/');
                  const edu = formatEducationDisplay(row.education);
                  const eduText =
                    edu && !/待核实|未明确|见原公告/.test(edu) ? edu : '';
                  const loc = locationSummary(row);
                  const { activeChannel } = applyActiveChannel(row, null);
                  const { url: applyUrl, label: applyLabel } = announcementAction(row, activeChannel);
                  const hasDirectApply = Boolean(activeChannel.applicationUrl && applyUrl);
                  const tierLabel =
                    tier === 'direct'
                      ? { text: '专业对口', tone: 'is-direct' }
                      : tier === 'unlimited'
                        ? { text: '专业不限', tone: 'is-unlimited' }
                        : null;

                  return (
                    <article
                      key={row.id}
                      className={`emp-drawer-role${expired ? ' is-expired' : ''}${tier === 'direct' ? ' is-major-match' : ''}`}
                    >
                      <div className="emp-drawer-role-main">
                        <div className="emp-drawer-role-title-row">
                          <button
                            type="button"
                            className="emp-drawer-role-title"
                            onClick={() => onDetail(row)}
                          >
                            {roleTitle}
                          </button>
                          {tierLabel && (
                            <span className={`opp-major-tier-badge ${tierLabel.tone}`}>
                              {tierLabel.text}
                            </span>
                          )}
                        </div>
                        <div className="emp-drawer-role-meta">
                          <span>{[loc, eduText, types].filter(Boolean).join(' · ')}</span>
                          {countdown && countdown.daysLeft >= 0 ? (
                            <span
                              className={`opp-group-countdown${countdown.daysLeft <= 3 ? ' is-urgent' : ''}`}
                            >
                              {' · '}
                              {countdown.daysLeft === 0 ? '今日截止' : `剩 ${countdown.daysLeft} 天`}
                            </span>
                          ) : expired ? (
                            <span className="opp-group-countdown is-expired"> · 已截止</span>
                          ) : row.published_at ? (
                            <span> · 发布 {row.published_at.slice(0, 10)}</span>
                          ) : null}
                        </div>
                      </div>

                      <div className="emp-drawer-role-right">
                        <span className={`emp-drawer-role-sal${salary ? '' : ' is-muted'}`}>
                          {salary || '薪资待核'}
                        </span>
                        {applyUrl ? (
                          <OutLink
                            className={`opp-group-apply-link${hasDirectApply ? ' is-primary' : ''}`}
                            url={applyUrl}
                            onOpen={() => report('event', 'click_apply')}
                          >
                            {applyLabel}
                          </OutLink>
                        ) : (
                          <button
                            type="button"
                            className="opp-group-apply-link"
                            onClick={() => onDetail(row)}
                          >
                            详情
                          </button>
                        )}
                      </div>
                    </article>
                  );
                })}
              </div>
            )}

            {opportunities.length > limit && (
              <button
                type="button"
                className="emp-drawer-more-btn"
                onClick={() => setLimit((v) => v + 20)}
              >
                <span>展开其余 {opportunities.length - limit} 条机会</span>
                <ChevronDown size={13} />
              </button>
            )}
          </section>

          {/* Upcoming Campus Talks — ONLY shown when there actually are talks */}
          {upcoming.length > 0 && (
            <section className="emp-drawer-block" aria-label="企业宣讲安排">
              <div className="emp-drawer-block-head">
                <div className="emp-drawer-block-title">
                  <h3>
                    <CalendarDays size={14} /> 近期宣讲安排
                  </h3>
                  <span className="emp-drawer-count">{upcoming.length}</span>
                </div>
              </div>
              <div className="emp-drawer-events">
                {upcoming.slice(0, eventLimit).map(({ event, job: parent }) => (
                  <article key={event.id} className="emp-drawer-event">
                    <div className="emp-drawer-event-main">
                      <strong>
                        {event.date} {event.start_time || '时间待确认'}
                      </strong>
                      <p>
                        {[event.city || '城市待确认', event.school, event.venue || '场地待确认']
                          .filter(Boolean)
                          .join(' · ')}
                      </p>
                    </div>
                    <button
                      type="button"
                      className="opp-group-apply-link"
                      onClick={() => onDetail(parent)}
                    >
                      详情
                    </button>
                  </article>
                ))}
              </div>
              {upcoming.length > eventLimit && (
                <button
                  type="button"
                  className="emp-drawer-more-btn"
                  onClick={() => setEventLimit((v) => v + 20)}
                >
                  展开更多宣讲（还有 {upcoming.length - eventLimit} 场）
                </button>
              )}
            </section>
          )}

          {/* External Reputation: Full panel if in-site evidence exists, ultra-compact 1-row toolbar if none */}
          <section
            id="emp-drawer-reputation"
            ref={reputationSectionRef}
            className="emp-drawer-block"
            aria-label="面经与外部反馈"
          >
            {hasInSiteReputation ? (
              <>
                <ReputationPanel profile={profile} />
                <PublicEmployerReferences profile={profile} />
                <div className="emp-drawer-ext-bar">
                  <span className="emp-drawer-ext-label">站外补充检索</span>
                  <div className="employer-source-links emp-drawer-ext-links">
                    {employerResearchLinks(keyword).map((source) => (
                      <a
                        key={source.domain}
                        href={source.url}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {source.label}
                        <ArrowUpRight size={12} />
                      </a>
                    ))}
                  </div>
                </div>
              </>
            ) : (
              <div className="emp-drawer-rep-compact">
                <div className="emp-drawer-block-head">
                  <div className="emp-drawer-block-title">
                    <h3>站外口碑检索</h3>
                    <span className="employer-neutral">
                      {reputation.loading ? '索引读取中…' : '评价不足 · 暂无综合分'}
                    </span>
                  </div>
                  <button
                    type="button"
                    className={`emp-drawer-ghost-btn${editKeywordOpen ? ' is-active' : ''}`}
                    aria-expanded={editKeywordOpen}
                    onClick={() => setEditKeywordOpen((v) => !v)}
                  >
                    <Search size={12} />
                    <span>改检索词</span>
                  </button>
                </div>

                {reputation.error && (
                  <p className="emp-drawer-hint">
                    {reputation.error}{' '}
                    <button type="button" className="text-btn" onClick={reputation.retry}>
                      重试
                    </button>
                  </p>
                )}

                {editKeywordOpen && (
                  <div className="emp-drawer-kw-edit">
                    <input
                      aria-label="检索企业名称"
                      value={keyword}
                      maxLength={160}
                      onChange={(event) => setKeyword(event.target.value)}
                      placeholder="输入企业简称或全称以优化外链检索"
                    />
                    {profile.brand && profile.brand !== keyword && (
                      <button
                        type="button"
                        className="text-btn"
                        onClick={() => setKeyword(profile.brand!)}
                      >
                        改用集团名
                      </button>
                    )}
                  </div>
                )}

                <div className="employer-source-links emp-drawer-ext-links">
                  {employerResearchLinks(keyword).map((source) => (
                    <a
                      key={source.domain}
                      href={source.url}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {source.label}
                      <ArrowUpRight size={12} />
                    </a>
                  ))}
                </div>
              </div>
            )}
          </section>

          {/* Personal Intent & Quick Notes: Compact Star Bar + 2-row auto-saving notes */}
          <section className="emp-drawer-block employer-personal" aria-label="我的企业意向">
            <div className="emp-drawer-block-head">
              <div className="emp-drawer-block-title">
                <h3>
                  <Star size={14} /> 我的意向评分
                </h3>
                {(saving || message) && (
                  <output className="emp-drawer-save-status" aria-live="polite">
                    {saving ? '保存中…' : message}
                  </output>
                )}
              </div>
              {hasPersonalData && (
                <button
                  type="button"
                  className="text-btn"
                  disabled={!ready || saving}
                  onClick={() => {
                    clearDebounce();
                    const cleared: Edits = {
                      rating: { value: '', base: current.rating },
                      notes: { value: '', base: current.notes },
                    };
                    setEdits(cleared);
                    void submitWithEdits(cleared);
                  }}
                >
                  清空评分和备注
                </button>
              )}
            </div>

            {error && (
              <p className="emp-drawer-alert" role="alert">
                {error}
              </p>
            )}

            <fieldset className="emp-drawer-stars" aria-label="快捷意向评分">
              {RATING_OPTIONS.map((opt) => {
                const active = currentRatingVal === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    className={`emp-drawer-star-btn${active ? ' is-active' : ''}`}
                    disabled={!ready || saving}
                    aria-pressed={active}
                    onClick={() => changeRating(active ? '' : opt.value)}
                    title={`${opt.short} · ${opt.label}`}
                  >
                    <strong>{opt.short}</strong>
                    <span>{opt.label}</span>
                  </button>
                );
              })}
            </fieldset>

            <label className="emp-drawer-notes-wrap">
              <span className="sr-only">个人备注</span>
              <textarea
                aria-label="个人备注"
                rows={2}
                maxLength={2000}
                disabled={!ready || saving}
                value={currentNotesVal}
                placeholder="记录个人关注点（如双休、薪资结构、面试进度），仅保存在本机浏览器，自动保存…"
                onChange={(event) => changeNotes(event.target.value)}
                onBlur={flushNotes}
              />
            </label>

            {!!conflicts.length && (
              <div className="emp-drawer-conflict" role="alert">
                <p>
                  其他页面更新了{conflicts.map((key) => labels[key]).join('、')}
                  ，你的草稿已保留。
                </p>
                <div className="employer-form-actions">
                  <button
                    type="button"
                    className="btn btn-outline btn-sm"
                    disabled={saving}
                    onClick={() => {
                      clearDebounce();
                      setEdits({});
                      setHasError(false);
                      setMessage('已读取最新保存内容');
                    }}
                  >
                    读取已保存内容
                  </button>
                  <button
                    type="button"
                    className="btn btn-outline btn-sm"
                    disabled={saving}
                    onClick={() => {
                      clearDebounce();
                      void submitWithEdits(edits, true);
                    }}
                  >
                    以当前输入覆盖冲突
                  </button>
                </div>
              </div>
            )}

            {hasError && !conflicts.length && (
              <div className="employer-form-actions">
                <button
                  type="button"
                  className="btn btn-outline btn-sm"
                  disabled={!ready || saving}
                  onClick={() => void submitWithEdits(edits)}
                >
                  重试保存
                </button>
              </div>
            )}
          </section>

          {/* Consolidated Footer Fold: Pre-apply Checklist + All Scope/Compliance Disclaimers */}
          <details className="emp-drawer-footer-fold">
            <summary>
              <span>投递前确认清单与数据口径说明</span>
              <ChevronDown size={14} />
            </summary>
            <div className="emp-drawer-footer-body">
              <div className="emp-drawer-footer-group">
                <strong>投递前建议核对（3 项）</strong>
                <ul className="employer-questions">
                  <li>薪资构成、奖金补贴及试用期折算方式。</li>
                  <li>实际工作城市、所属部门及劳动合同签署主体。</li>
                  <li>作息制度、加班补偿与转正/晋升考核口径。</li>
                </ul>
              </div>
              <div className="emp-drawer-footer-group">
                <strong>归属与数据说明</strong>
                <p>{scopeText}</p>
                <p>
                  招聘画像仅统计本站已收录的公开招聘事实，不代表企业信用结论；站外检索通过必应跳转至第三方公开页面；个人评分与备注仅保存在当前浏览器，可随个人备份导出，不计入公众口碑。
                </p>
                <div className="emp-drawer-providers">
                  {Object.entries(REPUTATION_PROVIDERS).map(([id, source]) => (
                    <p key={id}>
                      <strong>{source.label}：</strong>
                      {source.description}（核对 {source.checked_at}）
                    </p>
                  ))}
                </div>
              </div>
            </div>
          </details>
        </div>
      </SheetContent>
    </Sheet>
  );
}
