'use client';

import { Search } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty';
import { resetFilters, selectedWorkCities } from '@/lib/jobs';
import type { Filters, Snapshot } from '@/lib/jobs';
import type { LocationScopeOption } from '@/components/jobs/results-toolbar';

export interface JobsEmptyStatesProps {
  data: Snapshot | null;
  filteredCount: number;
  loading: boolean;
  searchPending: boolean;
  error: string;
  filters: Filters;
  locationOptions: LocationScopeOption[];
  onOpenView: (view: Filters['view']) => void;
  onSelectLocationScope: (scope: LocationScopeOption['scope']) => void;
  onRelaxFilters: (nextFilters: Filters) => void;
}

export function JobsEmptyStates({
  data,
  filteredCount,
  loading,
  searchPending,
  error,
  filters,
  locationOptions,
  onOpenView,
  onSelectLocationScope,
  onRelaxFilters,
}: JobsEmptyStatesProps) {
  if (!data || filteredCount > 0 || loading || searchPending || error) {
    return null;
  }

  if (filters.view !== 'all') {
    return (
      <Empty className="empty-state">
        <Search size={30} />
        <EmptyTitle className="text-lg">这里还没有记录</EmptyTitle>
        <EmptyDescription>
          {filters.query.trim()
            ? '没有与搜索词匹配的个人记录，可清空搜索后再看。'
            : '在「发现机会」里收藏或标记岗位后，会出现在这里。'}
        </EmptyDescription>
        {filters.query.trim() && (
          <Button variant="outline" onClick={() => onRelaxFilters({ ...filters, query: '' })}>
            清空搜索
          </Button>
        )}
        <Button variant="outline" onClick={() => onOpenView('all')}>
          去发现机会
        </Button>
      </Empty>
    );
  }

  return (
    <Empty className="empty-state">
      <Search size={30} />
      <EmptyTitle className="text-lg">暂时没有匹配的机会</EmptyTitle>
      <EmptyDescription>
        {filters.radarFocus !== 'none'
          ? '试试取消速选，保留城市和其他筛选条件。'
          : '可以改用更短的关键词，或扩大工作地点范围。'}
      </EmptyDescription>
      {filters.radarFocus !== 'none' && (
        <Button onClick={() => onRelaxFilters({ ...filters, radarFocus: 'none' })}>
          取消速选
        </Button>
      )}
      {filters.query.trim() && (
        <Button variant="outline" onClick={() => onRelaxFilters({ ...filters, query: '' })}>
          仅清空关键词
        </Button>
      )}
      {filters.salary !== '全部' && !filters.includeUnstatedSalary && (
        <Button
          variant="outline"
          onClick={() => onRelaxFilters({ ...filters, includeUnstatedSalary: true })}
        >
          同时保留面议 / 未写薪资
        </Button>
      )}
      {Boolean(filters.major?.trim()) && !filters.includeUnstatedMajor && (
        <Button
          variant="outline"
          onClick={() =>
            onRelaxFilters({
              ...filters,
              includeUnlimitedMajor: true,
              includeUnstatedMajor: true,
            })
          }
        >
          扩大到含不限专业与综合简章
        </Button>
      )}
      {selectedWorkCities(filters).length > 0 &&
        locationOptions
          .filter((option) => option.scope !== filters.locationScope && option.count > 0)
          .map((option) => (
            <Button
              key={option.scope}
              variant="outline"
              onClick={() => onSelectLocationScope(option.scope)}
            >
              查看{option.label}的 {option.count} 条机会
            </Button>
          ))}
      <Button
        variant="outline"
        onClick={() => {
          onRelaxFilters(
            resetFilters(filters, [
              'city',
              'workCities',
              'includeRelatedTalks',
              'view',
              'locationScope',
            ]),
          );
        }}
      >
        {selectedWorkCities(filters).length ? '放宽条件，保留当前城市' : '重置筛选条件'}
      </Button>
    </Empty>
  );
}
