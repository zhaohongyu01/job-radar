import type { Job } from './jobs.ts';
import policy from '../config/opportunity-policy.json' with { type: 'json' };

export type ValidityStatus = 'closed' | 'confirmed_open' | 'long_term' | 'unconfirmed';

/**
 * Stable reference timestamp for snapshot-wide validity & expiration scans.
 * Using China midnight (`today`) alone treats same-day verifications (e.g. 09:50)
 * as future timestamps (`age < 0`). Clamping `snapshotGeneratedAt` against `now`
 * keeps same-day verifications valid without re-triggering full scans every minute.
 */
export function validityReferenceTime(
  today: number,
  now: number,
  snapshotGeneratedAt?: string | null,
): number {
  const snapshotMs = snapshotGeneratedAt ? Date.parse(snapshotGeneratedAt) : Number.NaN;
  if (Number.isFinite(snapshotMs)) {
    if (!now || snapshotMs <= now) return Math.max(today, snapshotMs);
    return Math.max(today, now);
  }
  return now || today;
}
export function deadlineTime(value: string | null | undefined): number {
  if (!value) return Number.NaN;
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    const day = Date.parse(`${value}T00:00:00Z`);
    if (!Number.isFinite(day) || new Date(day).toISOString().slice(0, 10) !== value) return Number.NaN;
    return Date.parse(`${value}T23:59:59.999+08:00`);
  }
  return Date.parse(value);
}
export function assessOpportunityValidity(job: Job, now: number) {
  const checkedAt = job.availability_evidence?.checked_at || job.last_verified_at || null;
  const age = checkedAt ? now - Date.parse(checkedAt) : Number.POSITIVE_INFINITY;
  const deadline = deadlineTime(job.deadline);
  if (job.source_unavailable && job.listing_status === 'withdrawn') {
    return { status: 'closed' as ValidityStatus, label: '原公告已失效', reason: '多次未能读取原公告，保留历史内容', checkedAt: job.listing_checked_at };
  }
  if (job.listing_status === 'withdrawn' || (Number.isFinite(deadline) && deadline < now)) {
    return { status: 'closed' as ValidityStatus, label: '已截止 / 撤回', reason: '来源明确撤回或报名截止已过', checkedAt };
  }
  const evidence = job.availability_evidence;
  if (job.source_unavailable) {
    return { status: 'unconfirmed' as ValidityStatus, label: '原公告暂不可用', reason: '请核实当前招聘状态', checkedAt: job.listing_checked_at };
  }
  if (evidence?.verified && evidence.kind === 'long_term') return { status: 'long_term' as ValidityStatus, label: '原文长期招聘', reason: '具体岗位仍请核对原公告', checkedAt };
  if (evidence?.verified && evidence.kind === 'open' && age >= 0 && age <= policy.recent_evidence_days * 86400000) return { status: 'confirmed_open' as ValidityStatus, label: '近期核验在招', reason: evidence.text, checkedAt };
  const publishedAt = job.published_at ? Date.parse(job.published_at) : Number.NaN;
  const publishedAge = Number.isFinite(publishedAt) ? now - publishedAt : Number.NEGATIVE_INFINITY;
  const staleMs = policy.stale_evidence_days * 86400000;
  const staleByPublish = !job.deadline && publishedAge > staleMs;
  return {
    status: 'unconfirmed' as ValidityStatus,
    label: age > staleMs || staleByPublish ? '较久未核验' : '有效性待核实',
    reason: staleByPublish
      ? `发布已超 ${policy.stale_evidence_days} 天且无明确截止日，请核实是否仍在招`
      : '缺少近期仍开放的明确证据；无截止日不代表已关闭',
    checkedAt,
  };
}
