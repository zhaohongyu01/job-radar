import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync, realpathSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname, basename } from 'node:path';
import { createHash } from 'node:crypto';
import { BROWSE_EXCERPT_LIMIT, projectBrowsingJobs, validateBrowsingJob } from '../lib/browse-index.ts';
import { buildBrowseIndex } from '../scripts/build_browse_index.mjs';
import { defaultFilters, filterJobs, getLifecycleStage, hasRecentJobChange, mergeDuplicateOpportunities, parseSalaryRange, personalFor } from '../lib/jobs.ts';
import type { Job, Snapshot } from '../lib/jobs.ts';
import { extractSalary } from '../lib/salary-display.ts';
import { loadIndexSnapshot } from '../lib/snapshot-loader.ts';
import { fixtureJob } from './fixtures/job.ts';

const at = Date.parse('2026-10-28T12:00:00+08:00');
const base = { ...defaultFilters, city: '全部城市', workCities: [], year: '全部' };
const rich = fixtureJob({ excerpt: '招聘公告🙂'.repeat(40) + ' 薪资：20万/年以上 长期招聘 面试名单公示',
  classification_note: '仅核实官方日程', duplicate_sources: [{ title: '第二来源', url: 'https://example.org/repost' }],
  timeline: [{ date: '2026-10-27', type: 'positions_updated', title: '岗位调整', detail: '专业范围调整' }] });

await test('browsing abbreviates only presentation; salary/stage/change facts retain full-excerpt semantics', () => {
  const variants = [rich, ...['薪资：8k-12k', '薪资：400元/天', '流程：面试安排另行通知', '招满为止', ''].map((excerpt, i) =>
    fixtureJob({ id: `case-${i}`, title: `岗位 ${i}`, excerpt: '长摘要'.repeat(80) + excerpt }))];
  const untouched = structuredClone(variants);
  const { jobs, excerpts } = projectBrowsingJobs(variants);
  assert.deepEqual(variants, untouched);
  for (let i = 0; i < jobs.length; i++) {
    const projected = JSON.parse(JSON.stringify(jobs[i])) as Job;
    validateBrowsingJob(projected);
    assert.equal(projected.timeline, undefined);
    assert.equal(projected.duplicate_sources, undefined);
    assert.ok(Array.from(projected.excerpt).length <= BROWSE_EXCERPT_LIMIT);
    assert.equal(excerpts[projected.id], variants[i].excerpt);
    assert.deepEqual(parseSalaryRange(projected), parseSalaryRange(variants[i]));
    assert.deepEqual(extractSalary(projected), extractSalary(variants[i]));
    for (const now of [at, at + 60 * 86400000]) {
      assert.deepEqual(getLifecycleStage(projected, now), getLifecycleStage(variants[i], now));
      assert.equal(hasRecentJobChange(projected, now), hasRecentJobChange(variants[i], now));
    }
  }
});

await test('premerging preserves duplicate IDs, personal state and source counts without merging a partial preview again', () => {
  const input = [fixtureJob({ id: 'one', title: '甲集团2027校园招聘', company: '甲集团', kind: '招聘公告' }),
    fixtureJob({ id: 'two', title: '甲集团2027校园招聘简章', company: '甲集团有限公司', kind: '招聘公告', source_url: 'https://example.org/two' })];
  const expected = mergeDuplicateOpportunities(structuredClone(input));
  const { jobs } = projectBrowsingJobs(input);
  assert.equal(jobs.length, 1);
  assert.deepEqual(jobs[0].duplicate_ids, expected[0].duplicate_ids);
  assert.equal(personalFor(jobs[0], { two: { saved: true } }).saved, true);
  assert.equal(jobs[0].listing_facts?.source_names?.length, expected[0].duplicate_sources?.length);
  assert.deepEqual(mergeDuplicateOpportunities(jobs), jobs);
});

await test('generic readiness and boilerplate are excluded from recent changes while position filtering retains its original rule', () => {
  const input = [fixtureJob({ timeline: [
    { date: '2026-10-27', type: 'positions_updated', title: '首次提取完成', detail: '就绪' },
    { date: '2026-10-27', type: 'content_updated', title: '内容更新', detail: '招聘公告正文或附件内容已同步最新变动' },
  ] })];
  const { jobs } = projectBrowsingJobs(input);
  assert.equal(hasRecentJobChange(jobs[0], at), false);
  for (const changeType of ['有变更', '岗位调整', '考核阶段', '截止延期'] as const)
    assert.deepEqual(filterJobs(jobs, { ...base, changeType }, {}, null, at).map(j => j.id),
      filterJobs(input, { ...base, changeType }, {}, null, at).map(j => j.id));
});

await test('incomplete source labels retain the channel count without invalidating the browsing projection', () => {
  const { jobs } = projectBrowsingJobs([fixtureJob({ duplicate_sources: [{ title: '', url: 'https://example.org/unknown' }] })]);
  validateBrowsingJob(jobs[0]);
  assert.equal(jobs[0].listing_facts?.source_names?.length, 1);
});

const sha = (text: string | Buffer) => createHash('sha256').update(text).digest('hex');
function cleanup(root: string) {
  const target = realpathSync(root);
  assert.equal(dirname(target), realpathSync(tmpdir()));
  assert.ok(basename(target).startsWith('job-radar-browse-'));
  rmSync(target, { recursive: true, force: true });
}
function fixtureDirectory() {
  const root = mkdtempSync(join(tmpdir(), 'job-radar-browse-'));
  mkdirSync(join(root, 'job-assets'));
  const asset = (kind: string, payload: unknown) => {
    const bytes = JSON.stringify(payload), path = `/job-assets/${kind}-${sha(bytes).slice(0, 20)}.json`;
    writeFileSync(join(root, path), bytes); return path;
  };
  const index = asset('index', { jobs: [rich] });
  const search = asset('search', { jobs: { [rich.id]: '完整正文' } });
  const original = { schema_version: 3, generated_at: '2026-10-26', jobs: [], sources: [], index_count: 1,
    index_shards: [index], search_url: search, detail_shards: {} };
  const bytes = JSON.stringify(original);
  writeFileSync(join(root, 'jobs.json'), bytes);
  writeFileSync(join(root, 'snapshot-manifest.json'), JSON.stringify({ index_sha256: sha(bytes), generated_at: original.generated_at }));
  return { root, original };
}

await test('builder retains canonical assets and history, preserves full search text and is idempotent', () => {
  const { root, original } = fixtureDirectory();
  try {
    const bytes = readFileSync(join(root, original.index_shards[0]));
    const report = buildBrowseIndex(root);
    assert.equal(report.network_requests, 0);
    const first = readFileSync(join(root, 'jobs.json'));
    const metadata = JSON.parse(first.toString()) as Snapshot;
    assert.equal(metadata.browse_index?.version, 2);
    assert.equal(metadata.generated_at, original.generated_at);
    assert.deepEqual(metadata.index_shards, original.index_shards);
    assert.deepEqual(readFileSync(join(root, original.index_shards[0])), bytes);
    const index = JSON.parse(readFileSync(join(root, metadata.browse_index!.shards[0]), 'utf8')).jobs as Job[];
    const search = Object.assign({}, ...metadata.browse_index!.search_shards.map(path => JSON.parse(readFileSync(join(root, path), 'utf8')).jobs));
    assert.equal(search[rich.id], `完整正文\n${rich.excerpt}`);
    assert.equal(filterJobs(index.map(j => ({ ...j, search_text: search[j.id] })), { ...base, query: '长期招聘' }, {}, null, at).length, 1);
    buildBrowseIndex(root);
    assert.deepEqual(readFileSync(join(root, 'jobs.json')), first);
    assert.equal(JSON.parse(readFileSync(join(root, 'snapshot-manifest.json'), 'utf8')).index_sha256, sha(first));
  } finally { cleanup(root); }
});

await test('builder prunes stale generated shards while preserving canonical assets and unmanaged files', () => {
  const { root, original } = fixtureDirectory();
  try {
    const staleIndex = join(root, 'job-assets', 'index-deadbeefdeadbeefdead.json');
    const staleSearch = join(root, 'job-assets', 'search-1234567890abcdef1234.json');
    const unmanaged = join(root, 'job-assets', 'custom.json');
    writeFileSync(staleIndex, '{"jobs":[]}');
    writeFileSync(staleSearch, '{"jobs":{}}');
    writeFileSync(unmanaged, '{"keep":true}');

    buildBrowseIndex(root);

    const metadata = JSON.parse(readFileSync(join(root, 'jobs.json'), 'utf8')) as Snapshot;
    assert.equal(existsSync(staleIndex), false);
    assert.equal(existsSync(staleSearch), false);
    assert.equal(existsSync(unmanaged), true);
    assert.equal(existsSync(join(root, original.index_shards[0])), true);
    assert.equal(existsSync(join(root, original.search_url)), true);
    for (const rel of [...metadata.browse_index!.shards, ...metadata.browse_index!.search_shards]) {
      assert.equal(existsSync(join(root, rel)), true);
    }
  } finally { cleanup(root); }
});

await test('corrupt canonical input refuses projection and leaves entry metadata unchanged', () => {
  const { root, original } = fixtureDirectory();
  try {
    const before = readFileSync(join(root, 'jobs.json'));
    writeFileSync(join(root, original.index_shards[0]), '{"jobs":[]}');
    assert.throws(() => buildBrowseIndex(root), /corrupt/);
    assert.deepEqual(readFileSync(join(root, 'jobs.json')), before);
  } finally { cleanup(root); }
});

await test('client prefers supported browsing contract, falls back for future versions, and rejects incomplete facts', async () => {
  const old = '/job-assets/index-00000000000000000001.json', lean = '/job-assets/index-00000000000000000002.json';
  const metadata = { schema_version: 3, jobs: [], sources: [], index_count: 1, index_shards: [old],
    browse_index: { version: 2, count: 1, shards: [lean], search_shards: ['/job-assets/search-00000000000000000003.json'] } } as unknown as Snapshot;
  const projected = projectBrowsingJobs([rich]).jobs;
  const previous = globalThis.fetch, requested: string[] = [];
  try {
    globalThis.fetch = async (path) => { assert.equal(typeof path, 'string'); requested.push(path as string); return new Response(JSON.stringify({ jobs: path === lean ? projected : [rich] })); };
    assert.deepEqual(await loadIndexSnapshot(metadata), projected);
    assert.deepEqual(requested, [lean]);
    requested.length = 0;
    assert.deepEqual(await loadIndexSnapshot({ ...metadata, browse_index: { ...metadata.browse_index!, version: 1 } }), projected);
    assert.deepEqual(requested, [lean]);
    requested.length = 0;
    assert.deepEqual(await loadIndexSnapshot({ ...metadata, browse_index: { ...metadata.browse_index!, version: 99 } }), [rich]);
    assert.deepEqual(requested, [old]);
    await assert.rejects(loadIndexSnapshot({ ...metadata, browse_index: { ...metadata.browse_index!, count: 2 } }), /不完整/);
    globalThis.fetch = async () => new Response(JSON.stringify({ jobs: [rich] }));
    await assert.rejects(loadIndexSnapshot(metadata), /筛选依据/);
  } finally { globalThis.fetch = previous; }
});

await test('a selected city is read first and every shard still loads exactly once', async () => {
  const [general, city] = ['1', '2'].map(id => `/job-assets/index-${id.padStart(20, '0')}.json`);
  const metadata: Snapshot = {
    schema_version: 3,
    generated_at: '2026-11-01T00:00:00+08:00',
    last_success_at: '2026-11-01T00:00:00+08:00',
    schedule_enabled: false,
    cities: ['成都'],
    sources: [],
    jobs: [],
    browse_index: {
      version: 2,
      count: 2,
      shards: [general, city],
      search_shards: ['/job-assets/search-00000000000000000003.json'],
      city_preview_shards: { 成都: [city] },
    },
  };
  const [row] = projectBrowsingJobs([rich]).jobs;
  const requested: string[] = [];
  const previews: string[][] = [];
  const previous = globalThis.fetch;
  try {
    globalThis.fetch = async (path) => {
      assert.equal(typeof path, 'string');
      requested.push(path as string);
      return new Response(JSON.stringify({ jobs: [{ ...row, id: path === city ? '成都岗位' : '其他岗位' }] }));
    };
    const jobs = await loadIndexSnapshot(metadata, undefined, batch => previews.push(batch.map(job => job.id)), undefined, ['成都']);
    assert.deepEqual(requested, [city, general]);
    assert.deepEqual(previews[0], ['成都岗位']);
    assert.equal(jobs.length, 2);
  } finally {
    globalThis.fetch = previous;
  }
});

await test('stable browse buckets keep historical shards hash-identical across daily additions and localize historical edits', () => {
  const root = mkdtempSync(join(tmpdir(), 'job-radar-browse-'));
  try {
    const writeCanonical = (jobs: Job[], generatedAt: string) => {
      mkdirSync(join(root, 'job-assets'), { recursive: true });
      const asset = (kind: string, payload: unknown) => {
        const bytes = JSON.stringify(payload);
        const path = `/job-assets/${kind}-${sha(bytes).slice(0, 20)}.json`;
        writeFileSync(join(root, path), bytes);
        return path;
      };
      const idx = asset('index', { jobs });
      const search = asset('search', { jobs: Object.fromEntries(jobs.map((j) => [j.id, `${j.title} ${j.excerpt}`])) });
      const snap = {
        schema_version: 3,
        generated_at: generatedAt,
        jobs: [],
        sources: [],
        index_count: jobs.length,
        index_shards: [idx],
        search_url: search,
        detail_shards: {},
      };
      const bytes = JSON.stringify(snap);
      writeFileSync(join(root, 'jobs.json'), bytes);
      writeFileSync(join(root, 'snapshot-manifest.json'), JSON.stringify({ index_sha256: sha(bytes), generated_at: generatedAt }));
    };

    const months = ['2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12'];
    const baseJobs: Job[] = [];
    for (const month of months) {
      for (let i = 0; i < 6; i++) {
        const id = sha(`${month}-${i}`).slice(0, 20);
        baseJobs.push(fixtureJob({
          id,
          title: `${month} 招聘岗位 ${i}`,
          company: `企业-${month}-${i}`,
          cities: ['烟台'],
          published_at: `${month}-10`,
          updated_at: `${month}-10T08:00:00+08:00`,
          deadline: '2027-06-01',
        }));
      }
    }

    // Round 1: initial build
    writeCanonical(baseJobs, '2026-12-07T08:00:00+08:00');
    buildBrowseIndex(root);
    const snap1 = JSON.parse(readFileSync(join(root, 'jobs.json'), 'utf8')) as Snapshot;
    const shards1 = new Set(snap1.browse_index!.shards);
    assert.ok(shards1.size >= 7, `expected at least 7 monthly/hot shards, got ${shards1.size}`);

    // Round 2: add 10 new current-month jobs (2026-12) -> ALL 6 historical months must retain identical shard hashes!
    const round2Jobs = [
      ...baseJobs,
      ...Array.from({ length: 10 }, (_, i) => fixtureJob({
        id: sha(`2026-12-new-${i}`).slice(0, 20),
        title: `2026-12 新增岗位 ${i}`,
        company: `新企业-${i}`,
        cities: ['烟台'],
        published_at: '2026-12-08',
        updated_at: '2026-12-08T08:00:00+08:00',
        deadline: '2027-06-01',
      })),
    ];
    writeCanonical(round2Jobs, '2026-12-08T08:00:00+08:00');
    buildBrowseIndex(root);
    const snap2 = JSON.parse(readFileSync(join(root, 'jobs.json'), 'utf8')) as Snapshot;
    const reusedAfterAdd = snap2.browse_index!.shards.filter((s) => shards1.has(s));
    assert.ok(reusedAfterAdd.length >= 6, `expected >= 6 historical shards reused after adding new jobs, got ${reusedAfterAdd.length}`);

    // Round 3: edit deadline on 1 historical job in 2026-08 -> only its 1 bucket changes, >= 5 other historical buckets stay identical!
    const shards2 = new Set(snap2.browse_index!.shards);
    const targetId = sha('2026-08-2').slice(0, 20);
    const round3Jobs = round2Jobs.map((j) =>
      j.id === targetId ? { ...j, deadline: '2027-09-30', updated_at: '2026-12-08T12:00:00+08:00' } : j,
    );
    writeCanonical(round3Jobs, '2026-12-08T12:00:00+08:00');
    buildBrowseIndex(root);
    const snap3 = JSON.parse(readFileSync(join(root, 'jobs.json'), 'utf8')) as Snapshot;
    const changedAfterHistEdit = snap3.browse_index!.shards.filter((s) => !shards2.has(s));
    const reusedAfterHistEdit = snap3.browse_index!.shards.filter((s) => shards2.has(s));
    assert.equal(changedAfterHistEdit.length, 1, `editing 1 historical job must only invalidate 1 bucket, got ${changedAfterHistEdit.length}`);
    assert.ok(reusedAfterHistEdit.length >= 6);
    const updatedShardRows = JSON.parse(readFileSync(join(root, changedAfterHistEdit[0]), 'utf8')).jobs as Job[];
    assert.equal(updatedShardRows.find((j) => j.id === targetId)?.deadline, '2027-09-30');

    // Round 4: rows spanning 36 legacy months older than 12 months consolidate into stable archive shard(s) placed after recent months.
    const legacyJobs: Job[] = [];
    for (let y = 2022; y <= 2024; y++) {
      for (let m = 1; m <= 12; m++) {
        const ym = `${y}-${String(m).padStart(2, '0')}`;
        legacyJobs.push(fixtureJob({
          id: sha(`legacy-${ym}`).slice(0, 20),
          title: `${ym} 历史岗位`,
          company: `历史企业-${ym}`,
          cities: ['烟台'],
          published_at: `${ym}-15`,
          updated_at: `${ym}-15T08:00:00+08:00`,
          deadline: `${ym}-28`,
        }));
      }
    }
    writeCanonical([...round3Jobs, ...legacyJobs], '2026-12-08T12:00:00+08:00');
    buildBrowseIndex(root);
    const snap4 = JSON.parse(readFileSync(join(root, 'jobs.json'), 'utf8')) as Snapshot;
    const shards4 = snap4.browse_index!.shards;
    // 7 recent months + 1 archive bucket (NOT 7 + 36 separate legacy shards!)
    assert.ok(shards4.length <= 10, `expected legacy months archived into <= 10 total shards, got ${shards4.length}`);
    // Recent hot/month shards come first; archive shard is placed last.
    const lastShardRows = JSON.parse(readFileSync(join(root, shards4[shards4.length - 1]), 'utf8')).jobs as Job[];
    assert.equal(lastShardRows.length, 36);
  } finally {
    cleanup(root);
  }
});

await test('browse_index classifies active and expired search shards zero-copy, rescues boundary active rows and preserves supplement precedence', () => {
  const root = mkdtempSync(join(tmpdir(), 'job-radar-browse-'));
  try {
    mkdirSync(join(root, 'job-assets'), { recursive: true });
    const asset = (kind: string, payload: unknown) => {
      const bytes = JSON.stringify(payload);
      const path = `/job-assets/${kind}-${sha(bytes).slice(0, 20)}.json`;
      writeFileSync(join(root, path), bytes);
      return path;
    };
    const activeJob = fixtureJob({
      id: sha('active-main').slice(0, 20),
      title: '在招研发工程师',
      company: '在招企业',
      published_at: '2026-12-06',
      deadline: '2027-06-01',
      excerpt: '在招摘要独有词ALPHA',
    });
    const rescuedActive = fixtureJob({
      id: sha('active-boundary').slice(0, 20),
      title: '边界在招岗位',
      company: '边界企业',
      published_at: '2026-10-01',
      deadline: '2027-06-01',
      excerpt: '边界摘要独有词BETA',
    });
    const expiredJobs = Array.from({ length: 105 }, (_, i) =>
      fixtureJob({
        id: sha(`expired-${i}`).slice(0, 20),
        title: `已截止岗位-${i}`,
        company: `历史企业-${i}`,
        published_at: '2026-08-01',
        deadline: '2026-09-01',
        excerpt: `过期摘要-${i}`,
      }),
    );
    const allJobs = [activeJob, rescuedActive, ...expiredJobs];
    const idx = asset('index', { jobs: allJobs });
    const activeShard = asset('search', { jobs: { [activeJob.id]: '在招正文内容' } });
    // Put 1 active job inside a large 105-job expired shard -> builder should keep the large shard
    // in expired_search_shards and rescue the 1 active job into the tiny active supplement shard.
    const mostlyExpiredShard = asset('search', {
      jobs: {
        [rescuedActive.id]: '边界正文内容',
        ...Object.fromEntries(expiredJobs.map((j) => [j.id, `过期正文 ${j.id}`])),
      },
    });
    const snap = {
      schema_version: 3,
      generated_at: '2026-12-08T10:00:00+08:00',
      jobs: [],
      sources: [],
      index_count: allJobs.length,
      index_shards: [idx],
      search_url: activeShard,
      search_shards: [mostlyExpiredShard],
      detail_shards: {},
    };
    const bytes = JSON.stringify(snap);
    writeFileSync(join(root, 'jobs.json'), bytes);
    writeFileSync(join(root, 'snapshot-manifest.json'), JSON.stringify({ index_sha256: sha(bytes), generated_at: snap.generated_at }));

    buildBrowseIndex(root);
    const out = JSON.parse(readFileSync(join(root, 'jobs.json'), 'utf8')) as Snapshot;
    const bi = out.browse_index!;
    assert.ok(bi.active_search_shards?.includes(activeShard));
    assert.ok(!bi.active_search_shards?.includes(mostlyExpiredShard), 'large mostly-expired shard must not bloat active_search_shards');
    assert.ok(bi.expired_search_shards?.includes(mostlyExpiredShard));

    const activeMap = Object.assign(
      {},
      ...bi.active_search_shards!.map((p) => JSON.parse(readFileSync(join(root, p), 'utf8')).jobs),
    ) as Record<string, string>;
    assert.ok(activeMap[activeJob.id].includes('在招摘要独有词ALPHA'));
    assert.ok(activeMap[rescuedActive.id].includes('边界正文内容'));
    assert.ok(activeMap[rescuedActive.id].includes('边界摘要独有词BETA'));
    assert.equal(activeMap[expiredJobs[0].id], undefined);

    // Full union search_shards must place supplements after canonical shards so rescuedActive keeps its excerpt!
    const fullMap = Object.assign(
      {},
      ...bi.search_shards.map((p) => JSON.parse(readFileSync(join(root, p), 'utf8')).jobs),
    ) as Record<string, string>;
    assert.ok(fullMap[rescuedActive.id].includes('边界摘要独有词BETA'));
    assert.ok(fullMap[expiredJobs[0].id].includes(`过期正文 ${expiredJobs[0].id}`));
  } finally {
    cleanup(root);
  }
});
