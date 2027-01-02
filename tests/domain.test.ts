import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { extractSalary } from '../lib/salary-display.ts';
import { projectBrowsingJobs } from '../lib/browse-index.ts';
import { classifyJobMajorTier, extractProseMajorsFromText, resolveJobMajorProfile } from '../lib/job-major-matcher.ts';
import {
  filterJobs,
  countMatchingJobs,
  defaultFilters,
  validatePersonal,
  externalUrl,
  locationMatch,
  personalFor,
  isDomestic,
  parseSalaryRange,
  getDeadlineCountdown,
  normalizeCompanyName,
  normalizeTitleCore,
  mergeDuplicateOpportunities,
  getLifecycleStage,
  generateJobTimeline,
  hasRecentJobChange,
  isExpired,
  formatCompanyDisplay,
  employerGroupName,
  effectiveJobTypes,
  effectiveJobSectors,
  formatEducationDisplay,
  cardJobTitle,
  eventDisplayTitle,
  resolveJobId,
  UNKNOWN_SECTOR,
} from '../lib/jobs.ts';
import { groupJobs } from '../lib/grouping.ts';
import { computePersonalCounts } from '../lib/personal-counts.ts';
import type { Job } from '../lib/jobs.ts';
const job = {
  id: '0123456789abcdef0123',
  title: '财务',
  company: '某单位',
  body: '经济学',
  cities: ['济南'],
  possible_cities: [],
  province_possible: false,
  types: ['校招'],
  graduation_years: ['2027'],
  education: '本科',
  sectors: ['国企'],
  directions: ['财务 / 经济'],
  deadline: null,
  published_at: '2026-09-01',
  first_seen_at: '2026-09-02T00:00:00Z',
  updated_at: '2026-09-02T00:00:00Z',
} as unknown as Job;
void test('mixed city and province keeps the province scope without inventing exact locations', () => {
  const mixed = { ...job, cities: ['北京'], location_evidence: ['工作地点：北京、山东省'] };
  assert.equal(locationMatch(mixed, '济南'), 'possible');
  assert.equal(locationMatch({ ...mixed, location_evidence: ['工作地点：北京、山东省青岛市'] }, '济南'), 'none');
});
void test('lazy full text index retains matches outside the listing excerpt', () => {
  const indexed = { ...job, body: undefined, search_text: '岗位要求：税收学专业', excerpt: '招聘公告' };
  assert.equal(filterJobs([indexed], { ...defaultFilters, query: '税收学' }, {}, null).length, 1);
});
void test('repost folding preserves personal records and supports clearing them', () => {
  const folded={...job, duplicate_ids:['old-copy']};
  const personal={'old-copy':{saved:true}};
  assert.equal(filterJobs([folded],{...defaultFilters,view:'saved'},personal,null).length,1);
  assert.equal(personalFor(folded,personal).saved,true);
  assert.equal(personalFor(folded,{...personal,[folded.id]:{saved:false}}).saved,false);
});
void test('third-party metadata can be excluded without losing primary sources', () => {
  const secondary={...job,provenance:'第三方线索'};
  assert.equal(filterJobs([secondary],{...defaultFilters,provenance:'高校 / 政府'}, {}, null).length,0);
  assert.equal(filterJobs([job],{...defaultFilters,provenance:'高校 / 政府'}, {}, null).length,1);
});
void test('newest publication comes first; unknown date last', () => {
  const newer = { ...job, id: 'newer', published_at: '2026-09-09' };
  const undated = { ...job, id: 'undated', published_at: null };
  assert.deepEqual(
    filterJobs([job, undated, newer], defaultFilters, {}, null).map(
      (j) => j.id,
    ),
    ['newer', job.id, 'undated'],
  );
});
void test('city scope is independent of unknown qualifications', () => {
  const unknown = { ...job, cities: [], location_evidence: [], types: [] };
  assert.equal(filterJobs([unknown], defaultFilters, {}, null).length, 0);
  assert.equal(
    filterJobs(
      [unknown],
      { ...defaultFilters, locationScope: 'unknown' },
      {},
      null,
    ).length,
    1,
  );
  const regional = {
    ...unknown,
    location_evidence: ['工作地点：山东省分行辖属各分支机构'],
  };
  assert.equal(locationMatch(regional, '济南'), 'possible');
  assert.equal(locationMatch(regional, '青岛'), 'possible');
  assert.equal(locationMatch(regional, '广州'), 'none');
  assert.equal(
    filterJobs(
      [regional],
      { ...defaultFilters, locationScope: 'possible' },
      {},
      null,
    ).length,
    1,
  );
});
void test('headquarters and unrelated city mentions never imply recruitment location', () => {
  const elsewhere = {
    ...job,
    cities: ['北京'],
    possible_cities: ['济南'],
    province_possible: true,
    location_evidence: ['工作地点：北京'],
  };
  assert.equal(locationMatch(elsewhere, '济南'), 'none');
  assert.equal(
    locationMatch({ ...elsewhere, cities: [], location_evidence: [] }, '济南'),
    'unknown',
  );
});
void test('real snapshot: Guangdong excluded from every Jinan scope; bank remains unconfirmed', () => {
  const { jobs } = JSON.parse(
    readFileSync(new URL('../public/jobs.json', import.meta.url), 'utf8'),
  ) as { jobs: Job[] };
  const tor = jobs.find((j) => j.title === '图拉斯 2027校园招聘')!;
  const bank = jobs.find(
    (j) => j.title === '中国工商银行股份有限公司威海分行招聘',
  )!;
  assert.ok(tor);
  assert.ok(bank);
  assert.equal(locationMatch(tor, '济南'), 'none');
  assert.equal(locationMatch(tor, '广州'), 'possible');
  assert.equal(locationMatch(bank, '济南'), 'possible');
  for (const locationScope of ['exact', 'possible', 'unknown'] as const) {
    assert.equal(
      filterJobs([tor], { ...defaultFilters, locationScope }, {}, null).length,
      0,
    );
  }
  const matched = filterJobs(jobs, defaultFilters, {}, null);
  assert.ok(matched.length > 0);
  assert.ok(matched.every((j) => j.cities.includes('济南')));
});
void test('default shows opportunities without requesting personal qualifications', () =>
  assert.equal(filterJobs([job], defaultFilters, {}, null).length, 1));
void test('province inside a specific address does not imply other cities', () => {
  for (const address of ['山东威海', '山东省青岛市崂山区国际创新园', '山东 威海']) {
    assert.equal(locationMatch({ ...job, cities: ['威海','青岛'], location_evidence: [`工作地点：${address}`] }, '济南'), 'none');
  }
  assert.equal(locationMatch({ ...job, cities: ['北京','南京'], location_evidence: ['北京市 / 山东省 / 江苏省', '工作地点\n北京、南京'] }, '济南'), 'none');
  assert.equal(locationMatch({ ...job, cities: [], location_evidence: ['山东省 / 广东省'] }, '济南'), 'possible');
});
void test('specific cities override a generic national label', () => {
  const mixed = {
    ...job,
    cities: ['上海'],
    location_evidence: ['工作地点：上海、全国、海外'],
    domestic_status: 'mixed' as const,
  };
  assert.equal(locationMatch(mixed, '济南'), 'none');
  assert.equal(locationMatch(mixed, '上海'), 'exact');
});
void test('overseas-only records are excluded from domestic results', () => {
  const overseas = {
    ...job,
    cities: [],
    domestic_status: 'overseas' as const,
    location_evidence: ['工作地点：国外'],
  };
  const mixed = { ...overseas, id: 'mixed', domestic_status: 'mixed' as const, cities: ['上海'] };
  assert.equal(filterJobs([overseas], defaultFilters, {}, null).length, 0);
  assert.equal(filterJobs([mixed], { ...defaultFilters, city: '全部城市' }, {}, null).length, 1);
  assert.equal(isDomestic({ ...overseas, domestic_status: undefined }), false);
});
void test('campus cohort and social switch respect classification', () => {
  assert.equal(
    filterJobs(
      [job],
      { ...defaultFilters, type: '校招', year: '2026' },
      {},
      null,
    ).length,
    0,
  );
  assert.equal(
    filterJobs([job], { ...defaultFilters, type: '社招' }, {}, null).length,
    0,
  );
});
void test('unknown eligibility remains visible when requested', () => {
  const unknown = { ...job, types: [], graduation_years: [] };
  assert.equal(
    filterJobs([unknown], { ...defaultFilters, type: '校招' }, {}, null).length,
    1,
  );
  assert.equal(
    filterJobs(
      [unknown],
      { ...defaultFilters, type: '校招', includeUncertain: false },
      {},
      null,
    ).length,
    0,
  );
});
void test('expired announcement is not shown as open', () => {
  assert.equal(
    filterJobs(
      [{ ...job, deadline: '2026-01-01T00:00:00+08:00' }],
      defaultFilters,
      {},
      null,
      Date.parse('2026-09-09'),
    ).length,
    0,
  );
});

void test('official withdrawals are excluded from open jobs without losing personal history', () => {
  const removed = { ...job, listing_status: 'withdrawn' as const, deadline: null };
  assert.equal(isExpired(removed), true);
  assert.equal(getLifecycleStage(removed).badge, '官网已下架');
  assert.equal(filterJobs([removed], { ...defaultFilters, city: '全部城市' }, {}, null).length, 0);
  assert.equal(filterJobs([removed], { ...defaultFilters, city: '全部城市', showExpired: true }, {}, null).length, 1);
  assert.equal(personalFor(removed, { [removed.id]: { saved: true, applied: true } }).saved, true);
  assert.match(generateJobTimeline(removed).at(-1)!.detail, /完整核验/);
});

void test('a single missing inventory shows uncertainty and a later reappearance reopens the job', () => {
  const missing = { ...job, listing_status: 'unconfirmed' as const, deadline: null };
  assert.equal(isExpired(missing), false);
  assert.equal(getLifecycleStage(missing).stage, 'unconfirmed');
  assert.match(generateJobTimeline(missing).at(-1)!.detail, /等待再次核验/);
  const reopened = { ...missing, listing_status: 'active' as const };
  assert.equal(getLifecycleStage(reopened).stage, 'accepting');
});
void test('hidden opportunities remain recoverable', () => {
  const personal = { [job.id]: { hidden: true } };
  assert.equal(filterJobs([job], defaultFilters, personal, null).length, 0);
  assert.equal(
    filterJobs([job], { ...defaultFilters, view: 'hidden' }, personal, null)
      .length,
    1,
  );
});
void test('import rejects malicious or invalid properties', () => {
  assert.throws(() =>
    validatePersonal(JSON.parse('{"__proto__":{"saved":true}}')),
  );
  assert.throws(() => validatePersonal({ [job.id]: { saved: 'yes' } }));
  assert.deepEqual(validatePersonal({ [job.id]: { saved: true } })[job.id], {
    saved: true,
  });
});
void test('unsafe application URL never renders as executable link', () => {
  assert.equal(externalUrl('javascript:alert(1)'), undefined);
  assert.equal(
    externalUrl('https://example.com/apply'),
    'https://example.com/apply',
  );
});
void test('multi-keyword space-separated query matches all terms', () => {
  const sample = {
    ...job,
    title: '资深制程研发工程师',
    company: '泉意光罩光电科技（济南）有限公司',
    directions: ['技术 / 研发'],
    body: '',
    excerpt: '面向2027应届毕业生，专业要求光学、材料',
    cities: ['济南'],
  };
  assert.equal(filterJobs([sample], { ...defaultFilters, query: '研发' }, {}, null).length, 1);
  assert.equal(filterJobs([sample], { ...defaultFilters, query: '研发 泉意' }, {}, null).length, 1);
  assert.equal(filterJobs([sample], { ...defaultFilters, query: '研发 2027 济南' }, {}, null).length, 1);
  assert.equal(filterJobs([sample], { ...defaultFilters, query: '研发 审计' }, {}, null).length, 0);
});

void test('parseSalaryRange extracts accurate monthly ranges and rejects invalid strings', () => {
  const job1 = { ...job, title: '软件工程师\n6000-8000元' };
  assert.deepEqual(parseSalaryRange(job1), { min: 6000, max: 8000, raw: '6000-8000元' });

  const job2 = { ...job, title: '算法科学家\n20000元以上' };
  assert.deepEqual(parseSalaryRange(job2), { min: 20000, max: Number.POSITIVE_INFINITY, raw: '20000元以上' });

  const job3 = { ...job, title: '前端开发（8k-15k）' };
  assert.deepEqual(parseSalaryRange(job3), { min: 8000, max: 15000, raw: '（8k-15k）' });

  const job4 = { ...job, title: '架构师 15~18W/年' };
  assert.deepEqual(parseSalaryRange(job4), { min: 12500, max: 15000, raw: '15~18W/年' });

  const jobExcerpt = { ...job, title: '管培生', excerpt: '薪资待遇：8000-12000元/月，五险一金' };
  assert.deepEqual(parseSalaryRange(jobExcerpt), { min: 8000, max: 12000, raw: '8000-12000元' });

  const jobNegotiable = { ...job, title: '行长助理', excerpt: '薪资待遇：面议' };
  assert.equal(parseSalaryRange(jobNegotiable), null);

  const jobDate = { ...job, title: '校园招聘2026-09' };
  assert.equal(parseSalaryRange(jobDate), null);
});

void test('getDeadlineCountdown computes correct urgency and days left', () => {
  const base = Date.parse('2026-09-14T12:00:00+08:00');
  
  // Past deadline
  const expired = getDeadlineCountdown('2026-09-13T12:00:00+08:00', base);
  assert.equal(expired?.urgency, 'expired');
  assert.equal(expired?.text, '已截止');

  // Same day
  const today = getDeadlineCountdown('2026-09-14T23:59:59+08:00', base);
  assert.equal(today?.urgency, 'urgent');
  assert.equal(today?.text, '今日截止');

  // 1 day left
  const oneDay = getDeadlineCountdown('2026-09-15T18:00:00+08:00', base);
  assert.equal(oneDay?.urgency, 'urgent');
  assert.equal(oneDay?.text, '剩 1 天截止');

  // 5 days left
  const warning = getDeadlineCountdown('2026-09-19T12:00:00+08:00', base);
  assert.equal(warning?.urgency, 'warning');
  assert.equal(warning?.text, '剩 5 天截止');

  // 20 days left
  const normal = getDeadlineCountdown('2026-10-04T12:00:00+08:00', base);
  assert.equal(normal?.urgency, 'normal');
  assert.equal(normal?.text, '剩 20 天');
});

void test('filterJobs filters by salary expectation accurately', () => {
  const lowPay = { ...job, id: 'low', title: '文员 4000-5000元' };
  const midPay = { ...job, id: 'mid', title: '会计 7000-9000元' };
  const highPay = { ...job, id: 'high', title: '算法 18000-25000元' };
  const unstated = { ...job, id: 'unknown', title: '行政专员' };

  const all = [lowPay, midPay, highPay, unstated];

  const atLeast8k = filterJobs(all, { ...defaultFilters, salary: '8K以上' }, {}, null);
  assert.deepEqual(atLeast8k.map((j) => j.id), ['high', 'mid']);

  const atLeast15k = filterJobs(all, { ...defaultFilters, salary: '15K以上' }, {}, null);
  assert.deepEqual(atLeast15k.map((j) => j.id), ['high']);

  const allSalaries = filterJobs(all, { ...defaultFilters, salary: '全部' }, {}, null);
  assert.equal(allSalaries.length, 4);
});

void test('filterJobs multi-mode sorting operates correctly', () => {
  const baseTime = Date.parse('2026-09-14T12:00:00+08:00');
  const jobSoon = { ...job, id: 'soon', title: '急招\n6000-8000元', deadline: '2026-09-16T00:00:00+08:00', published_at: '2026-09-01' };
  const jobLater = { ...job, id: 'later', title: '常招\n20000元以上', deadline: '2026-09-30T00:00:00+08:00', published_at: '2026-09-10' };
  const jobNoDeadline = { ...job, id: 'nodeadline', title: '国企\n10000-15000元', deadline: null, published_at: '2026-09-12' };

  // Sort by deadline_asc: upcoming deadline first
  const deadlineSorted = filterJobs([jobLater, jobNoDeadline, jobSoon], { ...defaultFilters, sort: 'deadline_asc' }, {}, null, baseTime);
  assert.deepEqual(deadlineSorted.map((j) => j.id), ['soon', 'later', 'nodeadline']);

  // Sort by salary_desc: highest salary first
  const salarySorted = filterJobs([jobSoon, jobLater, jobNoDeadline], { ...defaultFilters, sort: 'salary_desc' }, {}, null, baseTime);
  assert.deepEqual(salarySorted.map((j) => j.id), ['later', 'nodeadline', 'soon']);
});

void test('count-only filtering shares every city/personal rule and sort keys respect clock changes', () => {
  const at = Date.parse('2026-10-30T12:00:00+08:00');
  const rows = [
    { ...job, id: 'dated', published_at: '2026-10-30', deadline: '2026-10-31', cities: ['北京'], location_evidence: ['工作地点：北京'] },
    { ...job, id: 'future', published_at: '2026-10-31', deadline: null, cities: ['上海'], location_evidence: ['工作地点：上海'] },
    { ...job, id: 'bad', published_at: 'invalid', deadline: 'invalid', cities: [], location_evidence: [] },
    { ...job, id: 'expired', published_at: '2026-10-29', deadline: '2026-10-29', cities: ['北京'], location_evidence: ['工作地点：北京'] },
  ];
  const personal = { dated: { saved: true }, future: { hidden: true }, bad: { applied: true } };
  for (const view of ['all', 'saved', 'planned', 'applied', 'hidden', 'pipeline']) {
    for (const locationScope of ['exact', 'possible', 'unknown'] as const) {
      for (const sort of ['newest', 'deadline_asc', 'salary_desc'] as const) {
        const filters = { ...defaultFilters, view, workCities: ['北京', '上海'], locationScope, sort, showExpired: true };
        assert.equal(countMatchingJobs(rows, filters, personal, null, at), filterJobs(rows, filters, personal, null, at).length);
      }
    }
  }
  const filters = { ...defaultFilters, city: '全部城市', workCities: [], showExpired: true };
  assert.equal(filterJobs(rows, filters, {}, null, at)[0].id, 'dated');
  assert.equal(filterJobs(rows, filters, {}, null, at + 86400000)[0].id, 'future');
  assert.deepEqual(rows.map(row => row.id), ['dated', 'future', 'bad', 'expired']);
});

void test('deadline calendar days use Beijing midnight across zones, leap days and exact expiry', () => {
  const at = Date.parse('2026-10-30T23:59:30+08:00');
  assert.equal(getDeadlineCountdown('2026-10-30', at)?.daysLeft, 0);
  assert.equal(getDeadlineCountdown('2026-10-31', at)?.daysLeft, 1);
  assert.equal(getDeadlineCountdown('2026-11-01T00:01:00+08:00', at)?.daysLeft, 2);
  assert.equal(getDeadlineCountdown('2026-10-31T16:01:00Z', at)?.daysLeft, 2);
  assert.equal(getDeadlineCountdown('2028-03-01', Date.parse('2028-02-28T20:00:00+08:00'))?.daysLeft, 2);
  assert.equal(getDeadlineCountdown('2026-10-30T23:59:30+08:00', at)?.urgency, 'expired');
  assert.equal(getDeadlineCountdown('invalid', at), null);
  assert.equal(getDeadlineCountdown('2026-02-30', at), null);
});

void test('unknown employer sectors remain accessible without relabelling them as enterprises', () => {
  const generalJob = { ...job, id: 'general', title: '复旦大学辅导员招聘', sectors: ['综合'] };
  const enterpriseJob = { ...job, id: 'enterprise', title: '华为技术招聘', sectors: ['企业 / 其他'] };
  const stateJob = { ...job, id: 'state', title: '国家电网招聘', sectors: ['国企'] };
  const emptyJob = { ...job, id: 'empty', sectors: [] };
  const mixedJob = { ...stateJob, id: 'mixed', sectors: ['综合', '国企'] };

  const pool = [generalJob, enterpriseJob, stateJob, emptyJob, mixedJob];

  const enterpriseResults = filterJobs(pool, { ...defaultFilters, sector: '企业 / 其他' }, {}, null);
  assert.deepEqual(enterpriseResults.map((j) => j.id), ['enterprise']);

  for (const sector of [UNKNOWN_SECTOR, '综合（高校 / 平台公告）', '综合']) {
    const generalResults = filterJobs(pool, { ...defaultFilters, sector }, {}, null);
    assert.deepEqual(generalResults.map((j) => j.id).sort(), ['empty', 'general']);
  }

  const stateResults = filterJobs(pool, { ...defaultFilters, sector: '国企' }, {}, null);
  assert.deepEqual(stateResults.map((j) => j.id).sort(), ['mixed', 'state']);
  assert.equal(filterJobs(pool, defaultFilters, {}, null).length, pool.length);
});

void test('normalizeCompanyName strips common legal suffixes', () => {
  assert.equal(normalizeCompanyName('中国石油天然气股份有限公司'), '中国石油天然气');
  assert.equal(normalizeCompanyName('浪潮集团有限公司'), '浪潮');
  assert.equal(normalizeCompanyName('海尔智家股份有限公司'), '海尔智家');
  assert.equal(normalizeCompanyName(undefined), '');
});

void test('company display uses official source identity without guessing from the job title', () => {
  const hisenseDept = formatCompanyDisplay('全球营销中心-中国区', '销售经理（全国）(J45816)', 'hisense-campus');
  assert.equal(hisenseDept.displayCompany, '海信集团 · 全球营销中心-中国区');
  assert.equal(hisenseDept.monogram, '海信');
  assert.equal(formatCompanyDisplay('研发中心', '嵌入式软件工程师').displayCompany, '研发中心');
  assert.equal(formatCompanyDisplay('全球营销中心-中国区', '海尔集团校园招聘').displayCompany, '全球营销中心-中国区');
  assert.equal(formatCompanyDisplay('全球营销中心-中国区', '', 'haier-campus').displayCompany, '海尔集团 · 全球营销中心-中国区');

  const regular = formatCompanyDisplay('海尔智家股份有限公司', '海尔智家2027届校园招聘');
  assert.equal(regular.displayCompany, '海尔智家股份有限公司');
  assert.equal(regular.monogram, '海尔');

  const inspur = formatCompanyDisplay('浪潮集团有限公司', '软件工程师');
  assert.equal(inspur.displayCompany, '浪潮集团有限公司');
  assert.equal(inspur.monogram, '浪潮');

  const unknown = formatCompanyDisplay('', '某公司公开招聘公告');
  assert.equal(unknown.displayCompany, '企业名称待核实');
  assert.equal(unknown.monogram, '某公');
  assert.equal(filterJobs([{ ...job, source_id: 'hisense-campus', company: '全球营销中心-中国区', title: '销售经理' }],
    { ...defaultFilters, query: '海信' }, {}, null).length, 1);
});

void test('calendar and legacy links preserve their known activity title and canonical record', () => {
  assert.equal(eventDisplayTitle({ ...job, company: '', title: '中粮集团校园宣讲会' }), '中粮集团校园宣讲会');
  assert.equal(eventDisplayTitle({ ...job, company: '', title: '' }), '校园活动');
  const current = { ...job, duplicate_ids: ['old-copy'] };
  assert.equal(resolveJobId([current], 'old-copy'), current);
  assert.equal(resolveJobId([current], job.id), current);
  assert.equal(resolveJobId([current], 'missing'), undefined);
  const primary = { ...job, id: 'old-copy' };
  assert.equal(resolveJobId([current, primary], 'old-copy'), primary);
});

void test('normalizeTitleCore removes bracket prefixes and notice noise', () => {
  assert.equal(normalizeTitleCore('【央企直聘】中国石化2027年度校园招聘公告'), '中国石化2027年度');
  assert.equal(normalizeTitleCore('浪潮集团2027届校园招聘简章'), '浪潮集团2027届');
  assert.equal(normalizeTitleCore('青岛海尔软件开发工程师招聘'), '青岛海尔软件开发工程师');
});

void test('mergeDuplicateOpportunities merges multi-channel postings of same company and cohort', () => {
  const jobSdu: Job = {
    ...job,
    id: 'sdu-101',
    source_id: 'sdu',
    source: 'sdu',
    source_name: '山东大学就业网',
    source_url: 'https://job.sdu.edu.cn/101',
    company: '中国石化集团有限公司',
    title: '【央企直聘】中国石化2027届校园招聘公告',
    kind: '招聘公告',
    published_at: '2026-09-12',
    cities: ['济南'],
  };

  const jobUpc: Job = {
    ...job,
    id: 'upc-202',
    source_id: 'upc',
    source: 'upc',
    source_name: '中国石油大学（华东）就业指导中心',
    source_url: 'https://career.upc.edu.cn/202',
    application_url: 'https://job.sinopec.com/apply',
    company: '中国石化股份有限公司',
    title: '中国石化2027届高校毕业生校园招聘简章',
    kind: '招聘公告',
    published_at: '2026-09-13',
    cities: ['青岛'],
  };

  const jobDifferent: Job = {
    ...job,
    id: 'ytu-303',
    source_id: 'ytu',
    source: 'ytu',
    source_name: '烟台大学就业网',
    source_url: 'https://job.ytu.edu.cn/303',
    company: '烟台万华化学集团股份有限公司',
    title: '万华化学2027届校园招聘',
    kind: '招聘公告',
    published_at: '2026-09-14',
    cities: ['烟台'],
  };

  const merged = mergeDuplicateOpportunities([jobSdu, jobUpc, jobDifferent]);
  assert.equal(merged.length, 2);

  const sinopecJob = merged.find((j) => j.company.includes('中国石化'));
  assert.ok(sinopecJob);
  assert.ok(sinopecJob.cities.includes('济南'));
  assert.ok(sinopecJob.cities.includes('青岛'));
  assert.equal(sinopecJob.application_url, 'https://job.sinopec.com/apply');
  assert.equal(sinopecJob.source || sinopecJob.source_id, 'sdu');
  assert.equal(sinopecJob.duplicate_sources?.length, 1);
  assert.equal(sinopecJob.duplicate_sources[0].source, 'upc');
});

void test('mergeDuplicateOpportunities does not incorrectly merge different specific positions', () => {
  const posA: Job = {
    ...job,
    id: 'pos-1',
    source_id: 'sdu',
    source: 'sdu',
    company: '歌尔股份有限公司',
    title: '声学算法工程师',
    kind: '具体岗位',
    cities: ['潍坊'],
  };
  const posB: Job = {
    ...job,
    id: 'pos-2',
    source_id: 'upc',
    source: 'upc',
    company: '歌尔股份有限公司',
    title: '嵌入式软件工程师',
    kind: '具体岗位',
    cities: ['潍坊'],
  };

  const merged = mergeDuplicateOpportunities([posA, posB]);
  assert.equal(merged.length, 2);
});

void test('locationMatch handles province branch and expanded detailLocation labels', () => {
  const provBranchJob: Job = {
    ...job,
    cities: [],
    location_evidence: ['工作地点：山东省各分支机构（标题/单位明确机构）'],
  };
  assert.equal(locationMatch(provBranchJob, '济南'), 'possible');
  assert.equal(locationMatch(provBranchJob, '青岛'), 'possible');
  assert.equal(locationMatch(provBranchJob, '广州'), 'none');

  const orgJob: Job = {
    ...job,
    cities: [],
    location_evidence: ['招聘机构：济南市分行、淄博市分行'],
  };
  assert.equal(locationMatch(orgJob, '济南'), 'exact');
  assert.equal(locationMatch(orgJob, '淄博'), 'exact');
  assert.equal(locationMatch(orgJob, '青岛'), 'none');

  const locJob: Job = {
    ...job,
    cities: [],
    location_evidence: ['意向工作地：青岛市'],
  };
  assert.equal(locationMatch(locJob, '青岛'), 'exact');
  assert.equal(locationMatch(locJob, '济南'), 'none');

  const empLocJob: Job = {
    ...job,
    cities: [],
    location_evidence: ['用人单位所在地：青岛市'],
  };
  assert.equal(locationMatch(empLocJob, '青岛'), 'unknown');
});

void test('personalFor preserves duplicate saved status when master has readAt', () => {
  const masterJob: Job = { ...job, id: 'master-1', duplicate_ids: ['dup-1'] };
  const personal = {
    'dup-1': { saved: true },
    'master-1': { readAt: '2026-09-14T10:00:00.000Z' },
  };
  const status = personalFor(masterJob, personal);
  assert.equal(status.saved, true, '副记录的收藏状态不能被主记录的已读状态抹掉');
  assert.equal(status.readAt, '2026-09-14T10:00:00.000Z');
});

void test('parseSalaryRange converts annual salary in text and salary_desc sorts correctly', () => {
  const annualJob: Job = {
    ...job,
    title: '某央企科技管培生',
    excerpt: '薪资待遇：80000-120000元/年，提供五险一金',
  };
  const parsed = parseSalaryRange(annualJob);
  assert.ok(parsed);
  assert.equal(parsed.min, Math.round(80000 / 12));
  assert.equal(parsed.max, Math.round(120000 / 12));

  // Sorting test: 30k-40k/月 should rank above 6000元以上
  const jobHighSalary: Job = { ...job, id: 'high-1', title: '高薪架构师（30k-40k）' };
  const jobAboveSalary: Job = { ...job, id: 'above-1', title: '初级助理 6000元以上' };
  const sorted = filterJobs([jobAboveSalary, jobHighSalary], { ...defaultFilters, sort: 'salary_desc' }, {}, null);
  assert.equal(sorted[0].id, 'high-1', '30k-40k 应当排在 6000元以上 前面');
});

void test('mergeDuplicateOpportunities keeps supplemental recruitment separate from regular campus recruitment', () => {
  const regJob: Job = {
    ...job,
    id: 'reg-a',
    title: '字节跳动2027届秋季校园招聘',
    company: '北京字节跳动科技有限公司',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2027'],
  };
  const suppJob: Job = {
    ...job,
    id: 'supp-a',
    title: '字节跳动2027届秋招补录公告',
    company: '北京字节跳动科技有限公司',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2027'],
  };
  const merged = mergeDuplicateOpportunities([regJob, suppJob]);
  assert.equal(merged.length, 2, '秋招补录公告不应与原秋招公告合并');
});

void test('filterJobs matches queries against specific position names and majors from position tables', () => {
  const noticeJob: Job = {
    ...job,
    id: 'pos-job-1',
    title: '某大型国有企业2027校园招聘公告',
    company: '大型国企集团',
    positions: [
      {
        name: '集成电路EDA算法开发工程师',
        majors: ['微电子科学与工程', '集成电路设计'],
        education: '硕士研究生',
        city: '济南',
        count: '5人',
      },
      {
        name: '审计风控专员',
        majors: ['审计学', '财务管理'],
        education: '本科及以上',
        city: '青岛',
        count: '2人',
      },
    ],
    position_count: 2,
    sample_positions: ['集成电路EDA算法开发工程师', '审计风控专员'],
    majors: ['微电子科学与工程', '集成电路设计', '审计学', '财务管理'],
  };

  // Search by specific major inside position table
  const resultsByMajor = filterJobs([noticeJob], { ...defaultFilters, city: '全部城市', query: '微电子' }, {}, null);
  assert.equal(resultsByMajor.length, 1, '应根据岗位表中的需求专业命中公告');

  // Search by specific position title inside position table
  const resultsByPos = filterJobs([noticeJob], { ...defaultFilters, city: '全部城市', query: 'EDA算法' }, {}, null);
  assert.equal(resultsByPos.length, 1, '应根据岗位表中的具体职位名称命中公告');

  // Unrelated keyword should not match
  const resultsUnrelated = filterJobs([noticeJob], { ...defaultFilters, city: '全部城市', query: '临床医学' }, {}, null);
  assert.equal(resultsUnrelated.length, 0, '不包含的专业不应命中');
});

void test('mergeDuplicateOpportunities merges positions and majors across channels', () => {
  const jobChan1: Job = {
    ...job,
    id: 'chan-1',
    title: '海尔智家2027届校园招聘',
    company: '海尔智家股份有限公司',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2027'],
    positions: [
      { name: '嵌入式软件工程师', majors: ['电子信息', '计算机'], city: '青岛' },
    ],
    position_count: 1,
    majors: ['电子信息', '计算机'],
  };
  const jobChan2: Job = {
    ...job,
    id: 'chan-2',
    title: '海尔智家2027届校园招聘简章',
    company: '海尔智家股份有限公司',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2027'],
    positions: [
      { name: '海外电商运营', majors: ['国际经济与贸易', '英语'], city: '青岛' },
    ],
    position_count: 1,
    majors: ['国际经济与贸易', '英语'],
  };

  const merged = mergeDuplicateOpportunities([jobChan1, jobChan2]);
  assert.equal(merged.length, 1, '同企业同批次应合并');
  assert.equal(merged[0].position_count, 2, '两渠道不同的岗位明细应合并保留');
  assert.equal(merged[0].positions?.length, 2);
  assert.ok(merged[0].majors?.includes('电子信息'));
  assert.ok(merged[0].majors?.includes('国际经济与贸易'));
});

void test('getLifecycleStage computes accurate stage labels and badges', () => {
  const now = Date.parse('2026-09-14T10:00:00+08:00');

  // 1. Expired
  const expJob: Job = { ...job, deadline: '2026-09-10' };
  assert.equal(getLifecycleStage(expJob, now).stage, 'expired');
  assert.equal(getLifecycleStage(expJob, now).badge, '已截止');

  // 2. Expiring soon (within 3 days)
  const soonJob: Job = { ...job, deadline: '2026-09-16' };
  assert.equal(getLifecycleStage(soonJob, now).stage, 'expiring_soon');
  assert.ok(getLifecycleStage(soonJob, now).badge.includes('剩 2 天截止'));

  // 3. Extended deadline
  const extJob: Job = {
    ...job,
    title: '关于延长2027年秋季校园招聘报名时间的通知',
    deadline: '2026-10-15',
  };
  assert.equal(getLifecycleStage(extJob, now).stage, 'extended');
  assert.equal(getLifecycleStage(extJob, now).badge, '🔔 截止延期');

  // 4. Supplemental
  const suppJob: Job = {
    ...job,
    title: '某国企2027校招春季补录公告',
    deadline: '2026-10-30',
  };
  assert.equal(getLifecycleStage(suppJob, now).stage, 'supplemental');
  assert.equal(getLifecycleStage(suppJob, now).badge, '🔥 补录招募');

  // 5. Selection stage
  const selJob: Job = {
    ...job,
    title: '某科技公司2027校招笔试面试考核安排通知',
    deadline: '2026-10-30',
  };
  assert.equal(getLifecycleStage(selJob, now).stage, 'selection');
  assert.equal(getLifecycleStage(selJob, now).badge, '📢 考核阶段');

  // 6. Regular accepting
  const normalJob: Job = {
    ...job,
    title: '某科技公司2027秋季校园招聘启事',
    deadline: '2026-10-30',
  };
  assert.equal(getLifecycleStage(normalJob, now).stage, 'accepting');
  assert.equal(getLifecycleStage(normalJob, now).badge, '✨ 网申中');

  const unknownDeadlineJob: Job = {
    ...job,
    title: '某科技公司招聘公告',
    deadline: null,
  };
  assert.equal(getLifecycleStage(unknownDeadlineJob, now).label, '状态待核实');
  const unknownStatus = generateJobTimeline(unknownDeadlineJob, now).find((event) => event.date === '当前状态');
  assert.ok(unknownStatus?.detail.includes('开放状态待核实'));
});

void test('generateJobTimeline synthesizes chronological events and current status', () => {
  const testJob: Job = {
    ...job,
    source_name: '山东大学就业网',
    published_at: '2026-09-01',
    deadline: '2026-09-25',
    position_count: 5,
    duplicate_sources: [
      {
        source_name: '南开大学就业网',
        url: 'https://nankai.example/job',
        title: '南开大学就业网',
        published_at: '2026-09-08',
      },
    ],
    recent_change: {
      type: 'deadline_extended',
      label: '截止延期',
      date: '2026-09-10',
      detail: '报名截止时间延长至 2026-09-25',
    },
  };

  const timeline = generateJobTimeline(testJob, Date.parse('2026-09-14T10:00:00+08:00'));
  assert.ok(timeline.length >= 4, '应生成包含首发、跨渠道发布、变更及当前状态的时间线');

  const types = timeline.map((e) => e.type);
  assert.ok(types.includes('published'), '应包含首次发布');
  assert.ok(types.includes('source_repost'), '应包含跨校发布');
  assert.ok(types.includes('deadline_extended'), '应包含截止延期');

  const lastNode = timeline[timeline.length - 1];
  assert.equal(lastNode.date, '当前状态');
  assert.ok(lastNode.detail.includes('还剩'));
});

void test('filterJobs filters opportunities by changeType', () => {
  const now = Date.parse('2026-09-14T10:00:00+08:00');

  const normalJob: Job = {
    ...job,
    id: 'norm-1',
    title: '浪潮集团2027校园招聘启事',
    published_at: '2026-09-01',
    deadline: '2026-10-30',
  };
  const extendedJob: Job = {
    ...job,
    id: 'ext-1',
    title: '海信集团2027校招报名延期公告',
    deadline: '2026-10-15',
    recent_change: {
      type: 'deadline_extended',
      label: '截止延期',
      date: '2026-09-10',
      detail: '报名时间延长至10-15',
    },
  };
  const suppJob: Job = {
    ...job,
    id: 'supp-1',
    title: '重汽集团2027秋招补录公告',
    deadline: '2026-10-20',
  };

  const jobsList = [normalJob, extendedJob, suppJob];

  // 1. 全部
  const all = filterJobs(jobsList, { ...defaultFilters, city: '全部城市', changeType: '全部' }, {}, null, now);
  assert.equal(all.length, 3);

  // 2. 有变更
  const changed = filterJobs(jobsList, { ...defaultFilters, city: '全部城市', changeType: '有变更' }, {}, null, now);
  assert.equal(changed.length, 2);
  assert.ok(changed.some((j) => j.id === 'ext-1'));
  assert.ok(changed.some((j) => j.id === 'supp-1'));

  // 3. 截止延期
  const extOnly = filterJobs(jobsList, { ...defaultFilters, city: '全部城市', changeType: '截止延期' }, {}, null, now);
  assert.equal(extOnly.length, 1);
  assert.equal(extOnly[0].id, 'ext-1');

  // 4. 补录招募
  const suppOnly = filterJobs(jobsList, { ...defaultFilters, city: '全部城市', changeType: '补录招募' }, {}, null, now);
  assert.equal(suppOnly.length, 1);
  assert.equal(suppOnly[0].id, 'supp-1');
});

void test('mergeDuplicateOpportunities and generateJobTimeline strictly produce only one 首次发布', () => {
  const jobSdu: Job = {
    ...job,
    id: 'sdu-goertek',
    company: '歌尔股份有限公司',
    title: '歌尔股份2027全球校园招聘启事',
    source_name: '山东大学就业信息网',
    source_url: 'https://job.sdu.edu.cn/detail/1',
    published_at: '2026-09-07',
    timeline: [
      {
        date: '2026-09-07',
        type: 'published',
        title: '首次发布',
        detail: '来源于 山东大学就业信息网',
        source: '山东大学就业信息网',
      },
    ],
  };

  const jobUpc: Job = {
    ...job,
    id: 'upc-goertek',
    company: '歌尔股份有限公司',
    title: '歌尔股份2027全球校园招聘启事',
    source_name: '中国石油大学（华东）就业网',
    source_url: 'https://job.upc.edu.cn/detail/2',
    published_at: '2026-09-14',
    timeline: [
      {
        date: '2026-09-14',
        type: 'published',
        title: '首次发布',
        detail: '来源于 中国石油大学（华东）就业网',
        source: '中国石油大学（华东）就业网',
      },
    ],
  };

  const merged = mergeDuplicateOpportunities([jobSdu, jobUpc]);
  assert.equal(merged.length, 1);
  // Published_at must remain the earliest publication date across channels
  assert.equal(merged[0].published_at, '2026-09-07');

  const timeline = generateJobTimeline(merged[0], Date.parse('2026-09-14T10:00:00+08:00'));
  const firstPubEvents = timeline.filter((e) => e.title === '首次发布');
  assert.equal(firstPubEvents.length, 1, '时间线中必须有且仅有一次首次发布');
  assert.equal(firstPubEvents[0].date, '2026-09-07');
  assert.equal(firstPubEvents[0].source, '山东大学就业信息网');

  const repostEvents = timeline.filter((e) => e.title === '跨渠道发布');
  assert.ok(repostEvents.length >= 1, '跨校重复发布必须显示为跨渠道发布');
  assert.equal(repostEvents[0].date, '2026-09-14');
  assert.ok(repostEvents[0].detail.includes('中国石油大学'));
});

void test('long-term recruitment with null deadline remains active and visible even when published > 60 days ago', () => {
  const now = Date.parse('2026-09-14T10:00:00+08:00');
  const longTermJob: Job = {
    ...job,
    id: 'long-term-1',
    title: '某央企研究院长期招募青年科学家及博士后公告',
    published_at: '2026-07-01',
    last_verified_at: '2026-09-14T09:00:00+08:00',
    deadline: null,
    body: '长期招聘，招满为止，目前持续接受简历投递。',
  };

  assert.equal(isExpired(longTermJob, now), false);

  const stage = getLifecycleStage(longTermJob, now);
  assert.notEqual(stage.stage, 'expired');
  assert.ok(stage.label.includes('长期招募中') || stage.badge.includes('长期') || stage.badge.includes('进行中'));

  const filtered = filterJobs([longTermJob], { ...defaultFilters, city: '全部城市' }, {}, null, now);
  assert.equal(filtered.length, 1);
});

void test('radar change filter and filterJobs 有变更 both respect 30-day window and exclude 岗位表就绪', () => {
  const now = Date.parse('2026-09-14T10:00:00+08:00');

  const oldChangeJob: Job = {
    ...job,
    id: 'old-change',
    recent_change: {
      type: 'content_updated',
      label: '正文更新',
      date: '2026-01-10',
      detail: '更新了联系人电话',
    },
  };

  const initialTableJob: Job = {
    ...job,
    id: 'initial-table',
    recent_change: {
      type: 'positions_updated',
      label: '岗位表就绪',
      date: '2026-09-10',
      detail: '提取到 5 个岗位',
    },
  };

  const freshChangeJob: Job = {
    ...job,
    id: 'fresh-change',
    recent_change: {
      type: 'deadline_extended',
      label: '截止延期',
      date: '2026-09-12',
      detail: '截止日期延至10月底',
    },
  };

  const byChangeType = filterJobs(
    [oldChangeJob, initialTableJob, freshChangeJob],
    { ...defaultFilters, city: '全部城市', changeType: '有变更' },
    {},
    null,
    now,
  );
  assert.equal(byChangeType.length, 1);
  assert.equal(byChangeType[0].id, 'fresh-change');

  const byRadarChange = filterJobs(
    [oldChangeJob, initialTableJob, freshChangeJob],
    { ...defaultFilters, city: '全部城市', radarFocus: 'change' },
    {},
    null,
    now,
  );
  assert.equal(byRadarChange.length, 1);
  assert.equal(byRadarChange[0].id, 'fresh-change');
});

void test('mergeDuplicateOpportunities merges branch company names with intermediate legal suffixes and year variations', () => {
  const jobYtu: Job = {
    ...job,
    id: 'ytu-psbc',
    source_name: '烟台大学',
    source_url: 'https://job.ytu.edu.cn/detail/1',
    company: '中国邮政储蓄银行山东省分行',
    title: '中国邮政储蓄银行山东省分行2027校园招聘',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2027'],
    published_at: '2026-09-14',
    deadline: '2026-10-07T23:59:59+08:00',
    cities: ['济南', '烟台', '青岛'],
  };

  const jobUpc: Job = {
    ...job,
    id: 'upc-psbc',
    source_name: '中国石油大学（华东）就业网',
    source_url: 'https://career.upc.edu.cn/detail/2',
    company: '中国邮政储蓄银行股份有限公司山东省分行',
    title: '中国邮政储蓄银行山东省分行2027年校园招聘',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: [],
    published_at: '2026-09-13',
    deadline: '2026-10-07T23:59:59+08:00',
    cities: ['济南'],
  };

  const merged = mergeDuplicateOpportunities([jobYtu, jobUpc]);
  assert.equal(merged.length, 1, '应成功合并跨渠道的中国邮政储蓄银行山东省分行校招公告');
  assert.equal(merged[0].duplicate_sources?.length, 1);
});

void test('mergeDuplicateOpportunities merges multi-cohort slash titles and identical generic school reposts without merging distinct roles', () => {
  const sharedExcerpt =
    '山东冠龙医疗用品有限公司（冠龙医疗集团）深耕骨科脊柱微创医疗器械领域，产品与业务覆盖国内市场并持续拓展海外。集团国际部负责全球出口业务，涵盖海外市场准入、渠道开发与大客户管理。';
  const glSchoolRepost: Job = {
    ...job,
    id: 'gl-qlu',
    source_name: '齐鲁工业大学 · 招聘公告',
    source_url: 'https://qlu.example/gl-1',
    company: '山东冠龙医疗用品有限公司',
    title: '山东冠龙医疗用品有限公司（冠龙医疗集团）面向我校招聘',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2025', '2026', '2027'],
    published_at: '2026-11-25',
    excerpt: sharedExcerpt,
    duplicate_sources: [
      { source: 'sdnu', source_name: '山东师范大学 · 招聘公告', title: '山东师范大学 · 招聘公告', url: 'https://sdnu.example/gl-2' },
    ],
    duplicate_ids: ['gl-sdnu'],
  };
  const glSlashTitle: Job = {
    ...job,
    id: 'gl-sdfmu',
    source_name: '山东第一医科大学 · 招聘公告',
    source_url: 'https://sdfmu.example/gl-3',
    company: '山东冠龙医疗用品有限公司',
    title: '山东冠龙医疗用品有限公司（冠龙医疗集团）2026/2027届校园招聘公告',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2025', '2026', '2027'],
    published_at: '2026-11-25',
    excerpt: sharedExcerpt,
    duplicate_sources: [
      { source: 'sdu', source_name: '山东大学 · 招聘公告', title: '山东大学 · 招聘公告', url: 'https://sdu.example/gl-4' },
    ],
    duplicate_ids: ['gl-sdu'],
  };

  const mergedGl = mergeDuplicateOpportunities([glSchoolRepost, glSlashTitle]);
  assert.equal(mergedGl.length, 1, '「面向我校招聘」与「2026/2027届校园招聘公告」应合并为同一卡片');
  assert.equal(mergedGl[0].duplicate_sources?.length, 3, '应完整保留两侧已合并的所有渠道来源');
  assert.ok(mergedGl[0].title.includes('2026/2027届校园招聘公告'), '合并后优先展示更完整的正式公告标题');

  const yxtExcerpt =
    '山东燕喜堂医药连锁有限公司成立于1998年，现拥有直营门店千余家，覆盖烟台、威海、青岛、济南等多地，提供完善的管培生与药学专业培养体系，欢迎应届毕业生投递。';
  const yxtNoCohort: Job = {
    ...job,
    id: 'yxt-1',
    source_name: '山东中医药大学 · 招聘公告',
    source_url: 'https://sdutcm.example/yxt-1',
    company: '山东燕喜堂医药连锁有限公司',
    title: '山东燕喜堂医药连锁有限公司面向我校招聘',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: [],
    published_at: '2026-11-20',
    excerpt: yxtExcerpt,
  };
  const yxtExplicit: Job = {
    ...job,
    id: 'yxt-2',
    source_name: '青岛大学 · 招聘公告',
    source_url: 'https://qdu.example/yxt-2',
    company: '山东燕喜堂医药连锁有限公司',
    title: '山东燕喜堂医药连锁有限公司2027届校园招聘',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2027'],
    published_at: '2026-11-22',
    excerpt: `山东燕喜堂医药连锁有限公司招聘简章\n${yxtExcerpt}`,
  };
  const mergedYxt = mergeDuplicateOpportunities([yxtNoCohort, yxtExplicit]);
  assert.equal(mergedYxt.length, 1, '缺少届别的通用「面向我校招聘」在正文摘要一致时应与「2027届校园招聘」合并');
  assert.deepEqual(mergedYxt[0].graduation_years, ['2027']);

  // Explicit single-cohort titles (2026届 vs 2027届) must stay separate even when both bodies mention ['2026', '2027'].
  const nio26: Job = {
    ...job,
    id: 'nio-26',
    source_url: 'https://example.org/nio-26',
    company: '上海蔚来汽车有限公司',
    title: '蔚来汽车2026届区域公司校园招聘简章',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2026', '2027'],
    published_at: '2026-10-10',
    excerpt: '蔚来汽车区域公司2026届校园招聘简章，面向海内外高校毕业生开放销售、服务与运营类多个岗位。',
  };
  const nio27: Job = {
    ...nio26,
    id: 'nio-27',
    source_url: 'https://example.org/nio-27',
    title: '蔚来汽车2027届区域公司校园招聘简章',
    published_at: '2026-11-10',
  };
  assert.equal(mergeDuplicateOpportunities([nio26, nio27]).length, 2, '标题明确为不同单届别的2026届与2027届公告不得合并');

  // Disjoint cohorts (2026届 vs 2027届) or distinct single-role postings must NOT merge.
  const chipIntro =
    '广东匠芯创科技有限公司成立于2021年，专注RISC-V工业级芯片研发与设计，团队来自海内外知名半导体企业，提供有竞争力的薪酬与股票期权激励。';
  const roleA: Job = {
    ...job,
    id: 'chip-a',
    source_url: 'https://nk.example/chip-1',
    company: '广东匠芯创科技有限公司',
    title: 'IC模拟电路工程师',
    kind: '招聘公告',
    types: ['社招'],
    graduation_years: [],
    published_at: '2026-11-20',
    excerpt: chipIntro,
  };
  const roleB: Job = {
    ...job,
    id: 'chip-b',
    source_url: 'https://nk.example/chip-2',
    company: '广东匠芯创科技有限公司',
    title: 'IC数字电路工程师',
    kind: '招聘公告',
    types: ['社招'],
    graduation_years: [],
    published_at: '2026-11-20',
    excerpt: chipIntro,
  };
  assert.equal(mergeDuplicateOpportunities([roleA, roleB]).length, 2, '共享企业简介的不同单一岗位公告不得误合并');

  const cohort26: Job = { ...yxtExplicit, id: 'yxt-26', source_url: 'https://qdu.example/yxt-26', title: '山东燕喜堂医药连锁有限公司2026届校园招聘', graduation_years: ['2026'] };
  const cohort27: Job = { ...yxtExplicit, id: 'yxt-27', source_url: 'https://qdu.example/yxt-27', title: '山东燕喜堂医药连锁有限公司2027届校园招聘', graduation_years: ['2027'] };
  assert.equal(mergeDuplicateOpportunities([cohort26, cohort27]).length, 2, '互不相交的2026届与2027届公告即使简介一致也不得合并');

  // Among peer universities, 山东财经大学 becomes primary display source while enterprise official portals keep primacy.
  const sdutPos: Job = {
    ...job,
    id: 'sdut-pos-1',
    source_id: 'sdut-positions',
    source_name: '山东理工大学 · 具体岗位',
    source_url: 'https://school.gxjy.sdei.edu.cn/sdut/school/companyissueinfo/edit1/42929',
    company: '山东联兴绿厦建筑科技有限公司',
    title: '山东联兴绿厦建筑科技有限公司 · 互联网软件开发工程师',
    kind: '具体岗位',
    types: ['校招'],
    cities: ['济南'],
  };
  const sdufePos: Job = {
    ...sdutPos,
    id: 'sdufe-pos-2',
    source_id: 'jobsdufe-positions',
    source_name: '山东财经大学 · 具体岗位',
    source_url: 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/42929',
  };
  const mergedPeer = mergeDuplicateOpportunities([sdutPos, sdufePos]);
  assert.equal(mergedPeer.length, 1);
  assert.equal(mergedPeer[0].id, 'sdut-pos-1', '提升主来源不得改变记录主 ID');
  assert.equal(mergedPeer[0].source_name, '山东财经大学 · 具体岗位');
  assert.equal(mergedPeer[0].source_id, 'jobsdufe-positions');
  assert.equal(mergedPeer[0].source_url, 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/42929');
  assert.equal(mergedPeer[0].duplicate_sources?.[0]?.source_name, '山东理工大学 · 具体岗位');

  const officialAnn: Job = {
    ...job,
    id: 'hisense-1',
    source_id: 'hisense-campus',
    source_name: '海信集团 · 校园招聘',
    source_url: 'https://hisense.zhiye.com/campus/1',
    application_url: 'https://hisense.zhiye.com/apply/1',
    company: '海信集团',
    title: '海信集团2027届校园招聘',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2027'],
  };
  const sdufeAnn: Job = {
    ...officialAnn,
    id: 'sdufe-hs-2',
    source_id: 'jobsdufe-announcements',
    source_name: '山东财经大学 · 招聘公告',
    source_url: 'https://school.gxjy.sdei.edu.cn/jobsdufe/jiuye/zhaopingg/detail/99999',
    application_url: null,
  };
  const mergedOfficial = mergeDuplicateOpportunities([officialAnn, sdufeAnn]);
  assert.equal(mergedOfficial.length, 1);
  assert.equal(mergedOfficial[0].source_name, '海信集团 · 校园招聘', '企业官网渠道不得被高校渠道降级');
  assert.equal(mergedOfficial[0].application_url, 'https://hisense.zhiye.com/apply/1');
});

void test('hasRecentJobChange and generateJobTimeline filter out generic boilerplate and accept specific diffs', () => {
  const now = Date.parse('2026-09-14T12:00:00+08:00');
  const boilerplateJob: Job = {
    ...job,
    id: 'bp-job',
    title: '某科技公司招聘启事',
    recent_change: {
      type: 'content_updated',
      label: '信息更新',
      date: '2026-09-14',
      detail: '招聘公告正文或附件内容已同步最新变动',
    },
    timeline: [
      {
        date: '2026-09-14',
        type: 'content_updated',
        title: '信息更新',
        detail: '招聘公告正文或附件内容已同步最新变动',
      },
    ],
  };

  assert.equal(hasRecentJobChange(boilerplateJob, now), false, '通用占位文案不应触发近期变更');
  const bpTimeline = generateJobTimeline(boilerplateJob, now);
  assert.equal(
    bpTimeline.some((e) => e.detail === '招聘公告正文或附件内容已同步最新变动'),
    false,
    '时间线应过滤掉无实质意义的通用占位文案',
  );

  const specificJob: Job = {
    ...job,
    id: 'specific-job',
    title: '某科技公司招聘启事',
    recent_change: {
      type: 'content_updated',
      label: '地点调整',
      date: '2026-09-14',
      detail: '工作地点新增「青岛」',
    },
    timeline: [
      {
        date: '2026-09-14',
        type: 'content_updated',
        title: '地点调整',
        detail: '工作地点新增「青岛」',
      },
    ],
  };

  assert.equal(hasRecentJobChange(specificJob, now), true, '具体地点调整应触发近期变更');
  const specificTimeline = generateJobTimeline(specificJob, now);
  assert.ok(
    specificTimeline.some((e) => e.detail === '工作地点新增「青岛」'),
    '时间线应保留具体差异内容',
  );
});

void test('brand department display, PICC/China Life formatting, card title deduplication, effective types, and education cleanup', () => {
  assert.equal(
    formatCompanyDisplay('未来技术研究院', '控制算法工程师', 'weichai-campus').displayCompany,
    '潍柴动力 · 未来技术研究院',
  );
  assert.equal(
    formatCompanyDisplay('创新药物研发中心(济南）', '药理研究员', 'qilu-pharma-campus').displayCompany,
    '齐鲁制药 · 创新药物研发中心(济南）',
  );
  assert.equal(
    formatCompanyDisplay('所属区县及以下机构', '人保健康-青岛分公司-理赔调查岗', 'picc-campus').displayCompany,
    '人保健康青岛分公司 · 所属区县及以下机构',
  );
  assert.equal(
    formatCompanyDisplay('寿险山东省分公司', '营销管理岗（市公司）', 'chinalife-campus').displayCompany,
    '中国人寿集团 · 寿险山东省分公司',
  );
  assert.equal(
    employerGroupName({ ...job, company: '未来技术研究院', source_id: 'weichai-campus' }),
    '潍柴动力',
  );
  assert.equal(
    employerGroupName({ ...job, company: '所属区县及以下机构', source_id: 'picc-campus' }),
    '中国人民保险集团',
  );
  assert.equal(
    cardJobTitle('山东九五电力技术有限公司 · 出纳', '山东九五电力技术有限公司', '山东九五电力技术有限公司'),
    '出纳',
  );
  assert.deepEqual(
    effectiveJobTypes({ types: [], source_id: 'qdu-positions', kind: '具体岗位' }),
    ['校招'],
  );
  assert.deepEqual(
    effectiveJobTypes({ types: [], source_id: 'sdjzu-jobs', kind: '具体岗位' }),
    ['校招'],
  );
  assert.deepEqual(
    effectiveJobTypes({ types: [], source_id: 'nankai', kind: '招聘公告', title: '桃李未来2027届教师岗春招提前批启动' }),
    ['校招'],
  );
  assert.deepEqual(
    effectiveJobTypes({ types: [], source_id: 'hdu-talks', kind: '宣讲会', title: '携程集团2027春季校园招聘宣讲' }),
    [],
  );
  assert.deepEqual(
    effectiveJobTypes({ types: [], source_id: 'jinan', kind: '招聘公告', title: '某企业2027年春季社会招聘公告' }),
    [],
  );
  const grouped = groupJobs([
    { ...job, id: 'p1', company: '山东九五电力技术有限公司', title: '山东九五电力技术有限公司 · 出纳', source_id: 'qdu-positions', kind: '具体岗位', types: [], graduation_years: [] },
    { ...job, id: 'p2', company: '山东九五电力技术有限公司', title: '山东九五电力技术有限公司 · 造价员', source_id: 'qdu-positions', kind: '具体岗位', types: [], graduation_years: [] },
  ]);
  assert.equal(grouped.length, 1);
  assert.equal(grouped[0].label, '届别未明确 · 校招');
  assert.equal(formatEducationDisplay('2027届\n本科及以上'), '本科及以上');
  assert.equal(formatEducationDisplay('2026届,2027届\n本科,硕士,博士'), '本科,硕士,博士');
  assert.equal(formatEducationDisplay('2027届'), '学历待核实');
  assert.equal(formatEducationDisplay('未明确 / 见原公告'), '学历待核实');
  assert.equal(formatEducationDisplay('招聘条件待核实', '原公告未明确'), '原公告未明确');
  assert.equal(formatCompanyDisplay('财务投资部', '投资分析岗', 'taiping-campus').displayCompany, '中国太平 · 财务投资部');
  assert.equal(formatCompanyDisplay('数质中心', 'AI算法工程师', 'hisense-campus').displayCompany, '海信集团 · 数质中心');
  assert.equal(formatCompanyDisplay('临床研究中心', 'CRA', 'qilu-pharma-social').displayCompany, '齐鲁制药 · 临床研究中心');
  assert.equal(formatCompanyDisplay('养老险山东省分公司', '综合管理岗', 'chinalife-campus').displayCompany, '中国人寿集团 · 养老险山东省分公司');
  assert.equal(formatCompanyDisplay('银川分公司', '查勘定损岗', 'picc-campus').displayCompany, '中国人民保险集团 · 银川分公司');
  assert.equal(formatCompanyDisplay('物流处', '物流专员', 'linglong-social').displayCompany, '玲珑轮胎 · 物流处');
  assert.equal(formatCompanyDisplay('固定收益总部', '债券交易员', 'chinastock-social').displayCompany, '中国银河证券 · 固定收益总部');
});


import {
  applyPersonalView,
  buildJobSearchMap,
  buildJobSearchText,
  chinaDayStart,
  countActiveFilters,
  countByLocationScope,
  filterJobsByContent,
  resetFilters,
} from '../lib/jobs.ts';

void test('prebuilt searchText map matches cloned search_text filtering without copying job objects', () => {
  const now = Date.parse('2026-09-10T12:00:00+08:00');
  const rawJobs: Job[] = [
    { ...job, id: 's-1', title: '海信集团校园招聘', company: '海信集团', body: undefined, cities: ['青岛'] },
    { ...job, id: 's-2', title: '齐鲁制药社招公告', company: '齐鲁制药', body: undefined, cities: ['济南'] },
    { ...job, id: 's-3', title: '浪潮软件研发工程师', company: '浪潮软件', body: undefined, cities: ['济南'] },
  ];
  const searchIndex: Record<string, string> = {
    's-1': '嵌入式C++ 图像算法 青岛研发中心',
    's-2': '药物合成制剂 临床试验CRA 生物工程',
    's-3': '分布式存储 Go语言 云原生架构',
  };
  const legacyCloned = rawJobs.map((j) => ({ ...j, search_text: searchIndex[j.id] ?? '' }));
  const searchMap = buildJobSearchMap(rawJobs, searchIndex);
  const lookup = (j: Job) => searchMap.get(j.id) ?? buildJobSearchText(j);

  for (const query of ['图像算法', '药物合成 生物工程', '浪潮 云原生', '不存在关键词']) {
    const f = { ...defaultFilters, city: '全部城市', query };
    assert.deepEqual(
      filterJobs(rawJobs, f, {}, null, now, lookup).map((j) => j.id),
      filterJobs(legacyCloned, f, {}, null, now).map((j) => j.id),
    );
    assert.deepEqual(
      filterJobsByContent(rawJobs, f, now, null, lookup).map((j) => j.id),
      filterJobsByContent(legacyCloned, f, now, null).map((j) => j.id),
    );
    const cityFilter = { ...defaultFilters, city: '济南', query };
    assert.deepEqual(
      countByLocationScope(rawJobs, cityFilter, {}, null, now, lookup),
      countByLocationScope(legacyCloned, cityFilter, {}, null, now),
    );
  }
});

void test('chinaDayStart returns Beijing midnight timestamp and only changes across CST day boundaries', () => {
  const morning = Date.parse('2026-10-28T08:15:00+08:00');
  const lateNight = Date.parse('2026-10-28T23:59:59+08:00');
  const expectedMidnight = Date.parse('2026-10-28T00:00:00+08:00');
  assert.equal(chinaDayStart(morning), expectedMidnight);
  assert.equal(chinaDayStart(lateNight), expectedMidnight);
  assert.equal(
    chinaDayStart(Date.parse('2026-10-29T00:00:01+08:00')),
    Date.parse('2026-10-29T00:00:00+08:00'),
  );
});

void test('filterJobsByContent + applyPersonalView equals filterJobs across views and sorts', () => {
  const now = Date.parse('2026-09-10T12:00:00+08:00');
  const since = '2026-09-01T00:00:00Z';
  const fixtures: Job[] = [
    { ...job, id: 'eq-1', title: 'Java后端工程师 15k-25k', cities: ['济南'], deadline: '2026-09-20', published_at: '2026-09-05' },
    { ...job, id: 'eq-2', title: '财务会计 8k-12k', cities: ['青岛'], deadline: '2026-09-12', published_at: '2026-09-08' },
    { ...job, id: 'eq-3', title: '算法实习生 6k-9k', cities: ['济南'], types: ['实习'], deadline: '2026-09-05', published_at: '2026-09-02' },
    { ...job, id: 'eq-4', title: '综合管理岗', cities: ['济南'], deadline: null, published_at: '2026-09-09', updated_at: '2026-09-09T00:00:00Z' },
  ];
  const personal = {
    'eq-1': { saved: true, readAt: '2026-09-06T00:00:00Z' },
    'eq-2': { saved: true, applied: true, application_stage: 'interview' as const },
    'eq-4': { hidden: true },
  };
  const filterCases = [
    { ...defaultFilters, city: '济南' },
    { ...defaultFilters, city: '全部城市', sort: 'deadline_asc' as const },
    { ...defaultFilters, city: '全部城市', sort: 'salary_desc' as const, showExpired: true },
    { ...defaultFilters, city: '济南', onlyUnread: true },
    { ...defaultFilters, city: '全部城市', view: 'planned' as const },
    { ...defaultFilters, city: '全部城市', view: 'pipeline' as const, applicationStage: 'interview' as const },
    { ...defaultFilters, city: '全部城市', view: 'saved' as const, showExpired: true },
    { ...defaultFilters, city: '全部城市', view: 'applied' as const, showExpired: true },
    { ...defaultFilters, city: '全部城市', view: 'hidden' as const, showExpired: true },
    { ...defaultFilters, city: '全部城市', query: '工程师' },
  ];
  for (const f of filterCases) {
    const combined = filterJobs(fixtures, f, personal, since, now).map((item) => item.id);
    const split = applyPersonalView(
      filterJobsByContent(fixtures, f, now, since),
      f,
      personal,
      now,
    ).map((item) => item.id);
    assert.deepEqual(split, combined);
  }
});

void test('countActiveFilters and resetFilters share a single 17-item filter contract excluding sort', () => {
  const cleanAllCities = { ...defaultFilters, city: '全部城市', workCities: [] as string[] };
  assert.equal(countActiveFilters(cleanAllCities), 0);
  assert.equal(countActiveFilters({ ...cleanAllCities, sort: 'deadline_asc' }), 0);
  assert.equal(countActiveFilters(defaultFilters), 1); // defaultFilters has city: '济南'

  const customized = {
    ...defaultFilters,
    city: '青岛',
    workCities: ['青岛', '济南'],
    type: '校招',
    year: '2027',
    sector: '国企',
    direction: '技术 / 研发',
    education: '硕士',
    major: '软件工程',
    salary: '15K以上',
    sort: 'salary_desc' as const,
    view: 'planned' as const,
  };
  assert.equal(countActiveFilters(customized), 8);

  const reset = resetFilters(customized);
  assert.deepEqual(reset.workCities, ['青岛', '济南']);
  assert.equal(reset.city, '青岛');
  assert.equal(reset.view, 'planned');
  assert.equal(reset.type, '全部');
  assert.equal(reset.sector, '全部');
  assert.equal(reset.direction, '全部');
  assert.equal(reset.education, '');
  assert.equal(reset.major, '');
  assert.equal(reset.salary, '全部');
  assert.equal(reset.sort, 'newest');
  assert.equal(countActiveFilters(reset), 1);
});

void test('annual W/万 salaries normalize to monthly without inflating 12x, HK branches stay overseas, and education matches downward', () => {
  const now = Date.parse('2026-11-14T10:00:00+08:00');
  const annualW = parseSalaryRange({
    ...job,
    title: '机械研发工程师',
    excerpt: '薪资：15W-50W',
    body: '薪资待遇：15W-50W',
  });
  assert.ok(annualW);
  assert.equal(annualW.min, 12500);
  assert.equal(annualW.max, 41667);

  const annualLowW = parseSalaryRange({
    ...job,
    title: '行政专员',
    excerpt: '薪资：8W-12W',
    body: '薪资：8W-12W',
  });
  assert.ok(annualLowW);
  assert.equal(annualLowW.min, 6667);
  assert.equal(annualLowW.max, 10000);

  const monthlyWan = parseSalaryRange({
    ...job,
    title: '架构师',
    excerpt: '薪资：1.5万-2.5万',
    body: '月薪1.5万-2.5万',
  });
  assert.ok(monthlyWan);
  assert.equal(monthlyWan.min, 15000);
  assert.equal(monthlyWan.max, 25000);

  const annualHighK = parseSalaryRange({
    ...job,
    title: 'AI社区开发者运营经理',
    excerpt: '薪资：150K-300K',
    body: '薪资：150K-300K',
  });
  assert.ok(annualHighK);
  assert.equal(annualHighK.min, 12500);
  assert.equal(annualHighK.max, 25000);

  const explicitMonthlyHighK = parseSalaryRange({
    ...job,
    title: '首席科学家',
    excerpt: '薪资：100K-150K/月',
    body: '薪资：100K-150K/月',
  });
  assert.ok(explicitMonthlyHighK);
  assert.equal(explicitMonthlyHighK.min, 100000);
  assert.equal(explicitMonthlyHighK.max, 150000);

  const healedFacts = parseSalaryRange({
    ...job,
    title: '高级顾问',
    excerpt: '薪资：15W-30W',
    listing_facts: { salary: { min: 150000, max: 300000 } } as unknown as Job['listing_facts'],
  });
  assert.ok(healedFacts);
  assert.equal(healedFacts.min, 12500);
  assert.equal(healedFacts.max, 25000);

  const hkBranchJob: Job = {
    ...job,
    id: 'hk-branch',
    company: '广发银行香港分行',
    title: '财富管理部副总经理',
    cities: [],
    domestic_status: 'domestic',
  };
  const testPlaceholderJob: Job = {
    ...job,
    id: 'taiping-test',
    source_id: 'taiping-social',
    company: '测试专业公司（仅供测试使用）',
    title: '测试岗位（仅供测试使用）',
    cities: ['济南'],
  };
  assert.equal(filterJobs([hkBranchJob, testPlaceholderJob], { ...defaultFilters, city: '全部城市', locationScope: 'unknown' }, {}, null, now).length, 0);

  const eduPool: Job[] = [
    { ...job, id: 'edu-zhuanke', education: '专科生毕业', cities: ['济南'] },
    { ...job, id: 'edu-buxian', education: '学历不限', cities: ['济南'] },
    { ...job, id: 'edu-benke-up', education: '本科及以上', cities: ['济南'] },
    { ...job, id: 'edu-shuoshi', education: '硕士研究生', cities: ['济南'] },
    { ...job, id: 'edu-boshi', education: '博士研究生', cities: ['济南'] },
  ];
  const dazhuanIds = filterJobs(eduPool, { ...defaultFilters, education: '大专' }, {}, null, now).map((j) => j.id);
  assert.deepEqual(dazhuanIds, ['edu-buxian', 'edu-zhuanke']);

  const masterIds = filterJobs(eduPool, { ...defaultFilters, education: '硕士' }, {}, null, now).map((j) => j.id);
  assert.deepEqual(masterIds, ['edu-benke-up', 'edu-buxian', 'edu-shuoshi']);
});

void test('effectiveJobSectors heals prose-polluted bank tags on insurers/corporates while preserving real banks', () => {
  const chinaLifeClaims: Job = {
    ...job,
    id: 'chinalife-claims',
    source_id: 'chinalife-social',
    company: '寿险山东济南分公司',
    title: '寿险山东济南分公司 · 理赔支持岗',
    kind: '具体岗位',
    sectors: ['银行'],
  };
  const chinaLifeGroup: Job = {
    ...job,
    id: 'chinalife-group',
    source_id: 'wondercv',
    company: '中国人寿集团',
    title: '中国人寿集团',
    sectors: ['银行', '国企'],
  };
  const cgbBank: Job = {
    ...job,
    id: 'cgb-jinan',
    source_id: 'sdu',
    company: '广发银行股份有限公司济南分行',
    title: '广发银行济南分行2027校园招聘',
    sectors: ['银行'],
  };
  const cgbUnderChinaLife: Job = {
    ...job,
    id: 'cgb-chinalife',
    source_id: 'chinalife-social',
    company: '广发银行广州分行',
    title: '广发银行广州分行 · 分行法律与合规部总经理',
    kind: '具体岗位',
    sectors: ['银行', '保险'],
  };
  const pollutedTech: Job = {
    ...job,
    id: 'polluted-tech',
    source_id: 'sdu',
    company: '某数字科技有限公司',
    title: '某数字科技有限公司招聘',
    sectors: ['银行', '公务员'],
  };

  assert.deepEqual(effectiveJobSectors(chinaLifeClaims), ['保险']);
  assert.deepEqual(effectiveJobSectors(chinaLifeGroup), ['保险', '国企']);
  assert.deepEqual(effectiveJobSectors(cgbBank), ['银行']);
  assert.deepEqual(effectiveJobSectors(cgbUnderChinaLife), ['银行']);
  assert.deepEqual(effectiveJobSectors(pollutedTech), ['企业 / 其他']);

  const pool = [chinaLifeClaims, chinaLifeGroup, cgbBank, cgbUnderChinaLife, pollutedTech];
  assert.deepEqual(
    filterJobs(pool, { ...defaultFilters, sector: '银行' }, {}, null).map((j) => j.id).sort(),
    ['cgb-chinalife', 'cgb-jinan'],
  );
  assert.deepEqual(
    filterJobs(pool, { ...defaultFilters, sector: '保险' }, {}, null).map((j) => j.id).sort(),
    ['chinalife-claims', 'chinalife-group'],
  );
});

void test('parseSalaryRange converts mixed-unit salary ranges accurately and rejects inverted ranges', () => {
  for (const titleSuffix of ['8k-1.2万/月', '8k–1.2万/月', '8k-1.2万', '8000元-1.2万/月']) {
    const parsed = parseSalaryRange({ ...job, title: `管培生 ${titleSuffix}`, excerpt: '' });
    assert.ok(parsed, `expected ${titleSuffix} to parse`);
    assert.equal(parsed.min, 8000, `min for ${titleSuffix}`);
    assert.equal(parsed.max, 12000, `max for ${titleSuffix}`);
  }

  for (const excerptSalary of ['8k-1.2万/月', '8k–1.2万/月', '8000元-1.2万/月']) {
    const parsed = parseSalaryRange({ ...job, title: '销售代表', excerpt: `薪资待遇：${excerptSalary}，五险一金` });
    assert.ok(parsed, `expected excerpt ${excerptSalary} to parse`);
    assert.equal(parsed.min, 8000);
    assert.equal(parsed.max, 12000);
  }

  const healedMixedFacts = parseSalaryRange({
    ...job,
    title: '理赔支持岗 8k-1.2万/月',
    listing_facts: { version: 1, salary: { min: 80000, max: 12000, raw: '8k-1.2万/月' } },
  });
  assert.deepEqual(healedMixedFacts, { min: 8000, max: 12000, raw: '8k-1.2万/月' });

  assert.equal(parseSalaryRange({ ...job, title: '异常薪资 15k-8k/月', excerpt: '' }), null);
  assert.equal(parseSalaryRange({ ...job, title: '异常薪资', excerpt: '薪资待遇：1.5万-8k/月' }), null);
  assert.equal(
    parseSalaryRange({
      ...job,
      title: '异常快照',
      listing_facts: { version: 1, salary: { min: 15000, max: 8000, raw: '15k-8k/月' } },
    }),
    null,
  );
});

void test('cardJobTitle and formatCompanyDisplay clean -剩余岗位 and prevent generic <=4-char stripped titles', () => {
  assert.equal(formatCompanyDisplay('齐鲁制药有限公司-剩余岗位', '招聘', '').displayCompany, '齐鲁制药有限公司');
  assert.equal(
    cardJobTitle('某集团秋招招聘', '某集团', '某集团', {
      sample_positions: ['硬件工程师'],
      graduation_years: ['2027'],
      types: ['校招'],
      kind: '招聘公告',
    }),
    '2027届秋招招聘 · 硬件工程师',
  );
  assert.equal(
    cardJobTitle('某集团秋招', '某集团', '某集团', {
      graduation_years: ['2027'],
      types: ['校招'],
      kind: '招聘公告',
    }),
    '2027届秋招招聘简章',
  );
  assert.equal(
    cardJobTitle('某集团招聘', '某集团', '某集团', {
      graduation_years: ['2027'],
      types: ['校招'],
      kind: '招聘公告',
    }),
    '2027届校园招聘简章',
  );
  // Real short specific role name must stay intact
  assert.equal(cardJobTitle('某集团 · 出纳', '某集团', '某集团', { kind: '具体岗位' }), '出纳');
});

void test('isDomestic excludes empty-city pure overseas branches while keeping domestic empty-city notices', () => {
  assert.equal(
    isDomestic({
      ...job,
      company: '中铁建秘鲁子公司',
      title: '海外财务专员',
      cities: [],
      location_evidence: [],
      domestic_status: 'unknown',
    }),
    false,
  );
  assert.equal(
    isDomestic({
      ...job,
      company: '某集团香港子公司',
      title: '客户经理',
      cities: [],
      location_evidence: [],
      domestic_status: 'unknown',
    }),
    false,
  );
  assert.equal(
    isDomestic({
      ...job,
      company: '中国中铁股份有限公司',
      title: '2027届全国校园招聘',
      cities: [],
      location_evidence: ['全国多地'],
      domestic_status: 'domestic',
    }),
    true,
  );
});

void test('sector filter 银行 matches 银行 / 金融 and date-only deadline uses China end-of-day across views', () => {
  const bankFinance: Job = {
    ...job,
    id: 'bf-1',
    company: '示例财务有限公司',
    title: '金融风控岗',
    sectors: ['银行 / 金融'],
    deadline: '2026-09-14',
  };
  const nowMorning = Date.parse('2026-09-14T10:00:00+08:00');
  const nowAfterMidnight = Date.parse('2026-09-15T00:05:00+08:00');

  assert.deepEqual(
    filterJobs([bankFinance], { ...defaultFilters, sector: '银行' }, {}, null, nowMorning).map((j) => j.id),
    ['bf-1'],
  );

  // On 2026-09-14 10:00+08:00, date-only deadline '2026-09-14' is NOT expired yet (expires 23:59:59.999+08:00)
  assert.equal(getLifecycleStage(bankFinance, nowMorning).stage, 'expiring_soon');
  const todayTimeline = generateJobTimeline(bankFinance, nowMorning).find((e) => e.date === '当前状态');
  assert.ok(todayTimeline?.detail.includes('截止'));
  assert.ok(!todayTimeline?.detail.includes('已截止'));

  const urgentOnDay = filterJobs([bankFinance], { ...defaultFilters, view: 'urgent' }, {}, null, nowMorning);
  assert.deepEqual(urgentOnDay.map((j) => j.id), ['bf-1']);
  const countsOnDay = computePersonalCounts([bankFinance], { 'bf-1': { saved: true } }, nowMorning);
  assert.equal(countsOnDay.dueSoon, 1);

  // After midnight China time on 2026-09-15, it becomes expired everywhere
  assert.equal(getLifecycleStage(bankFinance, nowAfterMidnight).stage, 'expired');
  const countsNextDay = computePersonalCounts([bankFinance], { 'bf-1': { saved: true } }, nowAfterMidnight);
  assert.equal(countsNextDay.dueSoon, 0);
});

void test('mergeDuplicateOpportunities preserves distinct official direct postings and isolates same-name departments across brands', () => {
  const roleA: Job = {
    ...job,
    id: 'gotion-na-1',
    source_id: 'gotion-social',
    company: '电芯研发部',
    title: '钠离子电池研发工程师',
    kind: '具体岗位',
    types: ['社招'],
    cities: ['合肥'],
    education: '硕士研究生',
    excerpt: '薪资：10K-25K\n工作经验：1年\n岗位职责：负责钠离子电芯正负极材料开发',
    position_signature: 'sig-na-1',
  };
  const roleB: Job = {
    ...roleA,
    id: 'gotion-na-2',
    company: '化学体系部',
    excerpt: '薪资：12K-24K\n工作经验：2年\n岗位职责：负责钠离子电池化学体系设计',
    position_signature: 'sig-na-2',
  };
  const roleDup: Job = { ...roleA, id: 'gotion-na-dup', company: '电芯研发二部' };
  const mergedWithSig = mergeDuplicateOpportunities([roleA, roleB, roleDup]);
  assert.deepEqual(mergedWithSig.map((j) => j.id), ['gotion-na-1', 'gotion-na-2']);

  // Fallback without precomputed position_signature (matching jobs.json without body) still preserves distinct roles
  const { position_signature: _a, body: _ba, ...rawA } = roleA;
  const { position_signature: _b, body: _bb, ...rawB } = roleB;
  assert.equal(mergeDuplicateOpportunities([rawA as Job, rawB as Job]).length, 2);

  // Different brands sharing internal unit name "南京公司" never merge
  const cmhkNj: Job = { ...roleA, id: 'cmhk-nj', source_id: 'cmhk-social', company: '南京公司', title: '操作工', cities: ['南京'], position_signature: 'same' };
  const gotionNj: Job = { ...roleA, id: 'gotion-nj', source_id: 'gotion-social', company: '南京公司', title: '操作工', cities: ['南京'], position_signature: 'same' };
  assert.equal(mergeDuplicateOpportunities([cmhkNj, gotionNj]).length, 2);
});

void test('isDomestic excludes explicit overseas country location_evidence while preserving domestic provinces and road names', () => {
  for (const loc of ['工作地点：越南', '工作地点：泰国', '工作地点：德国·下萨克森州', '工作地点：印度尼西亚', '工作地点：香港特别行政区']) {
    assert.equal(
      isDomestic({ ...job, cities: [], location_evidence: [loc], domestic_status: 'unknown' }),
      false,
      `${loc} should be classified as non-domestic`,
    );
  }
  for (const loc of ['工作地点：内蒙古自治区', '工作地点：海南省·昌江黎族自治县', '工作地点：青岛市市南区香港中路']) {
    assert.equal(
      isDomestic({ ...job, cities: [], location_evidence: [loc], domestic_status: 'unknown' }),
      true,
      `${loc} must stay domestic`,
    );
  }
  assert.equal(
    isDomestic({ ...job, cities: ['北京'], location_evidence: ['工作地点：北京、越南'], domestic_status: 'mixed' }),
    true,
  );
});

void test('unified salary parsing suppresses ATS codes and suspect low-monthly units while unlocking annual and SDEI salaries', () => {
  // ATS codes at end of title must never be parsed as salaries
  for (const title of ['数据库应用开发工程师-G23-016', '体验设计工程师B23-23', '可靠性工程师（上海）-G21-012']) {
    assert.equal(extractSalary({ ...job, title, excerpt: '' }).salary, null, title);
    assert.equal(parseSalaryRange({ ...job, title, excerpt: '' }), null, title);
  }
  // Suspect low monthly unit ("8-10 元/月") hides card badge, excludes monthly filter, keeps suspectRaw for drawer
  const suspect = { ...job, title: '（2027校招）PLC工程师', excerpt: '薪资：8-10 元/月\n岗位职责：负责PLC编程' };
  assert.deepEqual(extractSalary(suspect), { cleanTitle: '（2027校招）PLC工程师', salary: null, suspectRaw: '8-10元/月' });
  assert.equal(parseSalaryRange(suspect), null);
  // Daily/hourly pay displays cleanly and stays out of monthly filter
  const daily = { ...job, title: '青少助教', excerpt: '薪资：100 元/天\n岗位职责：助教' };
  assert.deepEqual(extractSalary(daily), { cleanTitle: '青少助教', salary: '100元/天' });
  assert.equal(parseSalaryRange(daily), null);
  // Annual salary with prefix ("年薪14.4万-18万") aligns display and /12 monthly filter
  const haier = { ...job, title: 'AIDC销售经理', excerpt: '薪资：年薪14.4万-18万' };
  assert.deepEqual(extractSalary(haier), { cleanTitle: 'AIDC销售经理', salary: '年薪14.4万-18万' });
  assert.deepEqual(parseSalaryRange(haier), { min: 12000, max: 15000, raw: '14.4万-18万' });
  // SDEI multi-line 薪资状况 unlocks both display and monthly filter
  const sdei = { ...job, title: '单证员', excerpt: '薪资状况：\n6000-9000*14\n工作地点：济南' };
  assert.deepEqual(extractSalary(sdei), { cleanTitle: '单证员', salary: '6000-9000*14' });
  assert.deepEqual(parseSalaryRange(sdei), { min: 6000, max: 9000, raw: '6000-9000' });
});

void test('browsing preserves monthly pay exactly once and excludes implausible source units', () => {
  for (const [text, min] of [['年薪120万', 100000], ['80W-150W 元/年', 66667], ['6-8万/月', 60000], ['2000-2499元/月', 2000]] as const) {
    const source = { ...job, title: '技术岗位', excerpt: '薪资：' + text };
    const [projected] = projectBrowsingJobs([source]).jobs;
    assert.equal(parseSalaryRange(projected)?.min, min, text);
    assert.deepEqual(parseSalaryRange(projected), parseSalaryRange(source));
  }
  for (const text of ['9000-13000k', '6000-9000K', '1W-10000W 元/年']) {
    const source = { ...job, title: '技术岗位', excerpt: '薪资：' + text };
    assert.equal(parseSalaryRange(source), null);
    assert.equal(extractSalary(source).suspectRaw, text);
  }
});

void test('major extraction and tiering preserve unlimited+preference openness and reject skill prose', () => {
  assert.deepEqual(extractProseMajorsFromText('任职要求：熟练使用软件，熟悉办公软件操作。'), []);
  assert.deepEqual(extractProseMajorsFromText('任职要求：专业技能扎实，具备良好沟通能力。'), []);
  assert.deepEqual(extractProseMajorsFromText('任职要求：本科及以上学历，专业不限，理工科背景优先。'), ['专业不限']);
  assert.deepEqual(extractProseMajorsFromText('专业要求：计算机、电子信息类、数学相关专业。'), ['计算机', '电子信息类', '数学']);
  const openWithPref: Job = {
    ...job,
    title: '海外项目实施经理',
    majors: ['专业不限'],
    excerpt: '专业不限，理工科背景优先',
  };
  const hanProfile = resolveJobMajorProfile('汉语言');
  assert.equal(classifyJobMajorTier(openWithPref, '汉语言'), 'unlimited');
  assert.ok(hanProfile.active);
});

void test('dedup collapses campaign-suffix accounting firm reposts and drops false SOE sector on partnerships', () => {
  const older: Job = {
    ...job,
    id: 'tj-old',
    source_id: 'offerjack',
    source_name: 'Jacky学长校招',
    source_url: 'https://www.offerjack.cn/1',
    company: '天健-研后专场',
    title: '天健-研后专场 · 秋招补录招聘',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2027'],
    sectors: ['国企'],
    published_at: '2026-12-22',
    application_url: null,
  };
  const newer: Job = {
    ...job,
    id: 'tj-new',
    source_id: 'offerjack',
    source_name: 'Jacky学长校招',
    source_url: 'https://www.offerjack.cn/2',
    company: '天健会计师事务所',
    title: '天健会计师事务所 · 秋招补录招聘',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2027'],
    sectors: ['国企'],
    published_at: '2026-12-27',
    application_url: 'https://zhaopin.pccpa.cn/hr/recruit/school',
  };
  const merged = mergeDuplicateOpportunities([older, newer]);
  assert.equal(merged.length, 1);
  assert.equal(merged[0].company, '天健会计师事务所');
  assert.equal(merged[0].application_url, 'https://zhaopin.pccpa.cn/hr/recruit/school');
  assert.deepEqual(effectiveJobSectors(merged[0]), ['企业 / 其他']);
});
