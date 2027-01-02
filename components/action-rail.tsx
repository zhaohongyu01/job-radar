'use client';

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { CalendarDays, MapPin, Bookmark, Download, PanelRightClose } from 'lucide-react';
import type { Job, Personal, Filters, TalkEvent } from '@/lib/jobs';
import { externalUrl, eventDisplayTitle, sanitizeVenueDisplay } from '@/lib/jobs';
import { loadAllCities } from '@/lib/cities';
import {
  Combobox,
  ComboboxInput,
  ComboboxContent,
  ComboboxList,
  ComboboxCollection,
  ComboboxItem,
  ComboboxEmpty,
} from '@/components/ui/combobox';
import { AGENDA_STORAGE, EVENT_PERSONAL_STORAGE, EVENT_TYPES, agendaEntries, defaultAgenda, restoreAgenda, validateEventPersonal, eventChanged } from '@/lib/agenda';
import type { AgendaFilters, EventPersonal } from '@/lib/agenda';
import { downloadCalendar } from '@/lib/calendar-export';
import { agendaCoverageMessage } from '@/lib/city-coverage';
import type { CoverageReport } from '@/lib/city-coverage';

const SYNC = 'job-radar-local-workspace-change';

export function ActionRail({ jobs, personal, city, now, ready, onDetail, coverage, indexReady = true, isPreview = false, isPartial = false, onRetry, onCollapse }: {
  jobs: Job[]; personal: Personal; city: string; now: number; ready?: boolean;
  onDetail: (job: Job) => void; onView?: (view: Filters['view']) => void; coverage?: CoverageReport | null;
  indexReady?: boolean;
  isPreview?: boolean;
  isPartial?: boolean;
  onRetry?: () => void;
  onCollapse?: () => void;
}) {
  const [filters, setFilters] = useState<AgendaFilters>(() => defaultAgenda(city));
  const [saved, setSaved] = useState<EventPersonal>({});
  const [onlySaved, setOnlySaved] = useState(false);
  const [allTalks, setAllTalks] = useState(true);
  const [notice, setNotice] = useState('');
  const [loadedCities, setLoadedCities] = useState<string[]>([]);
  const citiesRequestedRef = useRef(false);
  const ensureCitiesLoaded = useCallback(() => {
    if (citiesRequestedRef.current) return;
    citiesRequestedRef.current = true;
    void loadAllCities().then(setLoadedCities);
  }, []);
  const agendaId = useId();
  const cityId = useId();
  useEffect(() => {
    if (!ready) return;
    const load = () => {
      try {
        const agenda = localStorage.getItem(AGENDA_STORAGE);
        const restored = restoreAgenda(agenda ? JSON.parse(agenda) : null, city);
        if (!agenda) localStorage.setItem(AGENDA_STORAGE, JSON.stringify(restored));
        setFilters(restored);
        setSaved(validateEventPersonal(JSON.parse(localStorage.getItem(EVENT_PERSONAL_STORAGE) || '{}')));
      } catch { setNotice('安排设置暂未读取，仍可浏览；请先导出已有个人备份。'); }
    };
    load();
    window.addEventListener(SYNC, load);
    window.addEventListener('storage', load);
    return () => { window.removeEventListener(SYNC, load); window.removeEventListener('storage', load); };
    // A persisted agenda remains independent when the work-city prop changes.
  }, [ready, city]);

  const saveFilters = (next: AgendaFilters) => {
    setFilters(next);
    try { localStorage.setItem(AGENDA_STORAGE, JSON.stringify(next)); window.dispatchEvent(new Event(SYNC)); }
    catch { setNotice('本次筛选已生效，但浏览器未能保存安排设置。'); }
  };
  const update = <K extends keyof AgendaFilters>(key: K, value: AgendaFilters[K]) => {
    setAllTalks(false);
    saveFilters({
      ...filters,
      ...(key === 'city' && value !== filters.city ? { school: '' } : {}),
      [key]: value,
    });
  };
  const advancedLabels = [
    filters.range === 'custom' ? `${filters.dateFrom || '不限起日'} 至 ${filters.dateTo || '不限止日'}` : '',
    filters.mode !== 'all' ? ({ offline: '线下', online: '线上', hybrid: '线上＋线下', unknown: '形式待确认' }[filters.mode]) : '',
    filters.eventType !== 'all' ? EVENT_TYPES[filters.eventType] : '',
    filters.includeOnline ? '含异地线上' : '',
  ].filter(Boolean);
  const toggleSaved = (event: TalkEvent) => {
    const next = { ...saved, [event.id]: { saved: !saved[event.id]?.saved,
      observed: { date: event.date, start_time: event.start_time, venue: event.venue, status: event.status || 'scheduled' }, updated_at: new Date().toISOString() } };
    setSaved(next);
    try { localStorage.setItem(EVENT_PERSONAL_STORAGE, JSON.stringify(next)); window.dispatchEvent(new Event(SYNC)); }
    catch { setNotice('活动收藏未持久保存，请导出备份。'); }
  };
  const cityTalks = useMemo(
    () => agendaEntries(jobs, personal, { ...filters, school: '' }, now, saved, onlySaved),
    [jobs, personal, filters, now, saved, onlySaved],
  );
  const schoolCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const { event } of cityTalks) {
      if (event.school) counts.set(event.school, (counts.get(event.school) ?? 0) + 1);
    }
    return counts;
  }, [cityTalks]);
  const schools = [...new Set([...cityTalks.map(({ event }) => event.school), filters.school].filter(Boolean))]
    .sort((a, b) => a.localeCompare(b, 'zh-Hans-CN'));
  const activeSchoolCount = schools.filter((school) => (schoolCounts.get(school) ?? 0) > 0).length;
  const talks = filters.school ? cityTalks.filter(({ event }) => event.school === filters.school) : cityTalks;
  const displayed = allTalks ? talks : talks.slice(0, 4);
  const changes = talks.filter(({ event }) => saved[event.id]?.saved && eventChanged(event, saved[event.id]));
  const cityOptions = [...new Set(['全部城市', filters.city, ...loadedCities].filter(Boolean))];
  const exportSelected = () => {
    try { downloadCalendar(talks.map(({ job, event }) => ({ event, title: eventDisplayTitle(job) })), now); }
    catch (error) { setNotice(error instanceof Error ? error.message : '日历导出失败'); }
  };
  if (!indexReady) return <aside className="plan-rail" aria-label="宣讲日程安排"><section className="plan-card"><h2>校园日程</h2><output>完整索引加载后显示日程，已有收藏不会丢失。</output></section></aside>;
  return (
    <aside className="plan-rail" aria-label="宣讲日程安排">
      <section className="plan-card">
        <div className="plan-head">
          <h2><CalendarDays size={16} />校园日程</h2>
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <span className="chip">{talks.length} 场</span>
            {onCollapse && (
              <button
                type="button"
                className="icon-btn"
                aria-label="收起校园日程栏"
                title="收起校园日程栏，拓宽列表视野"
                onClick={onCollapse}
              >
                <PanelRightClose size={14} />
              </button>
            )}
          </div>
        </div>
        <p className="plan-caption">按举办城市筛选 · 北京时间</p>
        <div className="agenda-controls">
          <div className="agenda-primary">
          <div className="agenda-field">
            <label htmlFor={cityId}>参加活动城市</label>
            <Combobox<string>
              items={cityOptions}
              limit={30}
              value={filters.city}
              inputValue={filters.city}
              onOpenChange={(open) => {
                if (open) ensureCitiesLoaded();
              }}
              onInputValueChange={(val, details) => {
                if (
                  details.reason === 'input-change' ||
                  details.reason === 'input-clear' ||
                  details.reason === 'item-press'
                ) {
                  update('city', val);
                }
              }}
              onValueChange={(val) => {
                if (typeof val === 'string') update('city', val);
              }}
            >
              <ComboboxInput
                id={cityId}
                aria-label="参加活动城市"
                onFocus={ensureCitiesLoaded}
              />
              <ComboboxContent side="top">
                <ComboboxEmpty>暂无匹配城市</ComboboxEmpty>
                <ComboboxList>
                  <ComboboxCollection>
                    {(value: string) => (
                      <ComboboxItem key={value} value={value}>
                        {value}
                      </ComboboxItem>
                    )}
                  </ComboboxCollection>
                </ComboboxList>
              </ComboboxContent>
            </Combobox>
          </div>
          <label>学校<select aria-label="筛选宣讲学校" value={filters.school} onChange={(event) => update('school', event.target.value)}>
            <option value="">{activeSchoolCount > 0 ? `全部高校（${activeSchoolCount} 所）` : '全部高校（当前无后续场次）'}</option>
            {schools.map((school) => {
              const count = schoolCounts.get(school) ?? 0;
              return (
                <option key={school} value={school}>
                  {count > 0 ? `${school}（${count} 场）` : `${school}（暂无日程）`}
                </option>
              );
            })}
          </select></label>
          </div>
          <fieldset className="agenda-quick" aria-label="日程日期快捷筛选">
            {([['all', '全部'], ['today', '今天'], ['week', '未来7天']] as const).map(([value, label]) =>
              <button key={value} type="button" aria-pressed={filters.range === value} onClick={() => update('range', value)}>{label}</button>)}
            <button type="button" aria-pressed={onlySaved} title="我的收藏，含已结束或取消的场次" onClick={() => setOnlySaved(!onlySaved)}>已收藏</button>
          </fieldset>
          <details className="agenda-more">
          <summary>更多筛选{advancedLabels.length ? ` · ${advancedLabels.length} 项生效` : ''}</summary>
          <div className="agenda-advanced">
          <label>日期<select aria-label="日程日期范围" value={filters.range} onChange={(event) => update('range', event.target.value as AgendaFilters['range'])}>
            <option value="all">全部后续日程</option><option value="today">今天</option><option value="week">未来 7 天</option><option value="custom">自选日期</option>
          </select></label>
          {filters.range === 'custom' && <div className="agenda-dates"><input type="date" aria-label="活动开始日期" value={filters.dateFrom} onChange={(event) => update('dateFrom', event.target.value)} /><input type="date" aria-label="活动结束日期" value={filters.dateTo} onChange={(event) => update('dateTo', event.target.value)} /></div>}
          <div className="agenda-dates"><label>形式<select aria-label="日程形式" value={filters.mode} onChange={(event) => update('mode', event.target.value as AgendaFilters['mode'])}>
            <option value="all">全部形式</option><option value="offline">线下</option><option value="online">线上</option><option value="hybrid">线上＋线下</option><option value="unknown">待核实</option>
          </select></label><label>类型<select aria-label="日程类型" value={filters.eventType} onChange={(event) => update('eventType', event.target.value as AgendaFilters['eventType'])}>
            {Object.entries(EVENT_TYPES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label></div>
          <label className="check-row"><input type="checkbox" checked={filters.includeOnline} onChange={(event) => update('includeOnline', event.target.checked)} />包含不限城市的线上活动</label>
          </div>
          </details>
          {!!advancedLabels.length && <div className="agenda-active"><span>{advancedLabels.join(' · ')}</span><button type="button" onClick={() => {
            saveFilters({ ...defaultAgenda(filters.city), school: filters.school });
          }}>清除附加筛选</button></div>}
        </div>
        {!!changes.length && <output className="plan-caption">已收藏的 {changes.length} 场活动发生改期、换地点或取消，请核对。</output>}
        {isPreview && <output className="plan-caption">已先加载近期校园日程，完整索引同步后自动补全其余场次。</output>}
        {isPartial && (
          <output className="plan-caption">
            部分索引分片加载失败，当前日程可能不完整，日历导出已暂禁。
            {onRetry && (
              <>
                {' '}
                <button type="button" className="text-btn" onClick={onRetry}>重试同步</button>
              </>
            )}
          </output>
        )}
        {notice && <output className="plan-caption">{notice}</output>}
        <p className="plan-caption">{filters.city === '全部城市' ? '全部城市包含地点待确认活动；可按学校筛选。' : agendaCoverageMessage(coverage?.cities[filters.city], now)}</p>
        {!talks.length ? <div className="plan-empty"><CalendarDays size={22} /><span>{isPreview
          ? '近期日程预览中暂未命中当前筛选，完整索引同步后将自动更新。'
          : !cityTalks.length && filters.city !== '全部城市'
            ? `${filters.city}近期暂无已发布后续宣讲，可切换「全部城市」或勾选「包含不限城市的线上活动」。`
            : '当前条件下暂无已收录日程。'}</span>
          {(filters.city !== '全部城市' || filters.school || filters.range !== 'all' || onlySaved || advancedLabels.length > 0) && (
            <button type="button" className="text-btn" onClick={() => {
              saveFilters(defaultAgenda('全部城市'));
              setOnlySaved(false);
            }}>查看所有城市日程</button>
          )}</div> :
          <ol id={agendaId} className={`agenda${allTalks ? ' is-expanded' : ''}`}>
            {displayed.map(({ job, event }) => <li key={event.id}>
              <div className="agenda-date"><span>{Number(event.date.slice(5, 7))}月</span><strong>{event.date.slice(8)}</strong></div>
              <div className="agenda-event">
                <button onClick={() => onDetail(job)}><strong>{eventDisplayTitle(job)}</strong><span>{event.start_time || '时间待确认'} · {event.school}</span><small><MapPin size={11} />{sanitizeVenueDisplay(event.venue, event.school) || '地点待核实'}</small></button>
                <small>{EVENT_TYPES[event.event_type || 'unknown']} · {event.status === 'cancelled' ? '已取消' : event.mode === 'online' ? '线上' : event.mode === 'offline' ? '线下' : '形式待核实'}</small>
                {event.access_policy && <small>入场要求 {event.access_policy}</small>}
                {eventChanged(event, saved[event.id]) && <small className="agenda-changed">安排有变化，请重新核对来源</small>}
                <div className="agenda-event-actions">
                  <button type="button" aria-label={saved[event.id]?.saved ? '取消收藏活动' : '收藏活动'} onClick={() => toggleSaved(event)}><Bookmark size={12} />{saved[event.id]?.saved ? '已收藏' : '收藏场次'}</button>
                  <a href={externalUrl(event.url)} target="_blank" rel="noreferrer">官方日程 ↗</a>
                  {event.registration_url && <a href={externalUrl(event.registration_url)} target="_blank" rel="noreferrer">报名 ↗</a>}
                </div>
              </div>
            </li>)}
          </ol>}
        {talks.length > 4 && <button className="plan-link" aria-expanded={allTalks} aria-controls={agendaId} onClick={() => setAllTalks(!allTalks)}>{allTalks ? '收起（前 4 场）' : `查看全部 ${talks.length} 场`}</button>}
        <button
          type="button"
          className="plan-link"
          disabled={!talks.length || isPreview || isPartial}
          title={
            isPartial
              ? '部分索引加载失败，请重试同步完整日程后再导出'
              : isPreview
                ? '完整索引同步完成后即可导出全部日程'
                : undefined
          }
          onClick={exportSelected}
        >
          <Download size={14} />
          {isPartial ? '索引未完整，重试后可导出' : isPreview ? '完整日程同步后可导出' : '导出当前日程到日历'}
        </button>
        <p className="plan-caption">出发前请向学校确认入场要求。导入日历后，改期不会自动同步。</p>
      </section>
      <p className="plan-privacy">收藏和投递跟进保存在当前浏览器；换设备前请导出备份。</p>
    </aside>
  );
}
