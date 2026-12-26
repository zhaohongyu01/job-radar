'use client';

import { createContext, lazy, Suspense, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import type { Job } from '@/lib/jobs';
import { resolveEmployer } from '@/lib/employers';
import type { EmployerProfile } from '@/lib/employers';
import { commitEmployerPatch, EMPLOYER_PERSONAL_STORAGE, readEmployerRecords } from '@/lib/employer-personal';
import type { EmployerPatch, EmployerRecord, EmployerRecords } from '@/lib/employer-personal';
import { withPersonalLock } from '@/lib/personal-store';
import { useReputation } from '@/hooks/use-reputation';
import { currentReputationScore, matchReputation, REPUTATION_PROVIDERS } from '@/lib/reputation';
import { employerPublicReferences } from '@/lib/reputation-references';
import { buildEmployerCatalog } from '@/lib/employer-catalog';

const EmployerDrawer = lazy(() => import('./employer-drawer'));
type SaveResult = { ok: boolean; message?: string };
type CatalogRegistration = { jobs: Job[]; onDetail: (job: Job) => void; onOpenEmployer?: () => void; complete: boolean; selectedMajor?: string };
type OpenEmployerOptions = { section?: 'reputation' };
type Workspace = { records: EmployerRecords; open: (job: Job, options?: OpenEmployerOptions) => void; openById: (id: string) => void;
  saveRecord: (id: string, patch: EmployerPatch, expected?: EmployerRecord, overwrite?: boolean) => Promise<SaveResult>;
  reputation: ReturnType<typeof useReputation>;
  register: (registration: CatalogRegistration) => void; selectId: (id: string | null) => void; requestedId: string | null; missing: boolean };
const EmployerContext = createContext<Workspace | null>(null);
export function useEmployerRecords() { return useContext(EmployerContext)?.records || {}; }
export function useEmployerOpen() {
  const workspace = useContext(EmployerContext);
  return workspace ? { open: workspace.open, openById: workspace.openById, saveRecord: workspace.saveRecord } : null;
}
export function useEmployerReputation() {
  const workspace = useContext(EmployerContext);
  if (!workspace) throw Error('Employer workspace missing');
  return workspace.reputation;
}
export function useEmployerNavigation() {
  const workspace = useContext(EmployerContext);
  if (!workspace) throw Error('Employer workspace missing');
  return { register: workspace.register, selectId: workspace.selectId, requestedId: workspace.requestedId, missing: workspace.missing };
}

export function EmployerWorkspace({ children }: { children: ReactNode }) {
  const reputation = useReputation();
  const enableReputation = reputation.enable;
  const [records, setRecords] = useState<EmployerRecords>({});
  const [ready, setReady] = useState(false), [error, setError] = useState('');
  const [selection, setSelection] = useState<{ profile: EmployerProfile; job: Job } | null>(null);
  const [focusReputationNonce, setFocusReputationNonce] = useState(0);
  const [requestedId, setRequestedId] = useState<string | null>(null);
  const [registration, register] = useState<CatalogRegistration>({ jobs: [], onDetail: () => {}, complete: false });
  const catalog = useMemo(() => buildEmployerCatalog(registration.jobs), [registration.jobs]);
  const selectId = useCallback((id: string | null) => { setRequestedId(id); if (id) enableReputation(); }, [enableReputation]);
  useEffect(() => {
    if (!requestedId || selection?.profile.id === requestedId) return;
    const entry = catalog.get(requestedId);
    if (!entry) return;
    const timer = setTimeout(() => setSelection({ profile: entry.profile, job: entry.jobs[0] }), 0);
    return () => clearTimeout(timer);
  }, [requestedId, catalog, selection?.profile.id]);
  const reload = useCallback(() => {
    try { setRecords(readEmployerRecords(localStorage)); setError(''); }
    catch { setError('企业个人记录暂时无法读取，已保留当前显示；请保留已有备份。'); }
    setReady(true);
  }, []);
  useEffect(() => {
    const timer = setTimeout(reload, 0);
    const changed = (event: StorageEvent) => { if (event.key === EMPLOYER_PERSONAL_STORAGE || event.key === null) reload(); };
    window.addEventListener('storage', changed);
    window.addEventListener('focus', reload);
    window.addEventListener('job-radar-local-workspace-change', reload);
    return () => {
      clearTimeout(timer); window.removeEventListener('storage', changed);
      window.removeEventListener('focus', reload); window.removeEventListener('job-radar-local-workspace-change', reload);
    };
  }, [reload]);
  const show = useCallback((job: Job, options?: OpenEmployerOptions) => {
    const profile = resolveEmployer(job);
    if (profile) {
      registration.onOpenEmployer?.();
      enableReputation();
      setSelection({ profile, job });
      setRequestedId(profile.id);
      if (options?.section === 'reputation') {
        setFocusReputationNonce((n) => n + 1);
      }
      if (typeof window !== 'undefined') {
        const url = new URL(window.location.href);
        url.searchParams.delete('job');
        url.searchParams.set('employer', profile.id);
        const nextUrl = `${url.pathname}${url.search}${url.hash}`;
        if (window.history.state?.overlay === 'employer' || window.history.state?.overlay === 'job') {
          window.history.replaceState({ ...window.history.state, overlay: 'employer', employerId: profile.id, jobId: null }, '', nextUrl);
        } else {
          window.history.pushState({ ...window.history.state, overlay: 'employer', employerId: profile.id, jobId: null }, '', nextUrl);
        }
      }
    }
  }, [enableReputation, registration]);
  const openById = useCallback((id: string) => {
    const entry = catalog.get(id);
    if (entry?.jobs[0]) {
      show(entry.jobs[0]);
      return;
    }
    selectId(id);
  }, [catalog, show, selectId]);
  const save = async (id: string, patch: EmployerPatch, expected?: EmployerRecord, overwrite = false): Promise<SaveResult> => {
    try {
      await withPersonalLock(() => commitEmployerPatch(localStorage, id, patch, new Date().toISOString(), expected, overwrite));
      reload(); return { ok: true };
    } catch (e) {
      reload(); return { ok: false, message: e instanceof DOMException && e.name === 'QuotaExceededError'
        ? '存储空间不足，未保存；草稿已保留，请先导出备份。' : e instanceof Error ? e.message : '未保存，请保留草稿后重试。' };
    }
  };
  const open = !!requestedId && selection?.profile.id === requestedId;
  return <EmployerContext.Provider value={{ records, open: show, openById, saveRecord: save, reputation, register, selectId, requestedId,
    missing: !!requestedId && registration.complete && !catalog.has(requestedId) }}>
    {children}
    {selection && <Suspense fallback={open ? <output className="toast">正在打开企业口碑…</output> : null}>
      <EmployerDrawer key={selection.profile.id} profile={selection.profile} open={open}
        jobs={catalog.get(selection.profile.id)?.jobs || [selection.job]} now={reputation.now} complete={registration.complete && catalog.has(selection.profile.id)}
        selectedMajor={registration.selectedMajor}
        focusReputationNonce={focusReputationNonce}
        onDetail={job => { setRequestedId(null); registration.onDetail(job); }}
        onClose={() => {
          if (typeof window !== 'undefined' && window.history.state?.overlay === 'employer') {
            window.history.back();
          } else {
            setRequestedId(null);
          }
        }} record={records[selection.profile.id]} ready={ready} error={error}
        onSave={(patch, expected, overwrite) => save(selection.profile.id, patch, expected, overwrite)} />
    </Suspense>}
  </EmployerContext.Provider>;
}

/** Visible cards share one optional reputation index and lazy drawer. */
export function EmployerEntry({
  job,
  name,
  showEntryStatus = false,
}: {
  job: Job;
  name: string;
  /** When true (e.g. inside DetailDrawer header), explicitly label zero-review companies so users know before clicking. */
  showEntryStatus?: boolean;
}) {
  const workspace = useContext(EmployerContext);
  const profile = resolveEmployer(job);
  if (!workspace || !profile) return <span>{name}</span>;
  const rating = workspace.records[profile.id]?.rating;
  const match = matchReputation(profile, workspace.reputation.index);
  const score = currentReputationScore(match, workspace.reputation.now);
  const curatedRefs = employerPublicReferences(profile);
  const totalEvidence =
    (match ? match.item.experience_count + match.item.interview_count + match.item.question_count : 0) +
    curatedRefs.length;
  const hasEvidence = totalEvidence > 0;
  const hasBadge = hasEvidence || rating != null;
  const interviewCount = match?.item.interview_count ?? 0;
  const experienceCount = match?.item.experience_count ?? 0;
  const questionCount = match?.item.question_count ?? 0;
  const hintLabel =
    score != null
      ? null
      : interviewCount > 0 && experienceCount > 0
        ? `面经 ${interviewCount} · 体验 ${experienceCount}`
        : interviewCount > 0
          ? `面经 ${interviewCount}`
          : experienceCount > 0
            ? null
            : questionCount > 0
              ? `讨论 ${questionCount}`
              : curatedRefs.length > 0
                ? '公开面经'
                : null;
  const isRichHint = Boolean(
    score == null && (interviewCount > 0 || curatedRefs.length > 0),
  );
  const tooltip = hasEvidence
    ? `查看面经与工作反馈（已收录 ${totalEvidence} 条公开参考）与我的意向评分`
    : '点击可去牛客/脉脉/知乎/小红书一键检索评价、记录个人意向或查看该企业其他岗位';
  return (
    <button
      type="button"
      className={`employer-entry${hasBadge ? ' has-evidence' : ''}`}
      aria-label={`查看企业口碑：${name}`}
      title={tooltip}
      onClick={() => workspace.open(job)}
    >
      <span>{name}</span>
      {hintLabel && (
        <span className={`employer-entry-hint${isRichHint ? ' is-rich' : ''}`}>{hintLabel}</span>
      )}
      {rating != null && <span className="employer-rating-pill">我的 {rating}/5</span>}
      {score != null ? (
        <span className="employer-public-pill">
          {REPUTATION_PROVIDERS[match!.item.provider].label}体验参考 {score}/5
        </span>
      ) : (
        match &&
        experienceCount > 0 &&
        interviewCount === 0 && (
          <span className="employer-public-pill">
            {match.reference ? '范围参考 · ' : ''}体验 {experienceCount}条
          </span>
        )
      )}
      {showEntryStatus && !hasEvidence && rating == null && (
        <span className="employer-entry-empty">企业主页 · 站外检索</span>
      )}
    </button>
  );
}
