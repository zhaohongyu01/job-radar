import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  defaultFilters,
  effectiveJobSectors,
  filterJobs,
  UNKNOWN_SECTOR,
} from '../lib/jobs.ts';
import type { Job } from '../lib/jobs.ts';
import { projectBrowsingJobs } from '../lib/browse-index.ts';
import { getSearchSuggestion } from '../lib/search-suggestions.ts';

function makeJob(overrides: Partial<Job>): Job {
  return {
    id: '0123456789abcdef0001',
    source_id: 'sdu-campus',
    source_name: '山东大学就业网',
    title: '财务专员',
    company: '示例科技有限公司',
    kind: '具体岗位',
    types: ['校招'],
    graduation_years: ['2027'],
    sectors: [UNKNOWN_SECTOR],
    directions: ['财务 / 经济'],
    cities: ['济南'],
    location_evidence: ['济南'],
    education: '本科及以上',
    deadline: null,
    deadline_precision: null,
    application_url: 'https://example.com/apply',
    excerpt: '',
    first_seen_at: '2026-12-20T00:00:00.000Z',
    updated_at: '2026-12-20T00:00:00.000Z',
    last_verified_at: '2026-12-20T00:00:00.000Z',
    revision: 1,
    published_at: '2026-12-20',
    ...overrides,
  } as Job;
}

void test('includeUnstatedSalary preserves negotiable/SOE jobs while excluding explicitly low salaries', () => {
  const highSal = makeJob({ id: '0123456789abcdef0001', title: '财务管培生 12K-18K/月' });
  const lowSal = makeJob({ id: '0123456789abcdef0002', title: '出纳 4000-5000元/月' });
  const negotiableSoe = makeJob({
    id: '0123456789abcdef0003',
    company: '中国建筑第八工程局有限公司',
    title: '财务管理岗（薪资面议）',
    sectors: ['国企'],
  });

  const strict = filterJobs(
    [highSal, lowSal, negotiableSoe],
    { ...defaultFilters, salary: '10K以上', includeUnstatedSalary: false },
    {},
    null,
  );
  assert.deepEqual(
    strict.map((j) => j.id),
    [highSal.id],
  );

  const inclusive = filterJobs(
    [highSal, lowSal, negotiableSoe],
    { ...defaultFilters, salary: '10K以上', includeUnstatedSalary: true },
    {},
    null,
  );
  assert.deepEqual(
    inclusive.map((j) => j.id).sort(),
    [highSal.id, negotiableSoe.id].sort(),
  );
});

void test('effectiveJobSectors recovers high-confidence SOE, bank, insurer, and institution labels from empty or unknown sectors', () => {
  const cases: [Partial<Job>, string[]][] = [
    [
      { company: '中国建筑第八工程局有限公司', title: '2027届校招', sectors: [] },
      ['国企'],
    ],
    [
      { company: '山东黄金集团有限公司', title: '招聘简章', sectors: [UNKNOWN_SECTOR] },
      ['国企'],
    ],
    [
      { company: '盐城市城市资产投资集团有限公司', title: '校招宣讲', sectors: [] },
      ['国企'],
    ],
    [
      { company: '上海银行股份有限公司', title: '管培生招聘', sectors: [UNKNOWN_SECTOR] },
      ['银行'],
    ],
    [
      { company: '中国人民财产保险股份有限公司山东省分公司', title: '校招', sectors: [] },
      ['保险'],
    ],
    [
      { company: '首都医科大学宣武医院', title: '2027年校园招聘', sectors: [UNKNOWN_SECTOR] },
      ['事业单位'],
    ],
    [
      { company: '中国科学院计算技术研究所', title: '科研岗位', sectors: [] },
      ['事业单位'],
    ],
    [
      { company: '桓台县中医院', title: '2027年招聘', sectors: [UNKNOWN_SECTOR] },
      ['事业单位'],
    ],
    // Private specialty clinic must NOT be misclassified as 事业单位
    [
      { company: '烟台莱山口腔医院', title: '前台接待', sectors: [UNKNOWN_SECTOR] },
      [UNKNOWN_SECTOR],
    ],
    // Corporate research institute must NOT be misclassified as 事业单位
    [
      { company: '某某数字技术研究院有限公司', title: '研发工程师', sectors: [UNKNOWN_SECTOR] },
      [UNKNOWN_SECTOR],
    ],
    // Existing explicit sector must stay intact
    [
      { company: '招商银行股份有限公司', title: '金融科技岗', sectors: ['银行', '国企'] },
      ['银行', '国企'],
    ],
  ];

  for (const [override, expected] of cases) {
    assert.deepEqual(
      effectiveJobSectors(makeJob(override)),
      expected,
      `sector inference for ${override.company}`,
    );
  }
});

void test('projectBrowsingJobs applies effectiveJobSectors even when raw sectors is empty (e.g. campus talks)', () => {
  const talk = makeJob({
    id: '0123456789abcdef0010',
    kind: '宣讲会',
    company: '中国中铁十局集团有限公司',
    title: '中铁十局2027届校园宣讲会',
    sectors: [],
  });
  const {
    jobs: [projected],
  } = projectBrowsingJobs([talk]);
  assert.deepEqual(projected.sectors, ['国企']);
});

void test('getSearchSuggestion provides non-intrusive major pivot and synonym suggestions', () => {
  const finance = getSearchSuggestion('财务', '');
  assert.ok(finance);
  assert.equal(finance.majorAction?.major, '会计');
  assert.ok(finance.aliasQueries?.some((a) => a.query === '会计'));
  assert.ok(!finance.aliasQueries?.some((a) => a.query === '财务'));

  // Already filtered by 会计 -> omit redundant majorAction while keeping alias queries
  const financeWithMajor = getSearchSuggestion('财务', '会计');
  assert.ok(financeWithMajor);
  assert.equal(financeWithMajor.majorAction, undefined);
  assert.ok(financeWithMajor.aliasQueries && financeWithMajor.aliasQueries.length > 0);

  // Company abbreviation -> full-name alias queries
  const sgcc = getSearchSuggestion('国网', '');
  assert.ok(sgcc);
  assert.equal(sgcc.majorAction, undefined);
  assert.ok(sgcc.aliasQueries?.some((a) => a.query === '国家电网'));

  const big4 = getSearchSuggestion('四大', '');
  assert.ok(big4);
  assert.equal(big4.aliasQueries?.length, 4);

  // Multi-word or unrelated queries return null
  assert.equal(getSearchSuggestion('济南 财务', ''), null);
  assert.equal(getSearchSuggestion('某不知名小厂', ''), null);
});
