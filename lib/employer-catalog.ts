import { resolveEmployer } from './employers.ts';
import type { EmployerProfile } from './employers.ts';
import type { Job, TalkEvent } from './jobs.ts';
import {
  effectiveJobTypes,
  employerBrand,
  formatEducationDisplay,
  isExpired,
  parseSalaryRange,
} from './jobs.ts';

export type EmployerCatalogEntry = { profile: EmployerProfile; jobs: Job[] };

export type EmployerHiringProfile = {
  totalCount: number;
  activeCount: number;
  sampleBasis: 'active' | 'all';
  sampleCount: number;
  asOfDate: string | null;
  officialDirectCount: number;
  typeBreakdown: { label: string; count: number }[];
  topCities: { city: string; count: number }[];
  totalCities: number;
  unknownCityCount: number;
  salaryDisclosedCount: number;
  salaryDisclosureRate: number;
  salaryMin: number | null;
  salaryMax: number | null;
  salaryMedian: number | null;
  topMajors: { major: string; count: number }[];
  educationBreakdown: { label: string; count: number }[];
};

const UNKNOWN_EDU_LABELS = new Set(['学历待核实', '原公告未明确', '招聘条件待核实', '未明确 / 见原公告', '']);

function extractDay(value?: string | null): string {
  const match = (value || '').match(/^(20\d{2}-\d{2}-\d{2})/);
  return match ? match[1] : '';
}

function normalizeEduBucket(raw?: string | null): string {
  const label = formatEducationDisplay(raw);
  if (UNKNOWN_EDU_LABELS.has(label)) return '';
  if (/博士/.test(label)) return '博士';
  if (/硕士|研究生/.test(label)) return '硕士及以上';
  if (/本科/.test(label)) return '本科及以上';
  if (/大专|专科/.test(label)) return '大专及以上';
  if (/不限/.test(label)) return '学历不限';
  return label;
}

export function formatMonthlyK(value: number): string {
  const k = value / 1000;
  return `${Number.isInteger(k) ? k : Number(k.toFixed(1))}k`;
}

/** Build an objective, evidence-bound hiring profile strictly from collected jobs. */
export function summarizeEmployerHiringProfile(jobs: Job[], now: number): EmployerHiringProfile {
  const active = jobs.filter((job) => !isExpired(job, now));
  const sampleBasis: 'active' | 'all' = active.length > 0 ? 'active' : 'all';
  const sample = sampleBasis === 'active' ? active : jobs;

  let asOfDate = '';
  let officialDirectCount = 0;
  let unknownCityCount = 0;
  const typeCounts = new Map<string, number>();
  const cityCounts = new Map<string, number>();
  const majorCounts = new Map<string, number>();
  const eduCounts = new Map<string, number>();
  const salaryMins: number[] = [];
  const salaryMaxs: number[] = [];
  const salaryMids: number[] = [];

  for (const job of sample) {
    for (const ts of [job.last_verified_at, job.updated_at, job.published_at]) {
      const day = extractDay(ts);
      if (day > asOfDate) asOfDate = day;
    }
    if (employerBrand(job.source_id, job.employer_brand)) {
      officialDirectCount += 1;
    }

    for (const t of new Set(effectiveJobTypes(job))) {
      if (t) typeCounts.set(t, (typeCounts.get(t) || 0) + 1);
    }

    const jobCities = [...new Set((job.cities || []).filter((c) => c && c !== '其他' && c !== '地区待确认'))];
    if (!jobCities.length) {
      unknownCityCount += 1;
    } else {
      for (const c of jobCities) cityCounts.set(c, (cityCounts.get(c) || 0) + 1);
    }

    const salary = parseSalaryRange(job);
    if (salary && Number.isFinite(salary.min) && salary.min > 0) {
      salaryMins.push(salary.min);
      const upper = Number.isFinite(salary.max) && salary.max >= salary.min ? salary.max : salary.min;
      salaryMaxs.push(upper);
      salaryMids.push((salary.min + upper) / 2);
    }

    const jobMajors = new Set<string>();
    for (const m of job.majors || []) {
      const trimmed = (m || '').trim();
      if (trimmed && trimmed !== '专业不限' && trimmed !== '不限专业') jobMajors.add(trimmed);
    }
    for (const pos of job.positions || job.position_matches || []) {
      for (const m of pos.majors || []) {
        const trimmed = (m || '').trim();
        if (trimmed && trimmed !== '专业不限' && trimmed !== '不限专业') jobMajors.add(trimmed);
      }
    }
    for (const m of jobMajors) majorCounts.set(m, (majorCounts.get(m) || 0) + 1);

    const edu = normalizeEduBucket(job.education);
    if (edu) eduCounts.set(edu, (eduCounts.get(edu) || 0) + 1);
  }

  const sortDesc = (entries: [string, number][]) =>
    entries.sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'));

  salaryMids.sort((a, b) => a - b);
  const salaryDisclosedCount = salaryMids.length;
  const salaryMedian = salaryDisclosedCount
    ? Math.round(
        salaryDisclosedCount % 2 === 1
          ? salaryMids[(salaryDisclosedCount - 1) / 2]
          : (salaryMids[salaryDisclosedCount / 2 - 1] + salaryMids[salaryDisclosedCount / 2]) / 2,
      )
    : null;

  return {
    totalCount: jobs.length,
    activeCount: active.length,
    sampleBasis,
    sampleCount: sample.length,
    asOfDate: asOfDate || null,
    officialDirectCount,
    typeBreakdown: sortDesc([...typeCounts.entries()]).map(([label, count]) => ({ label, count })),
    topCities: sortDesc([...cityCounts.entries()])
      .slice(0, 6)
      .map(([city, count]) => ({ city, count })),
    totalCities: cityCounts.size,
    unknownCityCount,
    salaryDisclosedCount,
    salaryDisclosureRate: sample.length ? Math.round((salaryDisclosedCount / sample.length) * 100) : 0,
    salaryMin: salaryMins.length ? Math.min(...salaryMins) : null,
    salaryMax: salaryMaxs.length ? Math.max(...salaryMaxs) : null,
    salaryMedian,
    topMajors: sortDesc([...majorCounts.entries()])
      .slice(0, 6)
      .map(([major, count]) => ({ major, count })),
    educationBreakdown: sortDesc([...eduCounts.entries()])
      .slice(0, 4)
      .map(([label, count]) => ({ label, count })),
  };
}

export function buildEmployerCatalog(jobs: Job[]): Map<string, EmployerCatalogEntry> {
  const result = new Map<string, EmployerCatalogEntry>();
  for (const job of jobs) {
    const profile = resolveEmployer(job);
    if (!profile) continue;
    const existing = result.get(profile.id);
    if (existing) existing.jobs.push(job);
    else result.set(profile.id, { profile, jobs: [job] });
  }
  return result;
}
export function employerEvents(jobs: Job[]): { event: TalkEvent; job: Job }[] {
  const result = new Map<string, { event: TalkEvent; job: Job }>();
  for (const job of jobs) for (const event of job.talk_events || (job.talk_event ? [job.talk_event] : []))
    if (!result.has(event.id)) result.set(event.id, { event, job });
  return [...result.values()].sort((a, b) => `${a.event.date}T${a.event.start_time || '23:59'}`.localeCompare(`${b.event.date}T${b.event.start_time || '23:59'}`));
}
