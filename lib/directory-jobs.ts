import { classifyJobMajorTier } from './job-major-matcher.ts';
import { employerBrand, isDomestic, isExpired, locationMatch } from './jobs.ts';
import type { Job } from './jobs.ts';

export type DirectoryCityScope = 'exact' | 'with_national' | 'all';

export function classifySectorBucket(sector: string) {
  if (sector === '国企') return 'soe';
  if (['银行', '保险', '银行 / 金融'].includes(sector)) return 'finance';
  if (sector === '事业单位' || sector === '公务员') return 'institution';
  return 'private';
}

export function directoryJobText(job: Job) {
  const fields = [job.title, ...job.cities, ...(job.majors || []), ...(job.sample_positions || [])];
  for (const role of job.position_matches?.length ? job.position_matches : job.positions || []) {
    fields.push(role.name || role.position_name || '', ...(role.majors || []));
  }
  return fields.join(' ').toLowerCase();
}

// Scope and chip changes reuse these facts for the current city and major.
export function prepareDirectoryJobs(jobs: Job[], now: number, workCities: string[], majorQuery: string) {
  return jobs.filter((job) => !isExpired(job, now)).map((job) => {
    const locations = workCities.map((city) => locationMatch(job, city));
    const local = !locations.length || locations.includes('exact');
    return {
      job,
      local,
      broad: local || locations.includes('possible') || locations.includes('unknown'),
      domestic: isDomestic(job),
      official: Boolean(employerBrand(job.source_id, job.employer_brand)),
      tier: majorQuery ? classifyJobMajorTier(job, majorQuery) : null,
    };
  });
}

type DirectoryFilters = {
  scope: DirectoryCityScope;
  includeOverseas: boolean;
  onlyMajorMatched: boolean;
  onlyDirect: boolean;
};

// Apply all qualifications to the same job before aggregating its employer.
export function directoryJobs(jobs: ReturnType<typeof prepareDirectoryJobs>, filters: DirectoryFilters) {
  const { scope, includeOverseas, onlyMajorMatched, onlyDirect } = filters;
  const selected: Job[] = [];
  const direct: Job[] = [];
  const unlimited: Job[] = [];
  const other: Job[] = [];
  let exact = false;
  let withNational = false;
  let all = false;
  let hasDirect = false;
  let hasMajor = false;
  for (const { job, local, broad, domestic, official, tier } of jobs) {
    if (!includeOverseas && !domestic) continue;
    const inScope = scope === 'all' || (scope === 'exact' ? local : broad);
    const eligible = tier === 'direct' || tier === 'unlimited';
    const passMajor = tier === null || !onlyMajorMatched || eligible;
    const passDirect = !onlyDirect || official;
    if (inScope && passMajor && official) hasDirect = true;
    if (inScope && passDirect && eligible) hasMajor = true;
    if (!passMajor || !passDirect) continue;
    all = true;
    exact ||= local;
    withNational ||= broad;
    if (!inScope) continue;
    selected.push(job);
    if (tier === 'direct') direct.push(job);
    else if (tier === 'unlimited') unlimited.push(job);
    else other.push(job);
  }
  return {
    selected, exact, withNational, all, hasDirect, hasMajor,
    directMajorCount: direct.length,
    broadMajorCount: direct.length + unlimited.length,
    previewJobs: [...direct, ...unlimited, ...other].slice(0, 2),
  };
}
