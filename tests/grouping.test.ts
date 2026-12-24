import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  buildGroupNavigationIds,
  buildGroupRoleItems,
  groupJobs,
  resolveGroupedPageForJob,
} from '../lib/grouping.ts';
import {
  defaultFilters,
  employerGroupName,
  filterJobs,
  normalizeCompanyName,
} from '../lib/jobs.ts';
import type { Job } from '../lib/jobs.ts';

const base = { id: 'a', company: '某银行济南分行', title: '某银行2027届校园招聘', types: ['校招'],
  graduation_years: ['2027'], published_at: '2026-09-10', cities: ['济南'], location_evidence: ['工作地点：济南'],
  sectors: [], directions: [], education: '', deadline: null, domestic_status: 'domestic',
} as unknown as Job;

void test('grouping retains all records, URLs and newest-first group order', () => {
  const jobs = [base, { ...base, id: 'b', company: '另一企业' }, { ...base, id: 'c', source_url: 'https://example.com/apply', published_at: '2026-09-09' }];
  const groups = groupJobs(jobs);
  assert.deepEqual(groups.map((g) => g.jobs.map((j) => j.id)), [['a', 'c'], ['b']]);
  assert.equal(groups[0].jobs[1].source_url, 'https://example.com/apply');
  assert.equal(groupJobs(jobs, false).length, 3);
  assert.equal(jobs.length, 3);
});
void test('branches, cohorts, explicit phases and uncertain identities remain separate', () => {
  const jobs = [base, { ...base, id: 'b', company: '某银行青岛分行' }, { ...base, id: 'c', title: '2026届校园招聘' },
    { ...base, id: 'd', title: '2027届秋招' }, { ...base, id: 'e', company: '' },
    { ...base, id: 'f', title: '校园招聘', graduation_years: [] }, { ...base, id: 'g', types: ['社招'] }];
  assert.equal(groupJobs(jobs).length, jobs.length);
});
void test('city and personal filtering happens before grouping, so other records cannot leak in', () => {
  const jobs = [base, { ...base, id: 'b', cities: ['青岛'], location_evidence: ['工作地点：青岛'] }, { ...base, id: 'c' }];
  const filtered = filterJobs(jobs, defaultFilters, { c: { hidden: true } }, null);
  assert.deepEqual(groupJobs(filtered).flatMap((g) => g.jobs.map((j) => j.id)), ['a']);
});

void test('official departments can share a brand group without losing records or merging legal branches', () => {
  const jobs = [
    { ...base, id: 'sales', source_id: 'hisense-campus', company: '全球营销中心-中国区' },
    { ...base, id: 'research', source_id: 'hisense-campus', company: '研发中心' },
    { ...base, id: 'legal', source_id: 'hisense-campus', company: '海信视像科技股份有限公司' },
    { ...base, id: 'unknown', source_id: 'other', company: '研发中心' },
  ];
  const before = JSON.stringify(jobs);
  const groups = groupJobs(jobs);
  assert.deepEqual(groups.map((g) => g.jobs.map((j) => j.id)), [['sales', 'research'], ['legal'], ['unknown']]);
  assert.equal(groups[0].company, '海信集团');
  assert.equal(JSON.stringify(jobs), before);
  assert.equal(groupJobs(jobs, false).length, jobs.length);
});

void test('legal suffix variants normalize into one group and empty-company branded records fallback to brand', () => {
  const jobs = [
    { ...base, id: 'ql1', company: '齐鲁制药', title: '齐鲁制药2027届校园招聘' },
    { ...base, id: 'ql2', company: '齐鲁制药有限公司', title: '齐鲁制药有限公司2027届校园招聘' },
    { ...base, id: 'ql3', company: '齐鲁制药集团有限公司', title: '齐鲁制药集团有限公司2027届校园招聘' },
    { ...base, id: 'hs-empty', source_id: 'hisense-campus', company: '', title: '2027届算法工程师' },
    { ...base, id: 'hs-dept', source_id: 'hisense-campus', company: '产品中心', title: '2027届产品经理(J99881)' },
  ] as Job[];
  assert.equal(employerGroupName(jobs[3]), '海信集团');
  assert.equal(employerGroupName(jobs[4]), '海信集团');
  const groups = groupJobs(jobs);
  assert.deepEqual(groups.map((g) => g.jobs.map((j) => j.id)), [
    ['ql1', 'ql2', 'ql3'],
    ['hs-empty', 'hs-dept'],
  ]);

  const roleItems = buildGroupRoleItems([
    jobs[4],
    {
      ...base,
      id: 'brochure',
      company: '齐鲁制药',
      title: '齐鲁制药2027届校园招聘简章',
      positions: [
        { position_name: '制剂研发工程师', majors: [], raw_majors: '', cities: ['济南'], education: '硕士', headcount: 5 },
        { position_name: '质量分析研究员', majors: [], raw_majors: '', cities: ['济南'], education: '本科', headcount: 8 },
        { position_name: '注册专员', majors: [], raw_majors: '', cities: ['济南'], education: '本科', headcount: 3 },
      ],
    } as unknown as Job,
  ]);
  assert.equal(roleItems[0].cleanRole, '2027届产品经理');
  assert.equal(roleItems[1].cleanRole, '制剂研发工程师 / 质量分析研究员 等3岗');
  assert.ok(roleItems[1].searchText.includes('注册专员'));
});

void test('groupJobs folds nested multi-cohort sets within the same company and phase while keeping disjoint or unstated cohorts separate', () => {
  const ann = {
    ...base,
    id: 'gl-ann',
    company: '山东冠龙医疗用品有限公司',
    title: '山东冠龙医疗用品有限公司（冠龙医疗集团）2026/2027届校园招聘公告',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: ['2025', '2026', '2027'],
    published_at: '2026-11-25',
  } as unknown as Job;
  const pos = {
    ...base,
    id: 'gl-pos',
    company: '山东冠龙医疗用品有限公司',
    title: '山东冠龙医疗用品有限公司 · 销售助理',
    kind: '具体岗位',
    types: ['校招'],
    graduation_years: ['2026', '2027'],
    published_at: '2026-11-20',
  } as unknown as Job;
  const unstated = {
    ...base,
    id: 'gl-unstated',
    company: '山东冠龙医疗用品有限公司',
    title: '山东冠龙医疗用品有限公司招聘公告',
    kind: '招聘公告',
    types: ['校招'],
    graduation_years: [],
    published_at: '2026-11-18',
  } as unknown as Job;

  // Order-independent subset folding: [ann, pos] and [pos, ann] both fold into one group.
  const forward = groupJobs([ann, pos, unstated]);
  assert.deepEqual(forward.map((g) => g.jobs.map((j) => j.id)), [['gl-ann', 'gl-pos'], ['gl-unstated']]);
  assert.equal(forward[0].label, '2025 / 2026 / 2027 届 · 校招');
  assert.equal(forward[1].label, '届别未明确 · 校招');

  const reversed = groupJobs([pos, ann]);
  assert.deepEqual(reversed.map((g) => g.jobs.map((j) => j.id)), [['gl-pos', 'gl-ann']]);
  assert.equal(reversed[0].label, '2025 / 2026 / 2027 届 · 校招');

  // Disjoint cohorts (pure 2026届 vs pure 2027届) stay separate.
  const disjoint = groupJobs([
    { ...base, id: 'd-26', company: '示例企业', title: '示例企业2026届校园招聘', graduation_years: ['2026'] },
    { ...base, id: 'd-27', company: '示例企业', title: '示例企业2027届校园招聘', graduation_years: ['2027'] },
  ]);
  assert.equal(disjoint.length, 2);

  // Ambiguous subset covered by two different maximal supersets does not arbitrarily pick one.
  const ambiguous = groupJobs([
    { ...base, id: 'a-2526', company: '示例企业', title: '示例企业2025/2026届校园招聘', graduation_years: ['2025', '2026'] },
    { ...base, id: 'a-2627', company: '示例企业', title: '示例企业2026/2027届校园招聘', graduation_years: ['2026', '2027'] },
    { ...base, id: 'a-26', company: '示例企业', title: '示例企业2026届销售专员', graduation_years: ['2026'] },
  ]);
  assert.equal(ambiguous.length, 3);
});

void test('normalizeCompanyName strips multi-layer legal suffixes and -剩余岗位 while preserving branches and subsidiaries', () => {
  assert.equal(normalizeCompanyName('某科技集团有限责任公司'), '某科技');
  assert.equal(
    normalizeCompanyName('中国农业银行股份有限公司山东省分行'),
    normalizeCompanyName('中国农业银行山东省分行'),
  );
  assert.notEqual(
    normalizeCompanyName('中国农业银行济南分行'),
    normalizeCompanyName('中国农业银行青岛分行'),
  );
  assert.equal(normalizeCompanyName('浪潮集团-剩余岗位'), '浪潮');

  // Hisense internal operating companies fold under 海信集团, while 海信视像 stays separate
  const hisenseJobs = [
    { ...base, id: 'hs-intl', source_id: 'hisense-campus', company: '海信国际营销公司', title: '海外市场专员' },
    { ...base, id: 'hs-kitchen', source_id: 'hisense-campus', company: '海信厨卫公司', title: '结构工程师' },
    { ...base, id: 'hs-visual', source_id: 'hisense-campus', company: '海信视像科技股份有限公司', title: '嵌入式开发' },
  ] as Job[];
  const groups = groupJobs(hisenseJobs);
  assert.deepEqual(
    groups.map((g) => g.jobs.map((j) => j.id)),
    [['hs-intl', 'hs-kitchen'], ['hs-visual']],
  );
  assert.equal(groups[0].company, '海信集团');
});

void test('buildGroupRoleItems exposes salaryShort, isBrochure, and truncates long brochure sub-roles to <= 22 chars', () => {
  const longRole = '超长复合型人工智能大模型算法研发与系统架构优化高级工程师方向';
  const items = buildGroupRoleItems([
    {
      ...base,
      id: 'role-sal',
      kind: '具体岗位',
      title: '后端开发工程师 15k-25k',
      excerpt: '薪资：15k-25k',
    } as unknown as Job,
    {
      ...base,
      id: 'role-brochure',
      company: '示例企业',
      kind: '招聘公告',
      title: '示例企业2027届校园招聘简章',
      positions: [
        { position_name: longRole, majors: [], raw_majors: '', cities: ['济南'], education: '硕士' },
      ],
    } as unknown as Job,
  ]);
  assert.equal(items[0].isBrochure, false);
  assert.ok(items[0].salaryShort.includes('15'));
  assert.equal(items[1].isBrochure, true);
  assert.ok(Array.from(items[1].cleanRole).length <= 22);
  assert.ok(items[1].cleanRole.endsWith('…'));
});

void test('buildGroupNavigationIds and resolveGroupedPageForJob keep navigation and pagination aligned with groups', () => {
  const groups = groupJobs([
    { ...base, id: 'g1-a', company: '企业甲', title: '岗位A' },
    { ...base, id: 'g1-b', company: '企业甲', title: '岗位B' },
    { ...base, id: 'g2-a', company: '企业乙', title: '岗位C' },
    { ...base, id: 'g3-a', company: '企业丙', title: '岗位D' },
  ]);
  assert.deepEqual(buildGroupNavigationIds(groups), ['g1-a', 'g2-a', 'g3-a']);
  assert.deepEqual(buildGroupNavigationIds(groups, 'g1-b'), ['g1-b', 'g2-a', 'g3-a']);
  assert.equal(resolveGroupedPageForJob(groups, 'g1-b', 2), 1);
  assert.equal(resolveGroupedPageForJob(groups, 'g2-a', 2), 1);
  assert.equal(resolveGroupedPageForJob(groups, 'g3-a', 2), 2);
  assert.equal(resolveGroupedPageForJob(groups, 'missing', 2), null);
});

void test('same-name internal units from different official brands stay separate and display with brand prefix', async () => {
  const { formatCompanyDisplay } = await import('../lib/jobs.ts');
  const jobs: Job[] = [
    { ...base, id: 'cmhk-1', source_id: 'cmhk-social', company: '南京公司', title: '成本管理岗', kind: '具体岗位', types: ['社招'], graduation_years: [] },
    { ...base, id: 'cmhk-2', source_id: 'cmhk-social', company: '南京公司', title: '产业管理岗', kind: '具体岗位', types: ['社招'], graduation_years: [] },
    { ...base, id: 'gotion-1', source_id: 'gotion-social', company: '南京公司', title: '操作工', kind: '具体岗位', types: ['社招'], graduation_years: [] },
    { ...base, id: 'boe-1', source_id: 'boe-social', company: '北京医院项目', title: '临床医生', kind: '具体岗位', types: ['社招'], graduation_years: [] },
    { ...base, id: 'boe-2', source_id: 'boe-social', company: 'B11', title: '工艺工程师', kind: '具体岗位', types: ['社招'], graduation_years: [] },
    { ...base, id: 'ifly-1', source_id: 'iflytek-social', company: '销委会', title: '大客户经理', kind: '具体岗位', types: ['社招'], graduation_years: [] },
    { ...base, id: 'ifly-2', source_id: 'iflytek-social', company: 'CBG', title: '产品经理', kind: '具体岗位', types: ['社招'], graduation_years: [] },
    { ...base, id: 'cnnc-legal', source_id: 'cnnc-campus', company: '中核四川环保工程有限责任公司', title: '环保工程师', kind: '具体岗位', types: ['校招'], graduation_years: ['2027'] },
  ];
  assert.equal(formatCompanyDisplay('南京公司', '成本管理岗', 'cmhk-social').displayCompany, '招商局集团 · 南京公司');
  assert.equal(formatCompanyDisplay('南京公司', '操作工', 'gotion-social').displayCompany, '国轩高科 · 南京公司');
  assert.equal(formatCompanyDisplay('北京医院项目', '临床医生', 'boe-social').displayCompany, '京东方 · 北京医院项目');
  assert.equal(formatCompanyDisplay('B11', '工艺工程师', 'boe-social').displayCompany, '京东方 · B11');
  assert.equal(formatCompanyDisplay('销委会', '大客户经理', 'iflytek-social').displayCompany, '科大讯飞 · 销委会');
  assert.equal(formatCompanyDisplay('CBG', '产品经理', 'iflytek-social').displayCompany, '科大讯飞 · CBG');
  assert.equal(formatCompanyDisplay('中核四川环保工程有限责任公司', '环保工程师', 'cnnc-campus').displayCompany, '中核四川环保工程有限责任公司');

  const groups = groupJobs(jobs);
  assert.deepEqual(
    groups.map((g) => [g.company, g.jobs.map((j) => j.id)]),
    [
      ['招商局集团', ['cmhk-1', 'cmhk-2']],
      ['国轩高科', ['gotion-1']],
      ['京东方', ['boe-1', 'boe-2']],
      ['科大讯飞', ['ifly-1', 'ifly-2']],
      ['中核四川环保工程有限责任公司', ['cnnc-legal']],
    ],
  );
});
