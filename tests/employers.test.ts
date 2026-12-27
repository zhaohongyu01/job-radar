import test from 'node:test';
import assert from 'node:assert/strict';
import { classifySectorBucket, directoryJobs, directoryJobText, prepareDirectoryJobs } from '../lib/directory-jobs.ts';
import { fixtureJob } from './fixtures/job.ts';
import { employerFromId, employerLabel, employerResearchLinks, resolveEmployer } from '../lib/employers.ts';
import { formatMonthlyK, summarizeEmployerHiringProfile } from '../lib/employer-catalog.ts';
import { commitEmployerPatch, EMPLOYER_PERSONAL_STORAGE, employerRecordConflicts,
  mergeEmployerRecords, readEmployerRecords, validateEmployerRecords } from '../lib/employer-personal.ts';
import { createBackup, PERSONAL_STORAGE, validateBackup, writeBackup } from '../lib/personal-backup.ts';
import type { EmployerRecord } from '../lib/employer-personal.ts';
import { matchReputation, currentReputationScore, summarizeReputation } from '../lib/reputation.ts';
import type { ReputationIndex } from '../lib/reputation.ts';

const entity = resolveEmployer(fixtureJob({ company: '示例科技有限公司' }))!;
await test('official insurance group reference preserves pre-existing branch identity and never guesses by name', () => {
  const job = fixtureJob({ company: '太平财险云南分公司', source_id: 'taiping-social' });
  const profile = resolveEmployer(job)!;
  assert.equal(profile.id, 'employer:v1:' + JSON.stringify(['name', '', job.company]));
  assert.equal(profile.name, job.company);
  assert.equal(profile.brand, '中国太平');
  assert.equal(resolveEmployer({ ...job, source_id: 'unverified-source' })?.brand, undefined);
  const now = Date.parse('2026-11-02T00:00:00Z');
  const index: ReputationIndex = { schema_version: 2, policy_version: 1, generated_at: new Date(now).toISOString(), entities: [{
    ...summarizeReputation([], now), id: 'nowcoder:4270', provider: 'nowcoder', name: '中国太平',
    legal_name: '中国太平保险集团有限责任公司', names: ['中国太平'], source_url: 'https://www.nowcoder.com/enterprise/4270/discussion',
    collected_at: new Date(now).toISOString(), status: 'partial', partial: true, file: 'entity-4270-00000000000000000000.json',
    score: 4.8, valid_until: new Date(now + 86400000).toISOString(),
  }] };
  const match = matchReputation(profile, index);
  assert.equal(match?.reference, true);
  assert.equal(currentReputationScore(match, now), null);
});
const earlier = '2026-10-28T00:00:00Z', later = '2026-10-29T00:00:00Z';
const record: EmployerRecord = { rating: 4, notes: '确认双休再投递', updated_at: later };
function memory() {
  const values = new Map<string, string>();
  return { values, getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value); }, removeItem: (key: string) => { values.delete(key); } };
}

await test('full employer names share across sources but preserve branch and company suffix identity', () => {
  const base = fixtureJob({ company: '示例科技有限公司' });
  const original = JSON.stringify(base);
  assert.equal(resolveEmployer(base)?.id, resolveEmployer({ ...base, source_id: 'other' })?.id);
  for (const company of ['示例科技股份有限公司', '示例科技有限公司济南分公司', '示例科技有限公司青岛分公司'])
    assert.notEqual(resolveEmployer({ ...base, company })?.id, entity.id);
  assert.equal(JSON.stringify(base), original);
  assert.deepEqual(employerFromId(entity.id), entity);
});

await test('abbreviations and conflicting identities remain scoped to the recruitment source', () => {
  for (const company of ['示例科技', '全球营销中心-中国区']) {
    const a = resolveEmployer(fixtureJob({ company, source_id: 'school-a' }))!;
    const b = resolveEmployer(fixtureJob({ company, source_id: 'school-b' }))!;
    assert.equal(a.scope, 'source'); assert.notEqual(a.id, b.id);
  }
  const conflicting = resolveEmployer(fixtureJob({ company: entity.name, company_conflict: true }))!;
  assert.equal(conflicting.scope, 'source'); assert.notEqual(conflicting.id, entity.id);
  for (const company of ['', '企业名称待核实', '招聘单位见原页面']) assert.equal(resolveEmployer(fixtureJob({ company })), null);
  for (const company of ['甲有限公司 & 乙有限公司', '甲有限公司、乙有限公司', '多家企业联合招聘'])
    assert.equal(resolveEmployer(fixtureJob({ company })), null);
});

await test('institutional legal entities (banks, firms, institutes, hospitals, universities) resolve to cross-source name scope', () => {
  for (const company of [
    '齐鲁银行',
    '立信会计师事务所（特殊普通合伙）',
    '山东德衡律师事务所',
    '山东省科学院',
    '中国水产科学研究院黄海水产研究所',
    '山东省立医院',
    '山东第一医科大学',
  ]) {
    const fromSchoolA = resolveEmployer(fixtureJob({ company, source_id: 'sdu-jobs' }))!;
    const fromSchoolB = resolveEmployer(fixtureJob({ company, source_id: 'ouc-jobs' }))!;
    assert.equal(fromSchoolA.scope, 'name', `${company} should use name scope`);
    assert.equal(fromSchoolA.id, fromSchoolB.id, `${company} should share identity across sources`);
  }
  // Bare internal centers/stations must still remain source-scoped when not under a registered brand source
  const internalCenter = resolveEmployer(fixtureJob({ company: '技术研发中心', source_id: 'sdu-jobs' }))!;
  assert.equal(internalCenter.scope, 'source');
});

await test('registered official brand and departments keep independent scores and stable source aliases', () => {
  const department = resolveEmployer(fixtureJob({ source_id: 'hisense-campus', company: '全球营销中心-中国区' }))!;
  const anotherSource = resolveEmployer(fixtureJob({ source_id: 'hisense-social', company: '全球营销中心-中国区' }))!;
  const brand = resolveEmployer(fixtureJob({ source_id: 'hisense-campus', company: '海信集团' }))!;
  assert.equal(department.scope, 'department'); assert.equal(department.id, anotherSource.id);
  assert.notEqual(department.id, brand.id);
  assert.equal(employerLabel(employerFromId(department.id)), '海信集团 · 全球营销中心-中国区');
  assert.equal(resolveEmployer(fixtureJob({ source_id: 'hisense-campus', company: '海信集团有限公司' }))?.scope, 'name');
  assert.notEqual(resolveEmployer(fixtureJob({ source_id: 'hisense-campus', company: '海信集团有限公司' }))?.id, brand.id);
});

await test('research URLs are escaped searches on fixed sites and do not pretend to be company matches', () => {
  const links = employerResearchLinks('示例公司 "A&B" <script>');
  assert.equal(links.length, 5);
  assert.deepEqual(
    links.map((s) => s.domain),
    ['nowcoder.com', 'maimai.cn', 'zhihu.com', 'xiaohongshu.com', 'kanzhun.com'],
  );
  for (const source of links) {
    const url = new URL(source.url);
    assert.equal(url.origin, 'https://www.bing.com');
    assert.ok(url.searchParams.get('q')?.startsWith(`site:${source.domain} `));
    assert.match(url.searchParams.get('q')!, /A&B/);
  }
  assert.deepEqual(employerResearchLinks('  '), []);
  assert.throws(() => employerFromId('employer:v1:["name","","示例公司"] trailing'));
  assert.throws(() => employerFromId('employer:v1:["source","","示例公司"]'));
});

await test('company patches read latest storage, preserve other employers and merge unedited fields', () => {
  const storage = memory();
  const other = resolveEmployer(fixtureJob({ company: '其他公司有限公司' }))!;
  commitEmployerPatch(storage, entity.id, { rating: 4 }, earlier);
  const old = readEmployerRecords(storage)[entity.id];
  commitEmployerPatch(storage, other.id, { rating: 5 }, later);
  commitEmployerPatch(storage, entity.id, { notes: '面试后补充' }, later, old);
  assert.equal(readEmployerRecords(storage)[entity.id].rating, 4);
  assert.equal(readEmployerRecords(storage)[other.id].rating, 5);
  const withNote = readEmployerRecords(storage)[entity.id];
  commitEmployerPatch(storage, entity.id, { rating: 5 }, later, withNote);
  commitEmployerPatch(storage, entity.id, { notes: '只改备注' }, later, withNote);
  assert.equal(readEmployerRecords(storage)[entity.id].rating, 5);
});

await test('late same-field conflicts reject a write until explicitly overwritten', () => {
  const storage = memory();
  commitEmployerPatch(storage, entity.id, { rating: 4, notes: '原备注' }, earlier);
  const old = readEmployerRecords(storage)[entity.id];
  commitEmployerPatch(storage, entity.id, { notes: '另一页备注' }, later, old);
  assert.throws(() => commitEmployerPatch(storage, entity.id, { notes: '本页草稿' }, later, old), /草稿已保留/);
  assert.equal(readEmployerRecords(storage)[entity.id].notes, '另一页备注');
  commitEmployerPatch(storage, entity.id, { notes: '本页草稿' }, later, old, true);
  assert.equal(readEmployerRecords(storage)[entity.id].notes, '本页草稿');
});

await test('corrupt data and invalid ratings never replace existing employer records', () => {
  for (const rating of [-1, 0, 6, 2.5, '5', undefined])
    assert.throws(() => validateEmployerRecords({ [entity.id]: { ...record, rating } }));
  assert.throws(() => validateEmployerRecords({ [entity.id]: { ...record, notes: 'x'.repeat(2001) } }));
  assert.throws(() => validateEmployerRecords({ [entity.id]: { ...record, updated_at: '2026-02-30T00:00:00Z' } }));
  const storage = memory(); storage.setItem(EMPLOYER_PERSONAL_STORAGE, '{broken');
  assert.throws(() => commitEmployerPatch(storage, entity.id, { rating: 4 }, later));
  assert.equal(storage.getItem(EMPLOYER_PERSONAL_STORAGE), '{broken');
});

await test('newer clears survive old backups; equal timestamps obey the selected conflict side', () => {
  const current = { [entity.id]: { rating: null, notes: '', updated_at: later } };
  const old = { [entity.id]: { ...record, updated_at: earlier } };
  assert.deepEqual(mergeEmployerRecords(current, old, true), current);
  assert.deepEqual(mergeEmployerRecords(old, current), current);
  const equal = { [entity.id]: { ...record, updated_at: '2026-10-29T08:00:00+08:00' } };
  assert.deepEqual(employerRecordConflicts(current, equal), [entity.id]);
  assert.deepEqual(mergeEmployerRecords(current, equal), current);
  assert.deepEqual(mergeEmployerRecords(current, equal, true), equal);
});

await test('v4 exports company notes and accepts v1/v2/v3 without clearing existing company records', () => {
  const storage = memory(); storage.setItem(EMPLOYER_PERSONAL_STORAGE, JSON.stringify({ [entity.id]: record }));
  const exported = createBackup({}, storage);
  assert.equal(exported.version, 5); assert.deepEqual(exported.employer_records, { [entity.id]: record });
  const restored = memory(); writeBackup(validateBackup(JSON.parse(JSON.stringify(exported))), restored);
  assert.deepEqual(readEmployerRecords(restored), { [entity.id]: record });
  for (const version of [1, 2, 3]) {
    writeBackup(validateBackup({ version, records: {} }), storage);
    assert.deepEqual(readEmployerRecords(storage), { [entity.id]: record });
  }
  assert.throws(() => validateBackup({ version: 3, records: {}, employer_records: { [entity.id]: record } }));
});

await test('an atomic backup failure restores both job and company records', () => {
  const storage = memory(); storage.setItem(PERSONAL_STORAGE, '{}');
  storage.setItem(EMPLOYER_PERSONAL_STORAGE, JSON.stringify({ [entity.id]: record }));
  const before = new Map(storage.values); let failed = false;
  const flaky = { ...storage, setItem: (key: string, value: string) => {
    if (key === EMPLOYER_PERSONAL_STORAGE && !failed) { failed = true; throw Error('quota'); }
    storage.setItem(key, value);
  } };
  assert.throws(() => writeBackup(validateBackup({ version: 4, records: { '0123456789abcdef0123': { saved: true } },
    employer_records: { [entity.id]: { ...record, rating: 1 } } }), flaky), /quota/);
  assert.deepEqual(storage.values, before);
});

await test('summarizeEmployerHiringProfile computes objective active metrics with explicit sample size and date', () => {
  const now = Date.parse('2026-12-25T08:00:00+08:00');
  const activeA = fixtureJob({
    id: 'hp-1',
    source_id: 'hisense-campus',
    company: '海信集团',
    types: ['校招'],
    cities: ['青岛', '北京'],
    education: '本科及以上',
    majors: ['计算机科学与技术', '软件工程'],
    excerpt: '薪资：10k-20k',
    deadline: '2027-01-31',
    last_verified_at: '2026-12-24T08:00:00+08:00',
  });
  const activeB = fixtureJob({
    id: 'hp-2',
    source_id: 'hisense-social',
    company: '海信集团',
    types: ['社招'],
    cities: ['青岛'],
    education: '硕士研究生',
    majors: ['计算机科学与技术', '专业不限'],
    excerpt: '薪资：20k-30k',
    deadline: null,
    last_verified_at: '2026-12-25T06:00:00+08:00',
  });
  const activeNoSalaryNoCity = fixtureJob({
    id: 'hp-3',
    source_id: 'sdu',
    company: '海信集团',
    types: ['校招'],
    cities: [],
    education: '未明确 / 见原公告',
    majors: [],
    excerpt: '待遇优厚，欢迎投递',
    deadline: null,
    last_verified_at: '2026-12-20T06:00:00+08:00',
  });
  const expiredOld = fixtureJob({
    id: 'hp-4',
    source_id: 'hisense-campus',
    company: '海信集团',
    types: ['实习'],
    cities: ['深圳'],
    excerpt: '薪资：5k-8k',
    deadline: '2026-11-01',
    published_at: '2026-10-15',
    updated_at: '2026-10-15T06:00:00+08:00',
    last_verified_at: '2026-10-15T06:00:00+08:00',
  });

  const profile = summarizeEmployerHiringProfile([activeA, activeB, activeNoSalaryNoCity, expiredOld], now);
  assert.equal(profile.totalCount, 4);
  assert.equal(profile.activeCount, 3);
  assert.equal(profile.sampleBasis, 'active');
  assert.equal(profile.sampleCount, 3);
  assert.equal(profile.asOfDate, '2026-12-25');
  assert.equal(profile.officialDirectCount, 2);
  assert.equal(profile.unknownCityCount, 1);
  assert.deepEqual(profile.topCities, [{ city: '青岛', count: 2 }, { city: '北京', count: 1 }]);
  assert.equal(profile.salaryDisclosedCount, 2);
  assert.equal(profile.salaryDisclosureRate, 67);
  assert.equal(profile.salaryMin, 10000);
  assert.equal(profile.salaryMax, 30000);
  assert.equal(profile.salaryMedian, 20000);
  assert.equal(formatMonthlyK(12500), '12.5k');
  assert.equal(formatMonthlyK(20000), '20k');
  assert.deepEqual(profile.topMajors, [{ major: '计算机科学与技术', count: 2 }, { major: '软件工程', count: 1 }]);
  assert.deepEqual(profile.educationBreakdown, [{ label: '本科及以上', count: 1 }, { label: '硕士及以上', count: 1 }]);

  // When all records are expired, falls back to 'all' explicitly so historical facts stay visible
  const historical = summarizeEmployerHiringProfile([expiredOld], now);
  assert.equal(historical.activeCount, 0);
  assert.equal(historical.sampleBasis, 'all');
  assert.equal(historical.sampleCount, 1);
  assert.equal(historical.asOfDate, '2026-10-15');
});

await test('directory applies city, major and official recruitment to a single opportunity', () => {
  const filters = {
    now: Date.parse('2026-12-27'), workCities: ['济南'], scope: 'exact' as const,
    includeOverseas: false, majorQuery: '会计学', onlyMajorMatched: true, onlyDirect: false,
  };
  const local = fixtureJob({ title: '软件工程师', cities: ['济南'], location_evidence: ['工作地点：济南'], majors: ['软件工程'] });
  const outside = fixtureJob({ title: '会计', cities: ['广州'], location_evidence: ['工作地点：广州'], majors: ['会计学'], source_id: 'taiping-social' });
  const jobs = [local, outside];
  const prepare = () => prepareDirectoryJobs(jobs, filters.now, filters.workCities, filters.majorQuery);
  assert.equal(directoryJobs(prepare(), filters).selected.length, 0);
  const eligible = { ...local, title: '财务会计', majors: ['会计学'] };
  jobs.push(eligible);
  const prepared = prepare();
  const result = directoryJobs(prepared, filters);
  assert.deepEqual(result.selected, [eligible]);
  assert.deepEqual(result.previewJobs, [eligible]);
  assert.equal(directoryJobs(prepared, { ...filters, onlyDirect: true }).selected.length, 0);
  assert.deepEqual(directoryJobs(prepared, { ...filters, scope: 'all', onlyDirect: true }).selected, [outside]);
});

await test('directory indexes all roles and defaults to domestic opportunities', () => {
  const filters = {
    now: Date.parse('2026-12-27'), workCities: [], scope: 'all' as const,
    includeOverseas: false, majorQuery: '', onlyMajorMatched: false, onlyDirect: false,
  };
  const jobs = Array.from({ length: 5 }, () => fixtureJob({ title: '销售' }));
  const sixth = fixtureJob({ title: 'Java工程师', position_matches: [{ name: '财务顾问', majors: ['会计学'] }] });
  const overseas = fixtureJob({ title: '海外运营', domestic_status: 'overseas' });
  jobs.push(sixth, overseas);
  const prepared = prepareDirectoryJobs(jobs, filters.now, filters.workCities, filters.majorQuery);
  const text = directoryJobs(prepared, filters).selected.map(directoryJobText).join(' ');
  for (const q of ['java', '财务顾问', '会计学']) assert.ok(text.includes(q));
  assert.ok(!text.includes('海外运营'));
  assert.ok(directoryJobs(prepared, { ...filters, includeOverseas: true }).selected.includes(overseas));
  assert.equal(classifySectorBucket('银行 / 金融'), 'finance');
});
