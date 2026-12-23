'use client';

import { announcementAction } from '@/lib/job-sources';
import { Fragment, useState } from 'react';
import { Bookmark, ChevronDown } from 'lucide-react';
import { Button } from '@/components/ui/button';
import {
  publicationText,
  externalUrl,
  formatDeadlineDisplay,
  getDeadlineCountdown,
  isExpired,
  isUnread,
  locationSummary,
  personalFor,
  formatCompanyDisplay,
  duplicateSourceNames,
  stripTrailingAtsCode,
} from '@/lib/jobs';
import type { Job, Personal } from '@/lib/jobs';
import type { JobGroup } from '@/lib/grouping';
import { extractSalary } from '@/lib/salary-display';
import { talkDateLabel, talkEventsForCity } from '@/lib/talk-events';
import { EmployerEntry } from '@/components/employer-workspace';

const TABLE_CHILD_BATCH = 20;

export function JobTable({
  jobs,
  groups,
  city,
  personal,
  ready,
  now,
  onDetail,
  onRead,
  onReadChange,
  onToggle,
}: {
  jobs: Job[];
  groups?: JobGroup[];
  city: string | string[];
  personal: Personal;
  ready: boolean;
  now: number;
  onDetail: (job: Job) => void;
  onRead: (job: Job) => void;
  onReadChange: (job: Job, read: boolean) => void;
  onToggle: (job: Job, key: 'saved' | 'applied' | 'hidden') => void;
}) {
  const [expandedLimits, setExpandedLimits] = useState<Record<string, number>>({});

  const renderRow = (
    job: Job,
    options?: {
      isChild?: boolean;
      group?: JobGroup;
      isExpanded?: boolean;
      onToggleGroup?: () => void;
    },
  ) => {
    const record = personalFor(job, personal);
    const unread = isUnread(job, personal);
    const expired = isExpired(job, now);
    const countdown = getDeadlineCountdown(job.deadline, now);
    const action = announcementAction(job);
    const href = externalUrl(action.url);
    const cityTalks = talkEventsForCity(job, city, now);
    const talk = cityTalks[0];
    const salInfo = extractSalary(job);
    const cleanTitle = stripTrailingAtsCode(salInfo.cleanTitle) || salInfo.cleanTitle;
    const extraCount = options?.group ? options.group.jobs.length - 1 : 0;
    const rowClass = [
      expired ? 'expired' : '',
      options?.isChild ? 'table-group-child' : '',
    ]
      .filter(Boolean)
      .join(' ');

    return (
      <tr key={job.id} className={rowClass || undefined}>
        <th scope="row">
          <div className="table-title-row">
            <button className="job-title table-title" onClick={() => onDetail(job)}>
              {cleanTitle}
            </button>
            {salInfo.salary && <span className="table-salary-pill">{salInfo.salary}</span>}
          </div>
          {job.company && (
            <p className="small muted">
              <EmployerEntry
                job={job}
                name={formatCompanyDisplay(job.company, job.title, job.source_id).displayCompany}
              />
            </p>
          )}
          {job.company_conflict && <p className="small muted">{job.company_note}</p>}
          <p className="small muted">
            {job.kind} · {job.types.join(' / ') || '类型待确认'}
            {job.graduation_years.length ? ` · ${job.graduation_years.join(' / ')} 届` : ''}
          </p>
          {(job.listing_facts?.detail_pending || job.classification_note?.startsWith('仅核实')) && (
            <span className="tag">详情待核对</span>
          )}
          {talk && (
            <p className="small table-talk">
              宣讲 {talkDateLabel(talk)} · {talk.school} · {talk.venue}
              {cityTalks.length > 1 ? ' · 详情查看更多' : ''}
            </p>
          )}
          {options?.group && extraCount > 0 && options.onToggleGroup && (
            <button
              type="button"
              className="table-group-toggle"
              aria-expanded={options.isExpanded}
              onClick={options.onToggleGroup}
            >
              <ChevronDown size={13} />
              <span>
                {options.isExpanded
                  ? `收起其余 ${extraCount} 条同企岗位`
                  : `展开其余 ${extraCount} 条同企岗位（${options.group.label}）`}
              </span>
            </button>
          )}
        </th>
        <td>
          <div className="table-location" title={locationSummary(job)}>
            {locationSummary(job)}
          </div>
        </td>
        <td>
          {publicationText(job, now)}
          <p className="small muted">
            {job.date_label || '发布'} · {job.source_name}
            {!!duplicateSourceNames(job).length && (
              <span
                className="channel-pill-table"
                title={`同步收录渠道：${[job.source_name, ...duplicateSourceNames(job)].filter(Boolean).join('、')}`}
              >
                +{duplicateSourceNames(job).length}渠道
              </span>
            )}
          </p>
          {job.provenance === '第三方线索' && (
            <p className="small muted">第三方线索 · 待原文复核</p>
          )}
        </td>
        <td>
          {job.deadline ? (
            <>
              <span>
                {expired
                  ? '已截止'
                  : countdown && countdown.urgency !== 'normal'
                    ? `⏳ ${countdown.text}`
                    : '公告截止'}
              </span>
              <p>{formatDeadlineDisplay(job.deadline, job.deadline_precision, false)}</p>
            </>
          ) : (
            '未明确，需核对'
          )}
        </td>
        <td>
          <div className="table-status-cell">
            <Button
              size="sm"
              variant="ghost"
              className={unread ? 'read-status unread' : 'read-status'}
              disabled={!ready}
              onClick={() => onReadChange(job, unread)}
              aria-label={`${unread ? '标为已读' : '标为未读'}：${job.title}`}
            >
              {unread ? '未读' : '已读'}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={!ready}
              aria-pressed={!!record.applied}
              onClick={() => onToggle(job, 'applied')}
            >
              {record.applied ? '已投递' : '标记投递'}
            </Button>
          </div>
        </td>
        <td>
          <div className="table-actions">
            <Button size="sm" variant="outline" onClick={() => onDetail(job)}>
              {href ? '详情' : action.label}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={!ready}
              aria-pressed={!!record.saved}
              aria-label={`${record.saved ? '取消收藏' : '收藏'}：${job.title}`}
              onClick={() => onToggle(job, 'saved')}
            >
              <Bookmark size={16} fill={record.saved ? 'currentColor' : 'none'} />
            </Button>
            {href && (
              <a
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                className="quiet-link"
                onClick={() => onRead(job)}
              >
                {action.label} ↗
              </a>
            )}
          </div>
        </td>
      </tr>
    );
  };

  return (
    // A scroll region needs a keyboard focus target so arrow keys can reveal off-screen columns.
    // oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex
    <section className="job-table-scroll" tabIndex={0} aria-label="紧凑招聘表格，可横向滚动">
      <table className="job-table">
        <caption className="sr-only">当前页招聘信息，与卡片视图使用相同筛选及排序</caption>
        <thead>
          <tr>
            <th scope="col" className="job-table-col-main">企业 / 招聘信息</th>
            <th scope="col" className="job-table-col-loc">工作地点</th>
            <th scope="col" className="job-table-col-pub">发布时间 / 来源</th>
            <th scope="col" className="job-table-col-dl">截止时间</th>
            <th scope="col" className="job-table-col-state">阅读 / 投递</th>
            <th scope="col" className="job-table-col-act">操作</th>
          </tr>
        </thead>
        <tbody>
          {groups
            ? groups.map((group) => {
                const leader = group.jobs[0];
                if (!leader) return null;
                const extraCount = group.jobs.length - 1;
                const limit = Math.min(extraCount, expandedLimits[group.id] || 0);
                const isExpanded = limit > 0;
                const remaining = Math.max(0, extraCount - limit);
                return (
                  <Fragment key={group.id}>
                    {renderRow(leader, {
                      group,
                      isExpanded,
                      onToggleGroup:
                        extraCount > 0
                          ? () =>
                              setExpandedLimits((prev) => ({
                                ...prev,
                                [group.id]: isExpanded ? 0 : Math.min(extraCount, TABLE_CHILD_BATCH),
                              }))
                          : undefined,
                    })}
                    {isExpanded &&
                      group.jobs
                        .slice(1, 1 + limit)
                        .map((childJob) => renderRow(childJob, { isChild: true }))}
                    {isExpanded && remaining > 0 && (
                      <tr className="table-group-more-row">
                        <td colSpan={6}>
                          <button
                            type="button"
                            className="table-group-toggle"
                            onClick={() =>
                              setExpandedLimits((prev) => ({
                                ...prev,
                                [group.id]: Math.min(
                                  extraCount,
                                  (prev[group.id] || TABLE_CHILD_BATCH) + TABLE_CHILD_BATCH,
                                ),
                              }))
                            }
                          >
                            继续展示下 {Math.min(TABLE_CHILD_BATCH, remaining)} 条同企岗位（剩余 {remaining} 条）
                          </button>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })
            : jobs.map((job) => renderRow(job))}
        </tbody>
      </table>
    </section>
  );
}
