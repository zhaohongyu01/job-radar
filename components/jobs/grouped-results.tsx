'use client';

import { memo, useMemo, useState } from 'react';
import { ArrowUpRight, Bookmark, Check, ChevronDown, Search, X } from 'lucide-react';
import { JobTable } from '@/components/job-table';
import { JobCard, OutLink } from '@/components/job-card';
import { HighlightText } from '@/components/highlight-text';
import { EmployerEntry, useEmployerOpen, useEmployerReputation } from '@/components/employer-workspace';
import { resolveEmployer } from '@/lib/employers';
import { matchReputation } from '@/lib/reputation';
import { employerPublicReferences } from '@/lib/reputation-references';
import { cardSummaryFor, fallbackCardSummary } from '@/lib/card-summary';
import { formatMonthlyK } from '@/lib/employer-catalog';
import { buildGroupRoleItems } from '@/lib/grouping';
import type { GroupRoleItem, JobGroup } from '@/lib/grouping';
import { announcementAction, applyActiveChannel } from '@/lib/job-sources';
import { classifyJobMajorTier } from '@/lib/job-major-matcher';
import { report } from '@/lib/rum';
import {
  cardChangeAlert,
  effectiveJobSectors,
  effectiveJobTypes,
  effectiveNewestDate,
  employerBrand,
  formatCompanyDisplay,
  getDeadlineCountdown,
  isExpired,
  isUnread,
  parseSalaryRange,
  personalFor,
  sanitizeDisplayExcerpt,
  selectedWorkCities,
  UNKNOWN_SECTOR,
} from '@/lib/jobs';
import type { Filters, Job, Personal } from '@/lib/jobs';
import type { CardDensity, ViewMode } from '@/lib/browsing';

export type DisplayBlock = JobGroup & { grouped: boolean };

const DEFAULT_VISIBLE_ROLES = 3;
const ROLE_BATCH_SIZE = 16;

export interface GroupedResultsProps {
  displayBlocks: DisplayBlock[];
  viewMode: ViewMode;
  filters: Filters;
  personal: Personal;
  ready: boolean;
  now: number;
  since: string | null;
  cardDensity: CardDensity;
  selectedId: string | null;
  onDetail: (job: Job) => void;
  onLoadDetail?: (job: Job) => Promise<Job | null>;
  onOpenChannels?: (job: Job, channelKey?: string | null, focusChannels?: boolean) => void;
  onRead: (job: Job) => void;
  onReadChange: (job: Job, read: boolean) => void;
  onToggle: (job: Job, key: 'saved' | 'applied' | 'hidden') => void;
  onStageChange: (job: Job, nextStage: NonNullable<Filters['applicationStage']>) => void;
  onCopy: (job: Job) => void;
}

interface GroupedBlockProps extends Omit<GroupedResultsProps, 'displayBlocks'> {
  group: DisplayBlock;
}

function summarizeGroupHeader(jobs: Job[], now: number) {
  let salaryMin = Number.POSITIVE_INFINITY;
  let salaryMax = 0;
  let urgentDays: number | null = null;
  let isDirect = false;
  const cityCounts = new Map<string, number>();
  let sector = '';

  for (const job of jobs) {
    if (!isDirect && employerBrand(job.source_id, job.employer_brand)) {
      isDirect = true;
    }
    if (!sector) {
      const candidate = effectiveJobSectors(job).find(
        (s) => s && s !== UNKNOWN_SECTOR && s !== '综合',
      );
      if (candidate) sector = candidate;
    }
    const sal = parseSalaryRange(job);
    if (sal && Number.isFinite(sal.min) && sal.min > 0) {
      if (sal.min < salaryMin) salaryMin = sal.min;
      const upper = Number.isFinite(sal.max) && sal.max >= sal.min ? sal.max : sal.min;
      if (upper > salaryMax) salaryMax = upper;
    }
    if (job.deadline && !isExpired(job, now)) {
      const cd = getDeadlineCountdown(job.deadline, now);
      if (cd && cd.daysLeft >= 0 && cd.daysLeft <= 3) {
        urgentDays = urgentDays === null ? cd.daysLeft : Math.min(urgentDays, cd.daysLeft);
      }
    }
    for (const c of job.cities || []) {
      if (c && c !== '其他' && c !== '地区待确认') {
        cityCounts.set(c, (cityCounts.get(c) || 0) + 1);
      }
    }
  }

  const salaryRange =
    Number.isFinite(salaryMin) && salaryMax > 0
      ? salaryMin === salaryMax
        ? `${formatMonthlyK(salaryMin)}/月`
        : `${formatMonthlyK(salaryMin)}–${formatMonthlyK(salaryMax)}/月`
      : null;

  const topCities = [...cityCounts.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
    .slice(0, 4)
    .map(([c]) => c);

  return { salaryRange, urgentDays, isDirect, sector, topCities };
}

const GroupedCompanyBlock = memo(function GroupedCompanyBlock({
  group,
  viewMode,
  filters,
  personal,
  ready,
  now,
  since,
  cardDensity,
  selectedId,
  onDetail,
  onLoadDetail,
  onOpenChannels,
  onRead,
  onReadChange,
  onToggle,
  onStageChange,
  onCopy,
}: GroupedBlockProps) {
  const employerActions = useEmployerOpen();
  const reputation = useEmployerReputation();
  const [roleQueryRaw, setRoleQueryRaw] = useState('');
  const [roleVisibleLimit, setRoleVisibleLimit] = useState<number | null>(null);

  const inSiteFeedbackCount = useMemo(() => {
    if (!group.grouped || !group.jobs[0]) return 0;
    const profile = resolveEmployer(group.jobs[0]);
    if (!profile) return 0;
    const match = matchReputation(profile, reputation.index);
    const curated = employerPublicReferences(profile).length;
    return (
      (match
        ? match.item.interview_count + match.item.experience_count + match.item.question_count
        : 0) + curated
    );
  }, [group.grouped, group.jobs, reputation.index]);

  const renderSingleJobs = (jobs: Job[]) =>
    viewMode === 'table' ? (
      <JobTable
        jobs={jobs}
        city={selectedWorkCities(filters)}
        personal={personal}
        ready={ready}
        now={now}
        onDetail={onDetail}
        onRead={onRead}
        onReadChange={onReadChange}
        onToggle={onToggle}
      />
    ) : (
      jobs.map((job) => (
        <JobCard
          key={job.id}
          job={job}
          filters={filters}
          record={personalFor(job, personal)}
          ready={ready}
          now={now}
          since={since}
          density={cardDensity}
          onDetail={onDetail}
          onLoadDetail={onLoadDetail}
          onOpenChannels={onOpenChannels}
          onRead={onRead}
          onReadChange={onReadChange}
          onToggle={onToggle}
          onStageChange={onStageChange}
          onCopy={onCopy}
        />
      ))
    );

  const roleItems = useMemo(
    () => (group.grouped ? buildGroupRoleItems(group.jobs, group.company) : []),
    [group.grouped, group.jobs, group.company],
  );

  const headerStats = useMemo(
    () => (group.grouped ? summarizeGroupHeader(group.jobs, now) : null),
    [group.grouped, group.jobs, now],
  );

  if (!group.grouped) {
    return <div>{renderSingleJobs(group.jobs)}</div>;
  }

  const primaryJob = group.jobs[0];
  const { monogram } = formatCompanyDisplay(
    primaryJob.company,
    primaryJob.title,
    primaryJob.source_id,
    primaryJob.employer_brand,
  );
  const roleQuery = roleQueryRaw.trim().toLowerCase();
  const filteredRoleItems = roleQuery
    ? roleItems.filter((r) => r.searchText.includes(roleQuery))
    : roleItems;

  const baseRoleLimit = roleQuery ? ROLE_BATCH_SIZE : DEFAULT_VISIBLE_ROLES;
  const currentRoleLimit = Math.max(baseRoleLimit, roleVisibleLimit ?? baseRoleLimit);
  const visibleRoles = filteredRoleItems.slice(0, currentRoleLimit);
  const remainingRoleCount = Math.max(0, filteredRoleItems.length - visibleRoles.length);
  const rolesExpanded = currentRoleLimit > baseRoleLimit;
  const isCompact = cardDensity === 'compact';

  const renderRoleRow = (roleItem: GroupRoleItem, idx: number) => {
    const item = roleItem.job;
    const isActive = Boolean(selectedId && selectedId === item.id);
    const rec = personalFor(item, personal);
    const itemApplied = Boolean(rec.applied);
    const itemSaved = Boolean(rec.saved);
    const itemUnread = isUnread(item, personal);
    const expired = isExpired(item, now);
    const countdown = !expired ? getDeadlineCountdown(item.deadline, now) : null;
    const changeAlert = cardChangeAlert(item, now);
    const displayTypes = effectiveJobTypes(item);
    const { activeChannel } = applyActiveChannel(item, null);
    const { url: effectiveApplyUrl, label: effectiveApplyLabel } = announcementAction(item, activeChannel);
    const hasDirectApply = Boolean(activeChannel.applicationUrl && effectiveApplyUrl);
    const majorQuery = (filters.major || '').trim();
    const majorTier =
      majorQuery && (filters.includeUnlimitedMajor || filters.includeUnstatedMajor)
        ? classifyJobMajorTier(item, majorQuery)
        : 'none';
    const majorBadge =
      majorTier === 'direct'
        ? { label: '专业对口', tone: 'is-direct' }
        : majorTier === 'unlimited'
          ? { label: '专业不限', tone: 'is-unlimited' }
          : majorTier === 'unstated'
            ? { label: '综合简章', tone: 'is-unstated' }
            : null;

    const summary = cardSummaryFor(item);
    const rawExcerpt = sanitizeDisplayExcerpt(summary.text);
    const fallback = rawExcerpt ? null : fallbackCardSummary(item);
    const summaryText = rawExcerpt || fallback?.text || '';
    const summaryLabel = rawExcerpt
      ? { company: '单位介绍', responsibilities: '岗位职责', notice: '招聘说明' }[summary.kind]
      : fallback?.label || '';

    const metaParts: string[] = [];
    if (roleItem.city) metaParts.push(roleItem.city);
    if (roleItem.eduShort) metaParts.push(roleItem.eduShort);
    if (displayTypes.length) metaParts.push(displayTypes.join('/'));
    if (roleItem.subUnit) metaParts.push(roleItem.subUnit);

    return (
      <div
        key={item.id || `${group.id}-role-${idx}`}
        className={`opp-group-role-row${isActive ? ' is-active' : ''}${!itemUnread ? ' is-read' : ''}${expired ? ' is-expired' : ''}`}
      >
        <div className="opp-group-role-main">
          <div className="opp-group-role-top">
            <button
              type="button"
              className="opp-group-role-title-btn"
              onClick={() => onDetail(item)}
              onMouseEnter={() => {
                if (onLoadDetail) void onLoadDetail(item);
              }}
            >
              <HighlightText text={roleItem.cleanRole} query={filters.query} />
            </button>
            {roleItem.isBrochure && <span className="opp-group-badge is-muted">简章</span>}
            {majorBadge && (
              <span className={`opp-major-tier-badge ${majorBadge.tone}`}>{majorBadge.label}</span>
            )}
            {changeAlert && (
              <span className={`opp-alert ${changeAlert.tone === 'warning' ? 'is-warning' : ''}`}>
                {changeAlert.text}
              </span>
            )}
            <span className="opp-group-role-facts">
              {metaParts.join(' · ')}
              {countdown && countdown.daysLeft >= 0 && (
                <span className={`opp-group-countdown${countdown.daysLeft <= 3 ? ' is-urgent' : ''}`}>
                  {metaParts.length ? ' · ' : ''}
                  {countdown.daysLeft === 0 ? '今日截止' : `剩 ${countdown.daysLeft} 天`}
                </span>
              )}
              {expired && <span className="opp-group-countdown is-expired"> · 已截止</span>}
            </span>
          </div>
          {!isCompact && summaryText && (
            <p className="opp-group-role-summary">
              <strong>{summaryLabel}：</strong>
              <HighlightText text={summaryText} query={filters.query} />
            </p>
          )}
        </div>

        <div className="opp-group-role-right">
          <span className={`opp-group-role-sal${roleItem.salaryShort ? '' : ' is-muted'}`}>
            {roleItem.salaryShort || '薪资待核实'}
          </span>
          <div className="opp-group-role-actions">
            {itemApplied ? (
              <span className="opp-group-applied-pill" title="已标记投递">
                <Check size={12} /> 已投
              </span>
            ) : null}
            {effectiveApplyUrl ? (
              <OutLink
                className={`opp-group-apply-link${hasDirectApply ? ' is-primary' : ''}`}
                url={effectiveApplyUrl}
                onOpen={() => {
                  report('event', 'click_apply');
                  onRead(item);
                }}
              >
                {effectiveApplyLabel}
              </OutLink>
            ) : (
              <button
                type="button"
                className="opp-group-apply-link"
                onClick={() => onDetail(item)}
              >
                {effectiveApplyLabel || '详情'}
              </button>
            )}
            <button
              type="button"
              className={`opp-group-bm-btn${itemSaved ? ' is-saved' : ''}`}
              disabled={!ready}
              aria-pressed={itemSaved}
              aria-label={`${itemSaved ? '取消收藏' : '收藏'}：${roleItem.rawRole}`}
              title={itemSaved ? '取消收藏' : '收藏岗位'}
              onClick={() => onToggle(item, 'saved')}
            >
              <Bookmark size={14} fill={itemSaved ? 'currentColor' : 'none'} />
            </button>
          </div>
        </div>
      </div>
    );
  };

  return (
    <article className="opp-group" aria-label={`${group.company} 在招岗位聚合`}>
      <div className="opp-group-head">
        <div className="opp-group-identity">
          <span className="opp-group-monogram" aria-hidden="true">
            {monogram}
          </span>
          <div className="opp-group-head-main">
            <div className="opp-group-title">
              <EmployerEntry job={primaryJob} name={group.company} />
              {headerStats?.isDirect && <span className="opp-group-badge is-brand">官网直招</span>}
              {headerStats?.sector && <span className="opp-group-badge is-muted">{headerStats.sector}</span>}
              {headerStats?.urgentDays !== null && headerStats?.urgentDays !== undefined && (
                <span className="opp-group-badge is-urgent">
                  {headerStats.urgentDays === 0 ? '今日截止' : `剩 ${headerStats.urgentDays} 天截止`}
                </span>
              )}
            </div>
            <div className="opp-group-sub">
              <span>
                匹配 <strong>{group.jobs.length}</strong> 岗
              </span>
              {headerStats && headerStats.topCities.length > 0 && (
                <span>工作地：{headerStats.topCities.join(' / ')}</span>
              )}
              <span>
                {group.label} · 最新 {effectiveNewestDate(primaryJob, now) || '日期未明确'}
              </span>
            </div>
          </div>
        </div>

        <div className="opp-group-head-right">
          {headerStats?.salaryRange && (
            <div className="opp-group-salary-range">
              <strong>{headerStats.salaryRange}</strong>
              <small>参考薪资区间</small>
            </div>
          )}
          {employerActions && (
            <button
              type="button"
              className="btn btn-secondary btn-sm opp-group-home-btn"
              onClick={() => employerActions.open(primaryJob)}
            >
              <span>企业主页</span>
              <ArrowUpRight size={13} />
            </button>
          )}
        </div>
      </div>

      <div className="opp-group-role-rows" aria-label={`${group.company}在招岗位列表`}>
        {visibleRoles.map((roleItem, idx) => renderRoleRow(roleItem, idx))}
        {roleQuery && filteredRoleItems.length === 0 && (
          <div className="opp-group-role-empty-row">未找到匹配「{roleQueryRaw}」的本企业岗位</div>
        )}
      </div>

      {(group.jobs.length > DEFAULT_VISIBLE_ROLES || employerActions) && (
        <div className="opp-group-foot">
          <div className="opp-group-foot-left">
            {group.jobs.length > DEFAULT_VISIBLE_ROLES && (
              <div className="opp-group-filter">
                <Search size={12} />
                <input
                  type="text"
                  value={roleQueryRaw}
                  onChange={(e) => {
                    setRoleQueryRaw(e.target.value);
                    setRoleVisibleLimit(null);
                  }}
                  placeholder={`在 ${group.jobs.length} 个岗位中筛选…`}
                  aria-label={`筛选${group.company}在招岗位`}
                />
                {roleQueryRaw && (
                  <button
                    type="button"
                    className="opp-group-filter-clear"
                    aria-label="清空本组岗位筛选"
                    onClick={() => {
                      setRoleQueryRaw('');
                      setRoleVisibleLimit(null);
                    }}
                  >
                    <X size={12} />
                  </button>
                )}
              </div>
            )}
          </div>

          <div className="opp-group-foot-actions">
            {remainingRoleCount > 0 && (
              <button
                type="button"
                className="opp-group-foot-btn"
                aria-expanded={rolesExpanded}
                onClick={() =>
                  setRoleVisibleLimit(
                    (prev) => (prev ?? DEFAULT_VISIBLE_ROLES) + ROLE_BATCH_SIZE,
                  )
                }
              >
                <span>展开其余 {remainingRoleCount} 个岗位</span>
                <ChevronDown size={13} />
              </button>
            )}
            {rolesExpanded && !roleQuery && (
              <button
                type="button"
                className="opp-group-foot-btn is-collapse"
                onClick={() => setRoleVisibleLimit(null)}
              >
                <span>收起其余岗位</span>
              </button>
            )}
            {employerActions && inSiteFeedbackCount > 0 && (
              <button
                type="button"
                className="opp-group-foot-btn"
                onClick={() => employerActions.open(primaryJob, { section: 'reputation' })}
              >
                <span>面经与反馈 ({inSiteFeedbackCount})</span>
              </button>
            )}
            {employerActions && (
              <button
                type="button"
                className="opp-group-foot-btn is-primary"
                onClick={() => employerActions.open(primaryJob)}
              >
                <span>查看企业画像与全部岗位</span>
                <ArrowUpRight size={13} />
              </button>
            )}
          </div>
        </div>
      )}
    </article>
  );
});

export const GroupedResults = memo(function GroupedResults({
  displayBlocks,
  ...rest
}: GroupedResultsProps) {
  return (
    <>
      {displayBlocks.map((group) => (
        <GroupedCompanyBlock key={group.id} group={group} {...rest} />
      ))}
    </>
  );
});
