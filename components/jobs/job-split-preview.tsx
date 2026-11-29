'use client';

import { useEffect, useMemo, useState } from 'react';
import {
  ArrowUpRight,
  Bookmark,
  Briefcase,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clock3,
  Columns2,
  GraduationCap,
  MapPin,
  Maximize2,
  X,
} from 'lucide-react';
import type { Filters, Job, Personal } from '@/lib/jobs';
import {
  effectiveJobTypes,
  externalUrl,
  formatEducationDisplay,
  getDeadlineCountdown,
  isExpired,
  isUnread,
  personalFor,
} from '@/lib/jobs';
import { applyActiveChannel } from '@/lib/job-sources';
import { buildGroupRoleItems } from '@/lib/grouping';
import type { GroupRoleItem } from '@/lib/grouping';
import { cardSummaryFor } from '@/lib/card-summary';
import {
  buildLocationPresentation,
  formatDetailTitle,
  parseStructuredJobBody,
} from '@/lib/job-detail-format';
import { StructuredJobProse } from '@/components/jobs/structured-job-prose';
import { EmployerEntry } from '@/components/employer-workspace';
import { APPLICATION_STAGES } from '@/lib/personal-records';
import { report } from '@/lib/rum';
import { formatDate } from '@/components/job-card';

export interface JobSplitPreviewProps {
  selected: Job | null;
  fallbackJob: Job | null;
  detailLoading: boolean;
  detailError: string;
  personal: Personal;
  ready: boolean;
  now: number;
  currentIndex: number;
  totalCount: number;
  siblingJobs?: Job[];
  initialChannelKey?: string | null;
  onSelectJob: (job: Job) => void;
  onSelectSibling?: (job: Job) => void;
  onNavigate: (delta: -1 | 1) => void;
  onToggle: (job: Job, key: 'saved' | 'applied' | 'hidden') => void;
  onStageChange: (job: Job, stage: NonNullable<Filters['applicationStage']>) => void;
  onRead: (job: Job) => void;
  onExpandFull: (job: Job) => void;
  onCloseSplit: () => void;
}

const SPLIT_SIBLINGS_INITIAL = 8;

export function JobSplitPreview({
  selected,
  fallbackJob,
  detailLoading,
  detailError,
  personal,
  ready,
  now,
  currentIndex,
  totalCount,
  siblingJobs = [],
  initialChannelKey = null,
  onSelectJob,
  onSelectSibling,
  onNavigate,
  onToggle,
  onStageChange,
  onRead,
  onExpandFull,
  onCloseSplit,
}: JobSplitPreviewProps) {
  const job = selected ?? fallbackJob;
  const [channelSelection, setChannelSelection] = useState<{ jobId: string; key: string | null }>({
    jobId: '',
    key: null,
  });
  const [expandedSiblingKey, setExpandedSiblingKey] = useState<string | null>(null);

  const effectiveChannelKey =
    job && channelSelection.jobId === job.id ? channelSelection.key : initialChannelKey;
  const channelView = useMemo(
    () => (job ? applyActiveChannel(job, effectiveChannelKey) : null),
    [job, effectiveChannelKey],
  );
  const activeJob = channelView?.jobView ?? job;
  const channels = channelView?.channels ?? [];
  const activeChannel = channelView?.activeChannel ?? null;

  const siblingRoleItems = useMemo(
    () => (siblingJobs.length > 1 ? buildGroupRoleItems(siblingJobs) : []),
    [siblingJobs],
  );
  const siblingGroupKey = siblingJobs[0]?.id ?? '';
  const siblingIndex = useMemo(
    () => (job && siblingJobs.length > 1 ? siblingJobs.findIndex((j) => j.id === job.id) : -1),
    [job, siblingJobs],
  );
  const siblingsOpen = expandedSiblingKey === siblingGroupKey || siblingIndex >= SPLIT_SIBLINGS_INITIAL;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.isContentEditable ||
          Boolean(target.closest('input, textarea, select, [contenteditable="true"], [role="dialog"]')))
      ) {
        return;
      }
      if (event.key === 'j' || event.key === 'J') {
        event.preventDefault();
        if (!selected && fallbackJob) {
          onSelectJob(fallbackJob);
        } else {
          onNavigate(1);
        }
      } else if (event.key === 'k' || event.key === 'K') {
        event.preventDefault();
        if (!selected && fallbackJob) {
          onSelectJob(fallbackJob);
        } else {
          onNavigate(-1);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [selected, fallbackJob, onSelectJob, onNavigate]);

  if (!job || !activeJob) {
    return (
      <aside className="split-preview" aria-label="分栏速览面板">
        <div className="split-preview-empty">
          <Columns2 size={22} />
          <p>当前筛选暂无可预览机会</p>
          <button type="button" className="btn btn-secondary btn-sm" onClick={onCloseSplit}>
            退出分栏速览
          </button>
        </div>
      </aside>
    );
  }

  const record = personalFor(job, personal);
  const saved = Boolean(record.saved);
  const applied = Boolean(record.applied);
  const expired = isExpired(job, now);
  const countdown = getDeadlineCountdown(job.deadline, now);
  const titleInfo = formatDetailTitle(activeJob);
  const locInfo = buildLocationPresentation(job);
  const structuredBody = parseStructuredJobBody(
    activeJob,
    activeJob.body || cardSummaryFor(activeJob).text || '',
  );
  const displayEducation =
    formatEducationDisplay(job.education, '') ||
    structuredBody.extractedEducation ||
    '学历未注明';
  const displayTypes = effectiveJobTypes(job);
  const applyHref = externalUrl(
    activeChannel && !activeChannel.isPrimary
      ? activeChannel.applicationUrl || activeJob.source_url
      : activeJob.application_url || activeJob.source_url,
  );
  const applyLabel =
    activeChannel && !activeChannel.isPrimary
      ? activeChannel.applicationUrl
        ? '前往投递'
        : '查看该源公告'
      : activeJob.application_url
        ? '前往投递'
        : '查看原公告';
  const currentStageKey = record.application_stage || (applied ? 'applied' : 'planned');
  const isHydrating = Boolean(selected && selected.id === job.id && detailLoading && !job.body);
  const compactLocation =
    locInfo.chips.length > 5
      ? `${locInfo.chips.slice(0, 5).join(' / ')} 等 ${locInfo.chips.length} 城`
      : locInfo.chips.length > 0
        ? locInfo.chips.join(' / ')
        : locInfo.fallbackText;
  const positions = job.positions || job.position_matches || [];

  const handleSiblingClick = (item: Job) => {
    if (onSelectSibling) {
      onSelectSibling(item);
    } else {
      onSelectJob(item);
    }
  };

  const renderSiblingChip = (roleItem: GroupRoleItem, idx: number) => {
    const item = roleItem.job;
    const isActive = item.id === job.id;
    const rec = personalFor(item, personal);
    const itemApplied = Boolean(rec.applied);
    const itemSaved = Boolean(rec.saved);
    const itemUnread = isUnread(item, personal);
    const stateClass = itemApplied
      ? ' is-applied'
      : itemSaved
        ? ' is-saved'
        : !itemUnread
          ? ' is-read'
          : '';
    return (
      <button
        key={item.id || `split-sibling-${idx}`}
        type="button"
        className={`opp-group-role-chip${isActive ? ' is-active' : ''}${stateClass}`}
        onClick={() => handleSiblingClick(item)}
        title={`${roleItem.rawRole}${roleItem.tooltipMeta ? ` · ${roleItem.tooltipMeta}` : ''}`}
      >
        {itemApplied && (
          <>
            <span className="opp-group-role-status" aria-hidden="true">✓</span>
            <span className="sr-only">已投递</span>
          </>
        )}
        {!itemApplied && itemSaved && (
          <>
            <span className="opp-group-role-status" aria-hidden="true">★</span>
            <span className="sr-only">已收藏</span>
          </>
        )}
        <span className="opp-group-role-name">{roleItem.cleanRole}</span>
        {roleItem.suffix && <span className="opp-group-role-meta">{roleItem.suffix}</span>}
        {roleItem.salaryShort && (
          <span className="opp-group-role-salary">{roleItem.salaryShort}</span>
        )}
      </button>
    );
  };

  return (
    <aside className="split-preview" aria-label="分栏速览详情">
      <header className="split-preview-bar">
        <span className="split-preview-badge">
          <Columns2 size={13} />
          {selected ? '分栏速览' : '首条速览（点击卡片加载全文）'}
        </span>
        <div className="split-preview-nav">
          {selected && totalCount > 1 && currentIndex >= 0 && (
            <>
              <button
                type="button"
                className="icon-btn"
                aria-label="上一条（K）"
                title="上一条（快捷键 K）"
                disabled={currentIndex <= 0}
                onClick={() => onNavigate(-1)}
              >
                <ChevronLeft size={15} />
              </button>
              <span className="split-preview-pos">
                {currentIndex + 1} / {totalCount}
              </span>
              <button
                type="button"
                className="icon-btn"
                aria-label="下一条（J）"
                title="下一条（快捷键 J）"
                disabled={currentIndex >= totalCount - 1}
                onClick={() => onNavigate(1)}
              >
                <ChevronRight size={15} />
              </button>
            </>
          )}
          <button
            type="button"
            className="icon-btn"
            aria-label="展开完整详情抽屉"
            title="展开完整双栏抽屉与跟进笔记"
            onClick={() => onExpandFull(job)}
          >
            <Maximize2 size={14} />
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label="关闭分栏速览"
            title="退出分栏速览，恢复校园日程栏"
            onClick={onCloseSplit}
          >
            <X size={15} />
          </button>
        </div>
      </header>

      <div className="split-preview-scroll">
        <div className="split-preview-head">
          <div className="split-preview-company">
            <EmployerEntry job={job} name={titleInfo.displayCompany} />
            {titleInfo.salary && <span className="opp-salary">{titleInfo.salary}</span>}
          </div>
          <h3 className="split-preview-title">
            {titleInfo.title}
            {titleInfo.atsCode && <span className="detail-ats-code">{titleInfo.atsCode}</span>}
          </h3>

          <ul className="split-preview-facts">
            <li>
              <MapPin size={13} />
              <span>{compactLocation}</span>
            </li>
            <li>
              <GraduationCap size={13} />
              <span>{displayEducation}</span>
            </li>
            <li>
              <Briefcase size={13} />
              <span>
                {displayTypes.join(' / ') || '类型待核实'}
                {job.graduation_years.length > 0 ? ` · ${job.graduation_years.join('/')}届` : ''}
              </span>
            </li>
            <li>
              <Clock3 size={13} />
              <span>
                {job.deadline
                  ? `${expired ? '已截止' : countdown?.text || '公告截止'} · ${formatDate(job.deadline, false)}`
                  : '截止日期待核实'}
              </span>
            </li>
          </ul>

          <div className="split-preview-actions">
            <button
              type="button"
              className={`btn btn-sm ${saved ? 'btn-primary' : 'btn-secondary'}`}
              disabled={!ready}
              onClick={() => onToggle(job, 'saved')}
            >
              <Bookmark size={14} fill={saved ? 'currentColor' : 'none'} />
              <span>{saved ? '已收藏' : '收藏'}</span>
            </button>
            <button
              type="button"
              className={`btn btn-sm ${applied ? 'btn-tonal' : 'btn-secondary'}`}
              disabled={!ready}
              onClick={() => onToggle(job, 'applied')}
            >
              <Check size={14} />
              <span>{applied ? APPLICATION_STAGES[currentStageKey] : '标记已投'}</span>
            </button>
            {applied && (
              <select
                className="field-select split-stage-select"
                aria-label="跟进阶段"
                value={currentStageKey}
                onChange={(e) =>
                  onStageChange(job, e.target.value as NonNullable<Filters['applicationStage']>)
                }
              >
                {Object.entries(APPLICATION_STAGES).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            )}
            {applyHref && (
              <a
                href={applyHref}
                target="_blank"
                rel="noopener noreferrer"
                className="btn btn-primary btn-sm split-apply-cta"
                onClick={() => {
                  report('event', 'click_apply');
                  onRead(job);
                }}
              >
                <span>{applyLabel}</span>
                <ArrowUpRight size={14} />
              </a>
            )}
          </div>
        </div>

        {!selected && (
          <div className="split-preview-load-bar">
            <span>点击左侧任意卡片，或按键盘 J / K 键即可逐条速览完整正文</span>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              onClick={() => onSelectJob(job)}
            >
              加载本条全文
            </button>
          </div>
        )}

        {channels.length > 1 && (
          <section className="split-preview-sec split-channels" aria-label="多发布渠道切换">
            <h4>发布渠道（{channels.length}）</h4>
            <div className="split-channel-list">
              {channels.map((ch) => {
                const isActive = activeChannel?.key === ch.key;
                return (
                  <button
                    key={ch.key}
                    type="button"
                    disabled={ch.previewOnly}
                    aria-pressed={isActive}
                    className={`toggle-chip toggle-chip-xs${isActive ? ' is-active' : ''}`}
                    title={
                      ch.previewOnly
                        ? '点击「加载本条全文」后可切换查看该渠道正文'
                        : `${ch.sourceName}${ch.publishedAt ? ` · ${ch.publishedAt}` : ''}`
                    }
                    onClick={() => {
                      if (!ch.previewOnly) {
                        setChannelSelection({
                          jobId: job.id,
                          key: ch.isPrimary ? null : ch.key,
                        });
                      }
                    }}
                  >
                    <span>{ch.sourceName}</span>
                    {ch.isPrimary && <small>主</small>}
                  </button>
                );
              })}
            </div>
          </section>
        )}

        {siblingRoleItems.length > 1 && (
          <section className="split-preview-sec split-siblings" aria-label="同企本批次其余在招岗位">
            <div className="detail-siblings-head">
              <h4>同企本批次岗位</h4>
              <span className="detail-siblings-count">
                {siblingIndex >= 0
                  ? `${siblingIndex + 1} / ${siblingRoleItems.length}`
                  : `共 ${siblingRoleItems.length} 个`}
              </span>
            </div>
            <div className="opp-group-role-list">
              {(siblingsOpen
                ? siblingRoleItems.slice(0, 48)
                : siblingRoleItems.slice(0, SPLIT_SIBLINGS_INITIAL)
              ).map((roleItem, idx) => renderSiblingChip(roleItem, idx))}
            </div>
            {siblingRoleItems.length > SPLIT_SIBLINGS_INITIAL && (
              <div className="opp-group-roles-actions">
                <button
                  type="button"
                  className="opp-group-roles-btn"
                  onClick={() =>
                    setExpandedSiblingKey((prev) =>
                      prev === siblingGroupKey ? null : siblingGroupKey,
                    )
                  }
                >
                  <span>
                    {siblingsOpen
                      ? '收起其余岗位'
                      : `展开其余 ${Math.min(48, siblingRoleItems.length) - SPLIT_SIBLINGS_INITIAL} 个岗位`}
                  </span>
                  <ChevronDown size={12} />
                </button>
              </div>
            )}
          </section>
        )}

        {positions.length > 0 && (
          <section className="split-preview-sec">
            <h4>包含岗位（{positions.length}）</h4>
            <div className="split-pos-list">
              {positions.slice(0, 12).map((pos, idx) => (
                <div key={`${pos.name}-${idx}`} className="split-pos-item">
                  <strong>{pos.name}</strong>
                  <small>
                    {[pos.city, pos.education, (pos.majors || []).slice(0, 3).join('、')]
                      .filter(Boolean)
                      .join(' · ') || '条件见正文'}
                  </small>
                </div>
              ))}
              {positions.length > 12 && (
                <button
                  type="button"
                  className="text-btn"
                  onClick={() => onExpandFull(job)}
                >
                  查看全部 {positions.length} 个岗位明细 →
                </button>
              )}
            </div>
          </section>
        )}

        <section className="split-preview-sec">
          <h4>{activeJob.kind === '具体岗位' ? '职位详情' : '公告正文'}</h4>
          {isHydrating ? (
            <div aria-busy="true">
              <div className="opp-skeleton" style={{ height: 16, marginBottom: 8 }} />
              <div className="opp-skeleton" style={{ height: 16, marginBottom: 8, width: '90%' }} />
              <div className="opp-skeleton" style={{ height: 16, width: '75%' }} />
            </div>
          ) : detailError && selected?.id === job.id ? (
            <p className="small text-danger">{detailError}</p>
          ) : structuredBody.sections.length > 0 ? (
            <div className="split-preview-prose">
              <StructuredJobProse
                sections={structuredBody.sections}
                fallbackMetaCount={structuredBody.extraMeta.length}
              />
            </div>
          ) : (
            <p className="small muted">暂无提取正文，请点击上方按钮查看原公告。</p>
          )}
        </section>
      </div>
    </aside>
  );
}
