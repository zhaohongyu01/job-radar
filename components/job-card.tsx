import { memo, useState, useMemo, useId } from 'react';
import type { ReactNode, MouseEvent } from 'react';
import {
  AlertCircle,
  ArrowUpRight,
  Bookmark,
  Briefcase,
  Check,
  ChevronDown,
  Clock3,
  Copy,
  EyeOff,
  GraduationCap,
  Mail,
  MapPin,
  MoreHorizontal,
  Share2,
} from 'lucide-react';
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover';
import {
  externalUrl,
  sdeiPositionListUrl,
  getDeadlineCountdown,
  getLifecycleStage,
  cardChangeAlert,
  isExpired,
  publicationText,
  locationMatch,
  locationSummary,
  personalFor,
  selectedWorkCities,
  formatCompanyDisplay,
  effectiveJobTypes,
  effectiveEventCity,
  effectiveJobSectors,
  formatEducationDisplay,
  cardJobTitle,
  sanitizeDisplayExcerpt,
  chinaDayStart,
  formatDeadlineDisplay,
  formatShanghaiDate,
} from '@/lib/jobs';
import type { Job, Personal, PersonalRecord, Filters } from '@/lib/jobs';
import { HighlightText } from '@/components/highlight-text';
import { TalkEvents } from '@/components/talk-events';
import { assessOpportunityValidity } from '@/lib/opportunity-validity';
import { positionMatches } from '@/lib/eligibility';
import { classifyJobMajorTier } from '@/lib/job-major-matcher';
import { report } from '@/lib/rum';
import { extractSalary } from '@/lib/salary-display';
import { EmployerEntry } from '@/components/employer-workspace';
import { APPLICATION_STAGES } from '@/lib/personal-records';
import { cardSummaryFor, fallbackCardSummary } from '@/lib/card-summary';
import { announcementAction, applyActiveChannel } from '@/lib/job-sources';

export { extractSalary } from '@/lib/salary-display';

export function cleanExcerpt(excerpt: string | null | undefined): string {
  if (!excerpt) return '';
  return excerpt.replace(/^[\s*•·-]+/, '').trim();
}

export function formatDate(value: string | null | undefined, time = false) {
  return formatShanghaiDate(value, time);
}

export function OutLink({
  url,
  children,
  primary = false,
  onOpen,
  className,
}: {
  url: string | null | undefined;
  children: ReactNode;
  primary?: boolean;
  onOpen?: () => void;
  /** Overrides the legacy primary-link / quiet-link classes. */
  className?: string;
}) {
  const href = externalUrl(url);
  return href ? (
    <a
      href={href}
      onClick={onOpen}
      target="_blank"
      rel="noopener noreferrer"
      className={className ?? (primary ? 'primary-link' : 'quiet-link')}
    >
      {children}
      <ArrowUpRight size={15} />
    </a>
  ) : null;
}

/** Stable, purely decorative tone so the same employer is recognisable while scanning. */
function monogramTone(name: string) {
  let hash = 0;
  for (const char of name) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return String(hash % 6);
}

export interface JobCardProps {
  job: Job;
  filters: Filters;
  record?: PersonalRecord;
  personal?: Personal;
  ready: boolean;
  now: number;
  since: string | null;
  density?: 'standard' | 'compact';
  onDetail: (job: Job) => void;
  onLoadDetail?: (job: Job) => Promise<Job | null>;
  onOpenChannels?: (job: Job, channelKey?: string | null, focusChannels?: boolean) => void;
  onRead: (job: Job) => void;
  onReadChange: (job: Job, read: boolean) => void;
  onToggle: (job: Job, key: 'saved' | 'applied' | 'hidden') => void;
  onStageChange?: (job: Job, stage: NonNullable<Filters['applicationStage']>) => void;
  onCopy: (job: Job) => void;
}

function JobCardInner({
  job,
  filters,
  record,
  personal,
  ready,
  now,
  since,
  density = 'standard',
  onDetail,
  onLoadDetail,
  onOpenChannels,
  onRead,
  onReadChange,
  onToggle,
  onStageChange,
  onCopy,
}: JobCardProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [copiedTitle, setCopiedTitle] = useState(false);
  const [hydratedDetail, setHydratedDetail] = useState<Job | null>(null);
  const [sourcesLoading, setSourcesLoading] = useState(false);
  const [channelSelection, setChannelSelection] = useState<{ jobId: string; key: string | null }>({
    jobId: '',
    key: null,
  });
  const workCities = selectedWorkCities(filters);
  const hasCityFilter = workCities.length > 0;
  const locationScopes = workCities.map((city) => locationMatch(job, city));
  const matchedCityLabel = workCities.filter((_, index) => locationScopes[index] === 'exact').join(' / ');
  const possibleCityLabel = workCities.filter((_, index) => locationScopes[index] === 'possible').join(' / ');
  const talkCityLabel = [
    ...new Set(
      job.talk_events
        ?.filter(
          (event) =>
            workCities.includes(effectiveEventCity(event) || '') &&
            event.status !== 'cancelled' &&
            Date.parse(`${event.date}T${event.end_time || '23:59'}:00+08:00`) >= now,
        )
        .map((event) => effectiveEventCity(event)),
    ),
  ].join(' / ');
  const location =
    !workCities.length || locationScopes.includes('exact')
      ? 'exact'
      : locationScopes.includes('possible')
        ? 'possible'
        : 'unknown';
  const hasSelectedCityTalk = Boolean(
    filters.includeRelatedTalks &&
      job.talk_events?.some(
        (event) =>
          workCities.includes(effectiveEventCity(event) || '') &&
          event.status !== 'cancelled' &&
          Date.parse(`${event.date}T${event.end_time || '23:59'}:00+08:00`) >= now,
      ),
  );

  const personalRecord = useMemo(
    () =>
      record ??
      (personal
        ? personalFor(job, personal)
        : { saved: false, applied: false, hidden: false }),
    [record, personal, job],
  );
  const saved = Boolean(personalRecord.saved);
  const applied = Boolean(personalRecord.applied);
  const expired = isExpired(job, now);
  const unread = personalRecord.readAt
    ? Date.parse(job.updated_at) > Date.parse(personalRecord.readAt)
    : true;
  const countdown = getDeadlineCountdown(job.deadline, now);
  const { cleanTitle, salary } = extractSalary(job);
  const summary = cardSummaryFor(job);
  const rawExcerptText = sanitizeDisplayExcerpt(summary.text);
  const fallbackSummary = rawExcerptText ? null : fallbackCardSummary(job);
  const excerptText = rawExcerptText || fallbackSummary?.text || '';
  const summaryId = useId();
  const summaryLabel = rawExcerptText
    ? { company: '单位介绍', responsibilities: '岗位职责', notice: '招聘说明' }[summary.kind]
    : fallbackSummary?.label || '招聘说明';
  const stageInfo = getLifecycleStage(job, now);
  const changeAlert = cardChangeAlert(job, now);
  const { displayCompany, monogram } = formatCompanyDisplay(job.company, cleanTitle, job.source_id);
  const displayTitle = cardJobTitle(cleanTitle, job.company, displayCompany, job);
  const displayTypes = effectiveJobTypes(job);
  const displayEducation = formatEducationDisplay(job.education, '学历待核实');
  const isNew = !!since && Date.parse(job.first_seen_at) > Date.parse(since);
  const showStage = !['accepting', 'expired', 'expiring_soon'].includes(stageInfo.stage);
  const validity = assessOpportunityValidity(job, now);
  const showValidityChip =
    job.kind !== '宣讲会' &&
    Boolean(filters.validity && filters.validity !== 'all' && validity.status !== 'unconfirmed');
  const hydratedForCard = hydratedDetail?.id === job.id ? hydratedDetail : null;
  const activeChannelKey = channelSelection.jobId === job.id ? channelSelection.key : null;
  const openDetails = () => {
    if (activeChannelKey && onOpenChannels) onOpenChannels(job, activeChannelKey, false);
    else onDetail(job);
  };
  const channelState = useMemo(
    () => applyActiveChannel(hydratedForCard ?? job, activeChannelKey),
    [hydratedForCard, job, activeChannelKey],
  );
  const activeChannel = channelState.activeChannel;
  const allChannels = channelState.channels;
  const totalSourceCount = allChannels.length;
  const hasMultipleSources = totalSourceCount > 1;
  const effectiveSourceName = activeChannel.sourceName || job.source_name;
  const effectiveSourceUrl = activeChannel.url || job.source_url;
  const {
    url: effectiveApplyUrl,
    label: effectiveApplyLabel,
    listSearch: isListSearchAction,
  } = announcementAction(job, activeChannel);
  const unavailable = activeChannel.isPrimary && job.source_unavailable;
  const handleCopyTitle = () => {
    if (!navigator.clipboard) return;
    void navigator.clipboard
      .writeText(displayTitle)
      .then(() => {
        setCopiedTitle(true);
        window.setTimeout(() => setCopiedTitle(false), 1600);
      })
      .catch(() => {});
  };

  const handleSourcesOpenChange = (nextOpen: boolean) => {
    setSourcesOpen(nextOpen);
    if (
      nextOpen &&
      !hydratedForCard &&
      !job.duplicate_sources?.length &&
      onLoadDetail &&
      !sourcesLoading
    ) {
      setSourcesLoading(true);
      void onLoadDetail(job)
        .then((loaded) => {
          if (loaded) setHydratedDetail(loaded);
        })
        .finally(() => setSourcesLoading(false));
    }
  };

  const deadlineState = expired
    ? 'is-closed'
    : countdown?.urgency === 'urgent'
      ? 'is-urgent'
      : countdown?.urgency === 'warning'
        ? 'is-warning'
        : '';

  const matchingPositions = useMemo(
    () =>
      (job.position_matches || job.positions || []).filter((position) =>
        positionMatches(position, {
          cities: selectedWorkCities(filters),
          education: filters.education,
          major: filters.major || '',
          year: filters.type === '校招' ? filters.year : '全部',
          includeUnknown: filters.includeUncertain,
          includeUnlimitedMajor: Boolean(filters.includeUnlimitedMajor),
          includeUnstatedNotices: job.kind === '招聘公告' && Boolean(filters.includeUnstatedMajor),
        }),
      ),
    [job.kind, job.position_matches, job.positions, filters],
  );

  const activePositionPills = useMemo(() => {
    if (!filters.query.trim() && !(filters.major || '').trim()) return [];
    return [...new Set(matchingPositions.map((position) => position.name).filter(Boolean))].slice(0, 3);
  }, [filters.query, filters.major, matchingPositions]);

  const directEmail = (hydratedForCard ?? job).emails?.[0];
  const [copiedEmail, setCopiedEmail] = useState(false);
  const handleCopyEmail = (e: MouseEvent) => {
    e.stopPropagation();
    if (directEmail) {
      if (!navigator.clipboard) return openDetails();
      void navigator.clipboard.writeText(directEmail).then(() => {
        setCopiedEmail(true);
        setTimeout(() => setCopiedEmail(false), 2000);
      }).catch(openDetails);
    }
  };

  const isCompact = density === 'compact';
  const currentStageKey = personalRecord.application_stage || (applied ? 'applied' : 'planned');
  const showAppliedStageBadge = Boolean(
    applied || (personalRecord.application_stage && personalRecord.application_stage !== 'planned'),
  );

  const majorTierBadge = useMemo(() => {
    const majorQuery = (filters.major || '').trim();
    if (!majorQuery || (!filters.includeUnlimitedMajor && !filters.includeUnstatedMajor)) {
      return null;
    }
    const tier = classifyJobMajorTier(job, majorQuery);
    if (tier === 'direct') return { label: '专业对口', tone: 'is-direct' };
    if (tier === 'unlimited') return { label: '专业不限', tone: 'is-unlimited' };
    if (tier === 'unstated') return { label: '综合简章', tone: 'is-unstated' };
    return null;
  }, [job, filters.major, filters.includeUnlimitedMajor, filters.includeUnstatedMajor]);

  const effectiveSectors = effectiveJobSectors(job);
  const primaryUnitBadge =
    effectiveSectors[0] && effectiveSectors[0] !== '综合'
      ? { text: effectiveSectors[0], className: 'opp-sector' }
      : job.kind === '具体岗位'
        ? { text: '具体岗位', className: 'opp-tag-sm' }
        : null;

  const statusBadges: ReactNode[] = [];
  if (changeAlert) {
    statusBadges.push(
      <span
        key="change"
        className={`chip opp-alert${changeAlert.tone === 'warning' ? ' is-warning' : ''}`}
        title={changeAlert.text}
      >
        <AlertCircle size={12} />
        <span>{changeAlert.text}</span>
      </span>,
    );
  }
  if (showAppliedStageBadge && statusBadges.length < 2) {
    statusBadges.push(
      <span key="applied-stage" className="chip opp-stage-badge">
        {APPLICATION_STAGES[currentStageKey]}
      </span>,
    );
  }
  if (isNew && statusBadges.length < 2) {
    statusBadges.push(
      <span key="new" className="chip chip-brand">
        新收录
      </span>,
    );
  }
  if (showStage && statusBadges.length < 2) {
    statusBadges.push(
      <span key="lifecycle" className={`chip ${stageInfo.badgeClass}`}>
        {stageInfo.badge}
      </span>,
    );
  }
  if (showValidityChip && statusBadges.length < 2) {
    statusBadges.push(
      <span
        key="validity"
        className={`chip ${validity.status === 'confirmed_open' ? 'chip-brand' : ''}`}
        title={`${validity.reason}；最近核验：${validity.checkedAt || '未知'}`}
      >
        {validity.label}
      </span>,
    );
  }

  return (
    <article
      className={
        'opp-card' +
        (expired ? ' is-expired' : '') +
        (saved ? ' is-saved' : '') +
        (applied ? ' is-applied' : '') +
        (unread ? ' is-unread' : ' is-read') +
        (isCompact ? ' is-compact' : '') +
        (deadlineState ? ` ${deadlineState}` : '')
      }
    >
      <header className="opp-head">
        <div className="opp-logo" data-tone={monogramTone(monogram)} aria-hidden="true">
          {monogram}
        </div>
        <div className="opp-identity">
          <p className="opp-company">
            {unread && (
              <span className="opp-unread-dot" title="未读">
                <span className="sr-only">未读</span>
              </span>
            )}
            <span className="opp-company-name">
              <EmployerEntry job={job} name={displayCompany} />
            </span>
            {primaryUnitBadge && (
              <span className={primaryUnitBadge.className}>{primaryUnitBadge.text}</span>
            )}
            {majorTierBadge && (
              <span className={`opp-major-tier-badge ${majorTierBadge.tone}`}>
                {majorTierBadge.label}
              </span>
            )}
          </p>
          <h2 className="opp-title">
            <button
              type="button"
              className="opp-card-title-btn"
              onClick={openDetails}
            >
              <HighlightText text={displayTitle} query={filters.query} />
            </button>
          </h2>
        </div>
        <div className="opp-aside">
          <div className="opp-quick">
            <button
              type="button"
              className="icon-btn"
              aria-label={(saved ? '取消收藏：' : '收藏：') + job.title}
              title={saved ? '取消收藏' : '收藏'}
              aria-pressed={saved}
              disabled={!ready}
              onClick={() => onToggle(job, 'saved')}
            >
              <Bookmark size={17} fill={saved ? 'currentColor' : 'none'} />
            </button>
          </div>
          {salary && <span className="opp-salary">{salary}</span>}
        </div>
      </header>

      <div className="opp-body">
        <ul className="opp-facts">
          <li title={locationSummary(job)} className="opp-fact-location">
            <MapPin />
            {job.cities.length > 4
              ? `${job.cities.slice(0, 3).join(' / ')} 等 ${job.cities.length} 城市`
              : locationSummary(job)}
            {hasCityFilter && (location !== 'exact' || workCities.length > 1 || job.cities.length > 1) && (
              <span className={'opp-loc-note' + (location === 'exact' ? ' is-exact' : '')}>
                {location === 'exact'
                  ? `工作地含${matchedCityLabel}`
                  : hasSelectedCityTalk
                    ? `宣讲地在${talkCityLabel}，工作地需另核对`
                    : location === 'possible'
                      ? `覆盖全省 / 全国，${possibleCityLabel}岗位待核实`
                      : '工作地点尚未明确'}
              </span>
            )}
          </li>
          <li>
            <GraduationCap />
            {displayEducation}
          </li>
          <li>
            <Briefcase />
            {displayTypes.join(' / ') || '招聘类型待确认'}
            {!!job.graduation_years.length && ` · ${job.graduation_years.join(' / ')} 届`}
            {!!job.position_count && ` · ${job.position_count} 岗`}
          </li>
          <li className={`opp-fact-deadline ${deadlineState}`}>
            <Clock3 />
            {unavailable ? (
              <span>{job.alternate_source_url ? '原公告不可用 · 另有来源' : job.listing_status === 'withdrawn' ? '原公告已失效' : '原公告暂不可用 · 待复核'}</span>
            ) : job.deadline ? (
              <span>
                <strong>{expired ? '已截止' : countdown?.text || '公告截止'}</strong>
                <span className="opp-deadline-date"> · {formatDeadlineDisplay(job.deadline, job.deadline_precision, true)}</span>
              </span>
            ) : (
              <span>截止日期待核实</span>
            )}
          </li>
        </ul>

        {activePositionPills.length > 0 && (
          <div className="opp-positions">
            <span className="opp-positions-label">匹配岗位 {matchingPositions.length}</span>
            {activePositionPills.map((pos, idx) => (
              <span key={idx} className="opp-pos-pill">
                <HighlightText text={pos} query={filters.query} />
              </span>
            ))}
          </div>
        )}

        {job.company_conflict && <p className="opp-note">{job.company_note}</p>}

        {!isCompact && excerptText && (
          <div className="opp-summary">
            <p id={summaryId} className="opp-excerpt">
              <strong className="opp-summary-label">{summaryLabel}：</strong>
              <HighlightText text={excerptText} query={filters.query} />
            </p>
            {summary.source_url && (
              <div className="opp-summary-actions">
                <a
                  href={externalUrl(summary.source_url)}
                  target="_blank"
                  rel="noreferrer"
                  title="介绍摘自同名单位的另一份来源公告，未据此更新本岗位核验时间"
                >
                  介绍来源{summary.source_published_at ? ` · ${summary.source_published_at.slice(0, 10)}` : ''} ↗
                </a>
              </div>
            )}
          </div>
        )}

        {!isCompact && (job.kind === '宣讲会' || hasSelectedCityTalk) && (
          <TalkEvents
            job={job}
            city={workCities}
            now={now}
            limit={2}
            onOpen={() => onRead(job)}
          />
        )}
      </div>

      <footer className="opp-foot">
        <div className="opp-meta">
          <div className="opp-source">
            {(statusBadges.length > 0 || job.provenance === '第三方线索') && (
              <div className="opp-foot-flags">
                {statusBadges.length > 0 && <span className="opp-foot-badges">{statusBadges}</span>}
                {job.provenance === '第三方线索' && (
                  <span className="opp-trust is-unverified">第三方线索 · 待核验</span>
                )}
              </div>
            )}
            <span className="opp-source-text">
              <span className="opp-source-head">
                <span className="opp-source-name">{effectiveSourceName}</span>
                {!activeChannel.isPrimary && (
                  <span className="opp-source-switched">已切源</span>
                )}
                {hasMultipleSources && (
                  <Popover open={sourcesOpen} onOpenChange={handleSourcesOpenChange}>
                    <PopoverTrigger
                      type="button"
                      className="opp-source-trigger"
                      aria-label={`查看并切换全部 ${totalSourceCount} 个发布来源`}
                      title="点击查看全部发布渠道、切换来源或直达对应原公告"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <span>
                        {activeChannel.isPrimary
                          ? `等 ${totalSourceCount} 源`
                          : `共 ${totalSourceCount} 源`}
                      </span>
                      <ChevronDown size={12} />
                    </PopoverTrigger>
                    <PopoverContent
                      align="start"
                      sideOffset={6}
                      className="opp-sources-popover"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <div className="opp-sources-head">
                        <strong>发布渠道（{totalSourceCount}）</strong>
                        <span>点击可切换当前来源，或直接打开原公告</span>
                      </div>
                      {sourcesLoading && (
                        <div className="opp-sources-loading">正在读取全部渠道链接…</div>
                      )}
                      <ul className="opp-sources-list" aria-label="全部发布渠道">
                        {allChannels.map((ch) => {
                          const isActive = ch.key === activeChannel.key;
                          const href = externalUrl(ch.url);
                          return (
                            <li
                              key={ch.key}
                              className={`opp-source-row${isActive ? ' is-active' : ''}`}
                            >
                              <button
                                type="button"
                                aria-pressed={isActive}
                                disabled={Boolean(ch.previewOnly)}
                                className="opp-source-select"
                                onClick={() => {
                                  if (ch.previewOnly) return;
                                  setChannelSelection({
                                    jobId: job.id,
                                    key: ch.isPrimary ? null : ch.key,
                                  });
                                  setSourcesOpen(false);
                                }}
                                title={
                                  ch.previewOnly
                                    ? '渠道链接加载中…'
                                    : `切换当前卡片来源为「${ch.sourceName}」`
                                }
                              >
                                <span className="opp-source-row-name">{ch.sourceName}</span>
                                {isActive ? (
                                  <span className="opp-source-tag is-current">当前</span>
                                ) : ch.isPrimary ? (
                                  <span className="opp-source-tag">主源</span>
                                ) : null}
                                {ch.publishedAt && (
                                  <span className="opp-source-date">{ch.publishedAt}</span>
                                )}
                              </button>
                              {href && !(ch.isPrimary && job.source_unavailable) && (
                                <a
                                  href={href}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="opp-source-ext"
                                  aria-label={`打开${ch.sourceName}原公告`}
                                  title={`直接打开「${ch.sourceName}」原公告`}
                                  onClick={() => onRead(job)}
                                >
                                  <ArrowUpRight size={13} />
                                </a>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                      <button
                        type="button"
                        className="opp-sources-footer-btn"
                        onClick={() => {
                          setSourcesOpen(false);
                          if (onOpenChannels) {
                            onOpenChannels(job, activeChannelKey, true);
                          } else {
                            onDetail(job);
                          }
                        }}
                      >
                        在详情中对比全部 {totalSourceCount} 个来源与原文
                      </button>
                    </PopoverContent>
                  </Popover>
                )}
              </span>
              <span className="opp-source-pub">
                <span className="opp-source-sep" aria-hidden="true">· </span>
                {job.date_label || '发布'} {publicationText(job, now)}
              </span>
              {activeChannel.isPrimary && job.last_verified_at && (
                <span className={`opp-source-verified${unavailable ? ' is-unavailable' : ''}`}>
                  <span className="opp-source-sep" aria-hidden="true">· </span>
                  {unavailable ? '上次可读' : '采集'} {formatDate(job.last_verified_at)}
                </span>
              )}
            </span>
            {sdeiPositionListUrl(effectiveSourceUrl) && (
              <span className="opp-fallback">
                <span className="opp-source-sep" aria-hidden="true">· </span>
                <OutLink
                  className=""
                  url={sdeiPositionListUrl(effectiveSourceUrl)}
                  onOpen={() => onRead(job)}
                >
                  来源岗位列表
                </OutLink>
              </span>
            )}
          </div>
        </div>

        <div className="opp-actions">
          <button type="button" className={`btn btn-sm job-detail-link ${effectiveApplyUrl ? 'btn-ghost' : 'btn-tonal'}`} onClick={openDetails}>
            {effectiveApplyUrl ? '详情' : effectiveApplyLabel}
          </button>
          {isListSearchAction && effectiveApplyUrl && (
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              aria-label={`复制岗位名称：${displayTitle}`}
              onClick={handleCopyTitle}
            >
              {copiedTitle ? <Check size={13} /> : <Copy size={13} />}
              <span>{copiedTitle ? '已复制' : '复制岗位名称'}</span>
            </button>
          )}
          <OutLink
            className={`btn btn-sm opp-apply-cta ${activeChannel.applicationUrl ? 'btn-primary' : 'btn-tonal'}`}
            url={effectiveApplyUrl}
            onOpen={() => {
              report('event', 'click_apply');
              onRead(job);
            }}
          >
            {effectiveApplyLabel}
          </OutLink>

          <Popover open={menuOpen} onOpenChange={setMenuOpen}>
            <PopoverTrigger
              className="btn btn-ghost btn-sm opp-more-btn"
              aria-label={`更多操作：${job.title}`}
              title="更多操作"
            >
              <MoreHorizontal size={16} />
            </PopoverTrigger>
            <PopoverContent align="end" sideOffset={6} className="opp-more-menu">
              <button
                type="button"
                className="opp-more-item"
                disabled={!ready}
                aria-pressed={applied}
                onClick={() => {
                  onToggle(job, 'applied');
                  setMenuOpen(false);
                }}
              >
                <Check size={14} />
                <span>{applied ? '取消已投递（改回待投递）' : '标记已投递'}</span>
              </button>

              {onStageChange && (
                <fieldset className="opp-more-stages" aria-label={`快捷切换阶段：${job.title}`}>
                  <span className="opp-more-stages-label">修改跟进阶段</span>
                  <div className="opp-more-stages-grid">
                    {Object.entries(APPLICATION_STAGES).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        disabled={!ready}
                        className={`opp-more-stage-pill${
                          currentStageKey === key && (applied || personalRecord.application_stage)
                            ? ' is-active'
                            : ''
                        }`}
                        onClick={() => {
                          onStageChange(job, key as NonNullable<Filters['applicationStage']>);
                          setMenuOpen(false);
                        }}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </fieldset>
              )}

              <button
                type="button"
                className="opp-more-item"
                aria-label={`复制岗位信息：${job.title}`}
                onClick={() => {
                  onCopy(job);
                  setMenuOpen(false);
                }}
              >
                <Share2 size={14} />
                <span>分享</span>
              </button>

              <button
                type="button"
                className="opp-more-item"
                disabled={!ready}
                aria-label={`${unread ? '标为已读' : '标为未读'}：${job.title}`}
                onClick={() => {
                  onReadChange(job, unread);
                  setMenuOpen(false);
                }}
              >
                <Clock3 size={14} />
                <span>{unread ? '标为已读' : '标为未读'}</span>
              </button>

              <button
                type="button"
                className="opp-more-item"
                disabled={!ready}
                onClick={() => {
                  onToggle(job, 'hidden');
                  setMenuOpen(false);
                }}
              >
                <EyeOff size={14} />
                <span>{personalRecord.hidden ? '恢复显示' : '不感兴趣'}</span>
              </button>

              {directEmail && (
                <button
                  type="button"
                  className="opp-more-item"
                  onClick={handleCopyEmail}
                >
                  <Mail size={14} />
                  <span>{copiedEmail ? '已复制投递邮箱' : `${unavailable ? '历史投递邮箱（请先核实）' : '复制邮箱'}：${directEmail}`}</span>
                </button>
              )}

              {!unavailable && externalUrl(effectiveSourceUrl) && (
                <a
                  href={externalUrl(effectiveSourceUrl)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="opp-more-item"
                  onClick={() => {
                    onRead(job);
                    setMenuOpen(false);
                  }}
                >
                  <ArrowUpRight size={14} />
                  <span>查看原文来源</span>
                </a>
              )}
            </PopoverContent>
          </Popover>
        </div>
      </footer>
    </article>
  );
}

function samePersonalRecord(a?: PersonalRecord, b?: PersonalRecord): boolean {
  if (a === b) return true;
  const sa = Boolean(a?.saved);
  const sb = Boolean(b?.saved);
  const aa = Boolean(a?.applied);
  const ab = Boolean(b?.applied);
  const ha = Boolean(a?.hidden);
  const hb = Boolean(b?.hidden);
  return (
    sa === sb &&
    aa === ab &&
    ha === hb &&
    (a?.readAt || '') === (b?.readAt || '') &&
    (a?.application_stage || '') === (b?.application_stage || '') &&
    (a?.personal_updated_at || '') === (b?.personal_updated_at || '')
  );
}

export const JobCard = memo(JobCardInner, (prev, next) => {
  const sameClock =
    prev.job.deadline || prev.job.talk_events?.length || next.job.talk_events?.length
      ? prev.now === next.now
      : prev.now === next.now || chinaDayStart(prev.now) === chinaDayStart(next.now);
  return (
    prev.job === next.job &&
    prev.filters === next.filters &&
    prev.ready === next.ready &&
    sameClock &&
    prev.since === next.since &&
    prev.density === next.density &&
    prev.onDetail === next.onDetail &&
    prev.onLoadDetail === next.onLoadDetail &&
    prev.onOpenChannels === next.onOpenChannels &&
    prev.onRead === next.onRead &&
    prev.onReadChange === next.onReadChange &&
    prev.onToggle === next.onToggle &&
    prev.onStageChange === next.onStageChange &&
    prev.onCopy === next.onCopy &&
    prev.personal === next.personal &&
    samePersonalRecord(prev.record, next.record)
  );
});
