import type { Job, Personal, PersonalRecord } from './jobs.ts';

export const APPLICATION_STAGES = { planned: '待投递', applied: '已投递', test: '笔试 / 测评', interview: '面试中', offer: '已获 Offer', rejected: '未通过', withdrawn: '主动结束' };
export const PERSONAL_DETAIL_FIELDS = ['application_stage', 'applied_at', 'next_action_at', 'next_action_note', 'notes', 'personal_updated_at'] as const;
const PERSONAL_STATE_FIELDS = ['saved', 'applied', 'hidden', 'readAt', ...PERSONAL_DETAIL_FIELDS] as const;
export function validIso(value: unknown): value is string {
  if (typeof value !== 'string' || !/^20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?(?:Z|[+-]\d{2}:\d{2})$/.test(value) || !Number.isFinite(Date.parse(value))) return false;
  const day = value.slice(0, 10);
  return new Date(`${day}T00:00:00Z`).toISOString().slice(0, 10) === day;
}
export function validatePersonalDetails(row: Record<string, unknown>): Partial<PersonalRecord> {
  const result: Partial<PersonalRecord> = {};
  if (Object.hasOwn(row, 'application_stage')) {
    if (typeof row.application_stage !== 'string' || !Object.hasOwn(APPLICATION_STAGES, row.application_stage)) throw Error('投递阶段不正确');
    result.application_stage = row.application_stage as keyof typeof APPLICATION_STAGES;
  }
  for (const key of ['applied_at', 'next_action_at', 'personal_updated_at'] as const) {
    if (!Object.hasOwn(row, key)) continue;
    if (row[key] !== null && !validIso(row[key])) throw Error('个人任务时间不正确');
    result[key] = row[key] as string | null;
  }
  for (const key of ['notes', 'next_action_note'] as const) {
    if (!Object.hasOwn(row, key)) continue;
    if (typeof row[key] !== 'string' || row[key].length > (key === 'notes' ? 2000 : 200)) throw Error('备注超出长度或格式不正确');
    result[key] = row[key];
  }
  return result;
}

export function personalConflicts(current: Personal, imported: Personal): string[] {
  return Object.entries(imported).filter(([id, record]) => {
    const old = current[id];
    const currentTime = Date.parse(old?.personal_updated_at || ''), importedTime = Date.parse(record.personal_updated_at || '');
    return old && (!Number.isFinite(currentTime) || !Number.isFinite(importedTime) || currentTime === importedTime) && PERSONAL_STATE_FIELDS.some((field) => field !== 'personal_updated_at' && Object.hasOwn(old, field) && Object.hasOwn(record, field) && old[field] !== record[field]);
  }).map(([id]) => id);
}

export function mergePersonalRecords(current: Personal, imported: Personal, preferImportedUntimed = false): Personal {
  const result = { ...current };
  for (const [id, record] of Object.entries(imported)) {
    const old = current[id];
    const merged = { ...old, ...record };
    const currentTime = Date.parse(old?.personal_updated_at || ''), importedTime = Date.parse(record.personal_updated_at || '');
    const olderImport = old && (Number.isFinite(currentTime) && Number.isFinite(importedTime) && currentTime !== importedTime
      ? currentTime > importedTime : !preferImportedUntimed);
    if (olderImport) for (const field of PERSONAL_STATE_FIELDS) {
      if (Object.hasOwn(old, field)) Object.assign(merged, { [field]: old[field] });
    }
    const preferred = olderImport ? old : record;
    // A newer legacy applied flag must not be undone by an inherited old stage.
    if (preferred && !preferred.application_stage && typeof preferred.applied === 'boolean') {
      if (merged.application_stage && (merged.application_stage !== 'planned') !== preferred.applied) delete merged.application_stage;
      if (!preferred.applied && !Object.hasOwn(preferred, 'applied_at')) merged.applied_at = null;
    }
    if (merged.application_stage) merged.applied = merged.application_stage !== 'planned';
    result[id] = merged;
  }
  return result;
}

export function personalFor(job: Pick<Job, 'id' | 'duplicate_ids'>, personal: Personal) {
  const master = personal[job.id];
  const duplicateRecords = (job.duplicate_ids ?? [])
    .map((id) => personal[id])
    .filter((r): r is NonNullable<typeof r> => Boolean(r));

  let saved: boolean;
  if (master && typeof master.saved === 'boolean') {
    saved = master.saved;
  } else {
    saved = duplicateRecords.some((r) => r.saved);
  }

  let applied: boolean;
  if (master && typeof master.applied === 'boolean') {
    applied = master.applied;
  } else {
    applied = duplicateRecords.some((r) => r.applied);
  }

  let hidden: boolean;
  if (master && typeof master.hidden === 'boolean') {
    hidden = master.hidden;
  } else {
    hidden = duplicateRecords.some((r) => r.hidden);
  }

  let readAt: string | undefined;
  if (master && 'readAt' in master) {
    readAt = master.readAt ?? undefined;
  } else {
    readAt = duplicateRecords.flatMap((r) => (r.readAt ? [r.readAt] : [])).sort().at(-1);
  }

  const details: Partial<PersonalRecord> = {};
  for (const record of [...duplicateRecords].sort((a, b) => (a.personal_updated_at || '').localeCompare(b.personal_updated_at || '')).concat(master ? [master] : [])) {
    for (const field of PERSONAL_DETAIL_FIELDS) if (Object.hasOwn(record, field)) Object.assign(details, { [field]: record[field] });
  }
  return {
    ...details,
    saved,
    applied,
    hidden,
    ...(readAt ? { readAt } : {}),
  };
}
