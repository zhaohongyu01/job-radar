'use client';

import { useState } from 'react';
import { ChevronDown, Search, X } from 'lucide-react';
import { JobTable } from '@/components/job-table';
import { JobCard } from '@/components/job-card';
import { EmployerEntry } from '@/components/employer-workspace';
import { buildGroupRoleItems } from '@/lib/grouping';
import type { GroupRoleItem, JobGroup } from '@/lib/grouping';
import { effectiveNewestDate, isUnread, personalFor, selectedWorkCities } from '@/lib/jobs';
import type { Filters, Job, Personal } from '@/lib/jobs';
import type { CardDensity, ViewMode } from '@/lib/browsing';

export type DisplayBlock = JobGroup & { grouped: boolean };

const DEFAULT_VISIBLE_ROLES = 12;
const ROLE_BATCH_SIZE = 48;
const CARD_BATCH_SIZE = 20;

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

export function GroupedResults({
  displayBlocks,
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
}: GroupedResultsProps) {
  const [groupRoleFilter, setGroupRoleFilter] = useState<Record<string, string>>({});
  const [roleVisibleLimit, setRoleVisibleLimit] = useState<Record<string, number>>({});
  const [extraCardsLimit, setExtraCardsLimit] = useState<Record<string, number>>({});

  return (
    <>
      {displayBlocks.map((group) => {
        const renderJobs = (jobs: Job[]) =>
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

        if (!group.grouped) {
          return <div key={group.id}>{renderJobs(group.jobs)}</div>;
        }

        const roleItems = buildGroupRoleItems(group.jobs, group.company);
        const roleQueryRaw = groupRoleFilter[group.id] || '';
        const roleQuery = roleQueryRaw.trim().toLowerCase();
        const filteredRoleItems = roleQuery
          ? roleItems.filter((r) => r.searchText.includes(roleQuery))
          : roleItems;

        const baseRoleLimit = roleQuery ? ROLE_BATCH_SIZE : DEFAULT_VISIBLE_ROLES;
        const currentRoleLimit = Math.max(baseRoleLimit, roleVisibleLimit[group.id] || baseRoleLimit);
        const visibleRoles = filteredRoleItems.slice(0, currentRoleLimit);
        const remainingRoleCount = Math.max(0, filteredRoleItems.length - visibleRoles.length);
        const rolesExpanded = !roleQuery && currentRoleLimit > DEFAULT_VISIBLE_ROLES;

        const remainingJobsCount = Math.max(0, group.jobs.length - 1);
        const shownExtraCards = Math.min(remainingJobsCount, extraCardsLimit[group.id] || 0);
        const cardsExpanded = shownExtraCards > 0;
        const hiddenExtraCards = Math.max(0, remainingJobsCount - shownExtraCards);

        const renderRoleChip = (roleItem: GroupRoleItem, idx: number) => {
          const item = roleItem.job;
          const isActive = Boolean(selectedId && selectedId === item.id);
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

          const metaParts: string[] = [];
          if (roleItem.suffix) metaParts.push(roleItem.suffix);
          if (roleItem.city && !roleItem.suffix.includes(roleItem.city)) {
            metaParts.push(roleItem.city);
          }
          if (roleItem.eduShort && !roleItem.suffix.includes(roleItem.eduShort)) {
            metaParts.push(roleItem.eduShort);
          }
          const compactMeta = metaParts.join('·');

          return (
            <button
              key={item.id || `${group.id}-role-${idx}`}
              type="button"
              className={`opp-group-role-chip${isActive ? ' is-active' : ''}${stateClass}`}
              onClick={() => onDetail(item)}
              title={`${roleItem.rawRole}${roleItem.tooltipMeta ? ` · ${roleItem.tooltipMeta}` : ''}${itemApplied ? '（已投递）' : itemSaved ? '（已收藏）' : ''}（点击查看岗位详情与投递链接）`}
            >
              {itemApplied && (
                <>
                  <span className="opp-group-role-status" aria-hidden="true">
                    ✓
                  </span>
                  <span className="sr-only">已投递</span>
                </>
              )}
              {!itemApplied && itemSaved && (
                <>
                  <span className="opp-group-role-status" aria-hidden="true">
                    ★
                  </span>
                  <span className="sr-only">已收藏</span>
                </>
              )}
              <span className="opp-group-role-name">{roleItem.cleanRole}</span>
              {compactMeta && <span className="opp-group-role-meta">{compactMeta}</span>}
              {roleItem.salaryShort && (
                <span className="opp-group-role-salary">{roleItem.salaryShort}</span>
              )}
              {roleItem.isBrochure && <span className="opp-group-role-tag">简章</span>}
            </button>
          );
        };

        return (
          <div className="opp-group" key={group.id}>
            <div className="opp-group-head">
              <div className="opp-group-title">
                <EmployerEntry job={group.jobs[0]} name={group.company} />
                <span className="opp-group-meta">
                  {group.label} · 最新 {effectiveNewestDate(group.jobs[0], now) || '日期未明确'}
                </span>
              </div>
              <div className="opp-group-count">
                <span>共 {group.jobs.length} 个在招岗位</span>
              </div>
            </div>
            <div className="opp-group-directory" aria-label={`${group.company}在招岗位速览`}>
              {group.jobs.length >= DEFAULT_VISIBLE_ROLES && (
                <div className="opp-group-directory-bar">
                  <span className="opp-group-directory-label">在招岗位</span>
                  <div className="opp-group-filter">
                    <Search size={12} />
                    <input
                      type="text"
                      value={roleQueryRaw}
                      onChange={(e) => {
                        const val = e.target.value;
                        setGroupRoleFilter((prev) => ({
                          ...prev,
                          [group.id]: val,
                        }));
                        setRoleVisibleLimit((prev) => {
                          if (!(group.id in prev)) return prev;
                          const next = { ...prev };
                          delete next[group.id];
                          return next;
                        });
                      }}
                      placeholder="筛选本组岗位 / 城市 / 部门…"
                      aria-label={`筛选${group.company}在招岗位`}
                    />
                    {roleQueryRaw && (
                      <button
                        type="button"
                        className="opp-group-filter-clear"
                        aria-label="清空本组岗位筛选"
                        onClick={() => {
                          setGroupRoleFilter((prev) => {
                            const next = { ...prev };
                            delete next[group.id];
                            return next;
                          });
                          setRoleVisibleLimit((prev) => {
                            if (!(group.id in prev)) return prev;
                            const next = { ...prev };
                            delete next[group.id];
                            return next;
                          });
                        }}
                      >
                        <X size={12} />
                      </button>
                    )}
                  </div>
                </div>
              )}
              <div className="opp-group-role-list">
                {group.jobs.length < DEFAULT_VISIBLE_ROLES && (
                  <span className="opp-group-directory-label">在招岗位</span>
                )}
                {visibleRoles.map((roleItem, idx) => renderRoleChip(roleItem, idx))}
                {roleQuery && filteredRoleItems.length === 0 && (
                  <span className="opp-group-role-empty">未找到匹配的本组岗位</span>
                )}
              </div>
              {(remainingRoleCount > 0 || rolesExpanded) && (
                <div className="opp-group-roles-actions">
                  {remainingRoleCount > 0 && (
                    <button
                      type="button"
                      className="opp-group-roles-btn"
                      onClick={() =>
                        setRoleVisibleLimit((prev) => {
                          const cur = Math.max(baseRoleLimit, prev[group.id] || baseRoleLimit);
                          const next =
                            !roleQuery && cur <= DEFAULT_VISIBLE_ROLES
                              ? Math.min(filteredRoleItems.length, ROLE_BATCH_SIZE)
                              : Math.min(filteredRoleItems.length, cur + ROLE_BATCH_SIZE);
                          return { ...prev, [group.id]: next };
                        })
                      }
                    >
                      <span>
                        {!roleQuery && currentRoleLimit <= DEFAULT_VISIBLE_ROLES
                          ? filteredRoleItems.length > ROLE_BATCH_SIZE
                            ? `展开更多岗位（+${Math.min(ROLE_BATCH_SIZE - DEFAULT_VISIBLE_ROLES, remainingRoleCount)} / 剩余 ${remainingRoleCount} 个）`
                            : `展开其余 ${remainingRoleCount} 个岗位`
                          : `继续加载 +${Math.min(ROLE_BATCH_SIZE, remainingRoleCount)} 个岗位（剩余 ${remainingRoleCount} 个）`}
                      </span>
                      <ChevronDown size={12} />
                    </button>
                  )}
                  {rolesExpanded && (
                    <button
                      type="button"
                      className="opp-group-roles-btn is-collapse"
                      onClick={() =>
                        setRoleVisibleLimit((prev) => {
                          const next = { ...prev };
                          delete next[group.id];
                          return next;
                        })
                      }
                    >
                      <span>收起其余岗位</span>
                    </button>
                  )}
                </div>
              )}
            </div>
            <div className="opp-group-members">{renderJobs(group.jobs.slice(0, 1))}</div>
            {remainingJobsCount > 0 && (
              <div className="opp-group-more">
                <button
                  type="button"
                  className="opp-group-more-btn"
                  aria-expanded={cardsExpanded}
                  onClick={() =>
                    setExtraCardsLimit((prev) => ({
                      ...prev,
                      [group.id]: cardsExpanded ? 0 : Math.min(remainingJobsCount, CARD_BATCH_SIZE),
                    }))
                  }
                >
                  <span>
                    {cardsExpanded
                      ? `收起其余 ${remainingJobsCount} 条完整卡片`
                      : `展开其余 ${remainingJobsCount} 条完整卡片`}
                  </span>
                  <ChevronDown size={14} />
                </button>
                {cardsExpanded && (
                  <div className="opp-group-members">
                    {renderJobs(group.jobs.slice(1, 1 + shownExtraCards))}
                    {hiddenExtraCards > 0 && (
                      <button
                        type="button"
                        className="opp-group-more-btn is-batch"
                        onClick={() =>
                          setExtraCardsLimit((prev) => ({
                            ...prev,
                            [group.id]: Math.min(
                              remainingJobsCount,
                              (prev[group.id] || CARD_BATCH_SIZE) + CARD_BATCH_SIZE,
                            ),
                          }))
                        }
                      >
                        继续展示下 {Math.min(CARD_BATCH_SIZE, hiddenExtraCards)} 条（剩余 {hiddenExtraCards} 条）
                      </button>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </>
  );
}
