import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {
  buildJobSearchMap,
  countByLocationScope,
  defaultFilters,
  filterJobsByContent,
  filterJobsByContentWithLocationCounts,
} from '../lib/jobs.ts';
import type { Filters, Job, Personal } from '../lib/jobs.ts';
import {
  extractJobSearchMeta,
  isQueryNarrowing,
  JobSearchIndexEngine,
  SEARCH_WORKER_SOURCE,
} from '../lib/search-engine.ts';
import { fixtureJob } from './fixtures/job.ts';

const NOW = Date.parse('2026-12-08T12:00:00+08:00');

function buildFixtureDataset(): { jobs: Job[]; rawSearchIndex: Record<string, string> } {
  const jobs: Job[] = [
    fixtureJob({
      id: 'aaaa0000000000000001',
      source_id: 'haier-campus',
      company: '海尔智家股份有限公司',
      title: '2027届嵌入式软件开发工程师',
      cities: ['青岛'],
      majors: ['计算机科学与技术', '电子信息工程'],
      education: '硕士及以上',
      excerpt: '负责智能家居嵌入式系统研发，熟悉 C++ / RTOS。',
      deadline: '2027-03-31',
    }),
    fixtureJob({
      id: 'aaaa0000000000000002',
      source_id: 'hisense-campus',
      company: '海信集团控股股份有限公司',
      title: '财务管培生（校招）',
      cities: ['青岛', '济南'],
      majors: ['会计学', '财务管理'],
      education: '本科及以上',
      positions: [
        { name: '财务分析专员', majors: ['会计学', '审计学'], city: '济南' },
      ],
      deadline: '2027-04-15',
    }),
    fixtureJob({
      id: 'aaaa0000000000000003',
      source_id: 'jobsdufe-positions',
      company: '山东高速集团有限公司',
      title: '电气工程技术岗',
      cities: ['济南'],
      majors: ['电气工程及其自动化'],
      education: '本科及以上',
      sectors: ['国企'],
      deadline: '2027-05-01',
    }),
    fixtureJob({
      id: 'aaaa0000000000000004',
      source_id: 'icbc-campus',
      company: '中国工商银行山东省分行',
      title: '科技菁英岗（Python / 数据分析）',
      cities: ['全国'],
      location_evidence: ['工作地点：山东省内各地市（含济南、青岛）'],
      majors: ['统计学', '计算机类'],
      education: '本科及以上',
      sectors: ['银行 / 金融'],
      talk_events: [
        {
          id: 'talk-1',
          date: '2026-12-20',
          start_time: '14:00',
          end_time: '16:00',
          city: '济南',
          school: '山东大学',
          venue: '中心校区知新楼',
          url: 'https://example.org/talk-1',
          status: 'scheduled',
        },
      ],
      deadline: '2027-03-01',
    }),
    fixtureJob({
      id: 'aaaa0000000000000005',
      source_id: 'sdnu-positions',
      company: '未知地点科技有限责任公司',
      title: 'Java 后端研发工程师',
      cities: [],
      location_evidence: [],
      majors: ['软件工程'],
      education: '本科及以上',
      deadline: '2027-06-01',
    }),
  ];

  const rawSearchIndex: Record<string, string> = {
    aaaa0000000000000001: '福利待遇：六险二金、提供青岛人才公寓、餐补交通补，熟悉 C++ 与嵌入式驱动开发。',
    aaaa0000000000000002: '2027校园招聘财务方向，CPA通过部分科目者免笔试直通面试。',
    aaaa0000000000000003: '山东省属骨干国企，要求本科及以上学历，电气工程相关专业，提供带薪年假。',
    aaaa0000000000000004: '工行春招秋招科技序列，Python SQL 大数据建模，山东大学宣讲会现场接收简历。',
    aaaa0000000000000005: '高并发微服务架构，Spring Cloud 分布式系统开发，弹性打卡。',
  };

  return { jobs, rawSearchIndex };
}

await test('off-main-thread search engine achieves 100% zero-recall-loss parity with legacy buildJobSearchMap across abbreviations, multi-term, majors, body prose and incremental typing', () => {
  const { jobs, rawSearchIndex } = buildFixtureDataset();
  const legacyMap = buildJobSearchMap(jobs, rawSearchIndex);
  const legacyGetText = (j: Job) => legacyMap.get(j.id) ?? '';

  const engine = new JobSearchIndexEngine(jobs.map(extractJobSearchMeta), rawSearchIndex);

  // Real-world query sequence exercising abbreviations, brand names, multi-term, majors, prose snippets,
  // case-insensitivity, incremental narrowing, backspace widening, and full query switches.
  const queries = [
    '',
    '海',
    '海尔',
    '海尔 C++',
    'c++ 人才公寓',
    '海', // widen back after narrowing
    '工行',
    '工商银行 python',
    'python 工商银行',
    '会计学',
    '会计学 济南',
    '审计学 免笔试',
    '电气工程 国企',
    '六险二金',
    '山大',
    '山东大学 宣讲会',
    'spring cloud',
    '完全不存在的关键词xyz',
  ];

  const baseFilter: Filters = { ...defaultFilters, city: '全部城市', workCities: [], year: '全部' };

  for (const query of queries) {
    const f: Filters = { ...baseFilter, query };
    const expectedIds = filterJobsByContent(jobs, f, NOW, null, legacyGetText).map((j) => j.id);
    const matchedIds = query.trim() ? engine.search(query) : null;
    const actualIds = filterJobsByContent(jobs, f, NOW, null, undefined, matchedIds).map((j) => j.id);
    assert.deepEqual(actualIds, expectedIds, `mismatch for query="${query}"`);
  }

  // Sanity-check key positive recalls so the test cannot pass trivially with empty sets
  assert.deepEqual([...engine.search('六险二金')], ['aaaa0000000000000001']);
  assert.deepEqual([...engine.search('审计学 免笔试')], ['aaaa0000000000000002']);
  assert.deepEqual([...engine.search('工行 python')], ['aaaa0000000000000004']);
  assert.equal(isQueryNarrowing(['海'], ['海尔']), true);
  assert.equal(isQueryNarrowing(['海尔'], ['海']), false);
  assert.equal(isQueryNarrowing(['海尔'], ['海尔', 'c++']), true);
});

await test('single-pass filterJobsByContentWithLocationCounts matches legacy filterJobsByContent + countByLocationScope identically', () => {
  const { jobs, rawSearchIndex } = buildFixtureDataset();
  const legacyMap = buildJobSearchMap(jobs, rawSearchIndex);
  const legacyGetText = (j: Job) => legacyMap.get(j.id) ?? '';
  const engine = new JobSearchIndexEngine(jobs.map(extractJobSearchMeta), rawSearchIndex);

  const personal: Personal = {
    aaaa0000000000000001: { saved: true },
    aaaa0000000000000003: { hidden: true },
  };

  const cases: Partial<Filters>[] = [
    { workCities: ['济南'], city: '济南', locationScope: 'exact', includeRelatedTalks: false },
    { workCities: ['济南'], city: '济南', locationScope: 'exact', includeRelatedTalks: true },
    { workCities: ['济南'], city: '济南', locationScope: 'possible', includeRelatedTalks: true },
    { workCities: ['济南'], city: '济南', locationScope: 'unknown', includeRelatedTalks: false },
    { workCities: ['青岛', '济南'], city: '全部城市', locationScope: 'exact', query: '会计' },
    { workCities: ['青岛'], city: '青岛', locationScope: 'exact', view: 'saved' },
    { workCities: [], city: '全部城市', query: 'python' },
  ];

  for (const overrides of cases) {
    const f: Filters = { ...defaultFilters, year: '全部', ...overrides };
    const matchedIds = f.query.trim() ? engine.search(f.query) : null;

    const legacyContent = filterJobsByContent(jobs, f, NOW, null, legacyGetText).map((j) => j.id);
    const legacyCounts = countByLocationScope(jobs, f, personal, null, NOW, legacyGetText);

    const singlePass = filterJobsByContentWithLocationCounts(
      jobs,
      f,
      personal,
      NOW,
      null,
      undefined,
      matchedIds,
    );

    assert.deepEqual(
      singlePass.contentFiltered.map((j) => j.id),
      legacyContent,
      `contentFiltered mismatch for ${JSON.stringify(overrides)}`,
    );
    assert.deepEqual(
      singlePass.locationCounts,
      legacyCounts,
      `locationCounts mismatch for ${JSON.stringify(overrides)}`,
    );
  }
});

await test('search worker ignores out-of-order late snapshot init so newer snapshot queries never stall with stale', async () => {
  const pathA = '/job-assets/search-aaaaaaaaaaaaaaaaaaaa.json';
  const pathB = '/job-assets/search-bbbbbbbbbbbbbbbbbbbb.json';
  let releaseA!: () => void;
  const gateA = new Promise<void>((resolve) => {
    releaseA = resolve;
  });

  const posted: Array<Record<string, unknown>> = [];
  const workerSelf: {
    onmessage: ((ev: { data: unknown }) => Promise<void> | void) | null;
    postMessage: (msg: Record<string, unknown>) => void;
  } = {
    onmessage: null,
    postMessage(msg) {
      posted.push(structuredClone(msg));
    },
  };

  const fakeFetch = async (url: string) => {
    if (url.endsWith(pathA)) {
      await gateA;
      return {
        ok: true,
        async json() {
          return { jobs: { 'job-a': '旧快照独有关键词 alpha' } };
        },
      };
    }
    if (url.endsWith(pathB)) {
      return {
        ok: true,
        async json() {
          return { jobs: { 'job-b': '新快照独有关键词 beta' } };
        },
      };
    }
    return { ok: false, async json() { return {}; } };
  };

  vm.runInNewContext(SEARCH_WORKER_SOURCE, {
    self: workerSelf,
    fetch: fakeFetch,
    Promise,
    Error,
    Object,
    Array,
    String,
    RegExp,
  });

  assert.equal(typeof workerSelf.onmessage, 'function');

  // Start slow init A (reqId=1), then fast init B (reqId=2)
  const initAPromise = Promise.resolve(
    workerSelf.onmessage!({
      data: {
        type: 'init',
        reqId: 1,
        key: 'snap-A',
        origin: 'https://example.test',
        paths: [pathA],
        meta: [{ id: 'job-a', prefix: '旧公司', suffix: '' }],
        requiredIds: ['job-a'],
      },
    }),
  );

  const initBPromise = Promise.resolve(
    workerSelf.onmessage!({
      data: {
        type: 'init',
        reqId: 2,
        key: 'snap-B',
        origin: 'https://example.test',
        paths: [pathB],
        meta: [{ id: 'job-b', prefix: '新公司', suffix: '' }],
        requiredIds: ['job-b'],
      },
    }),
  );

  // Snapshot B finishes first
  await initBPromise;
  assert.deepEqual(posted, [{ type: 'ready', reqId: 2, key: 'snap-B', count: 1 }]);

  // Late snapshot A finishes afterwards -> must NOT overwrite snapshot B or emit ready!
  releaseA();
  await initAPromise;
  assert.equal(posted.length, 1);

  // Querying snapshot B must return B's match, never stale
  await workerSelf.onmessage!({
    data: { type: 'query', reqId: 10, key: 'snap-B', query: 'beta' },
  });
  assert.deepEqual(posted[1], {
    type: 'result',
    reqId: 10,
    key: 'snap-B',
    query: 'beta',
    matchedIds: ['job-b'],
  });

  // Querying an unloaded key still reports stale so the hook can trigger recovery
  await workerSelf.onmessage!({
    data: { type: 'query', reqId: 11, key: 'snap-C', query: 'beta' },
  });
  assert.deepEqual(posted[2], { type: 'stale', reqId: 11, key: 'snap-C' });
});

function createFakeIndexedDb(initialEntries: Record<string, unknown> = {}) {
  const storeData = new Map<string, unknown>(Object.entries(initialEntries));
  const objectStoreNames = {
    contains: (name: string) => name === 'search_shards',
  };
  const makeRequest = <T,>(getValue: () => T) => {
    const req: { result?: T; onsuccess?: () => void; onerror?: () => void } = {};
    queueMicrotask(() => {
      req.result = getValue();
      req.onsuccess?.();
    });
    return req;
  };
  const db = {
    objectStoreNames,
    createObjectStore: () => ({}),
    close: () => {},
    transaction: () => {
      const tx: {
        objectStore: () => unknown;
        oncomplete?: () => void;
        onerror?: () => void;
      } = {
        objectStore: () => ({
          get: (key: string) => makeRequest(() => storeData.get(key)),
          put: (value: unknown, key: string) => {
            storeData.set(key, structuredClone(value));
          },
          delete: (key: string) => {
            storeData.delete(key);
          },
          getAllKeys: () => makeRequest(() => [...storeData.keys()]),
        }),
      };
      // Complete transaction after microtasks for store.get / getAllKeys resolve
      queueMicrotask(() => queueMicrotask(() => tx.oncomplete?.()));
      return tx;
    },
  };
  const indexedDB = {
    open: () => {
      const req: { result?: typeof db; onupgradeneeded?: () => void; onsuccess?: () => void; onerror?: () => void } = {};
      queueMicrotask(() => {
        req.result = db;
        req.onsuccess?.();
      });
      return req;
    },
  };
  return { indexedDB, storeData };
}

await test('search worker caches shards in IndexedDB, heals corrupt cache entries and incrementally extends active->all without refetching active shards', async () => {
  const activeHist = '/job-assets/search-11111111111111111111.json';
  const activeCurr = '/job-assets/search-22222222222222222222.json';
  const expiredHist = '/job-assets/search-33333333333333333333.json';
  const staleOld = '/job-assets/search-deadbeefdeadbeefdead.json';

  const { indexedDB, storeData } = createFakeIndexedDb({
    [activeHist]: { savedAt: 1, jobs: { 'job-act-1': '历史在招正文 cached_hit' } },
    [staleOld]: { savedAt: 1, jobs: { 'stale': 'old' } },
  });

  const posted: Array<Record<string, unknown>> = [];
  const fetched: string[] = [];
  const workerSelf: {
    onmessage: ((ev: { data: unknown }) => Promise<void> | void) | null;
    postMessage: (msg: Record<string, unknown>) => void;
  } = {
    onmessage: null,
    postMessage(msg) {
      posted.push(structuredClone(msg));
    },
  };

  const serverData: Record<string, Record<string, string>> = {
    [activeHist]: { 'job-act-1': '历史在招正文 cached_hit' },
    [activeCurr]: { 'job-act-2': '当月在招正文 fresh_net' },
    [expiredHist]: { 'job-exp-1': '历史已截止正文 archive_only' },
  };

  const fakeFetch = async (url: string) => {
    const path = new URL(url).pathname;
    fetched.push(path);
    const jobs = serverData[path];
    if (!jobs) return { ok: false, async json() { return {}; } };
    return { ok: true, async json() { return { jobs }; } };
  };

  vm.runInNewContext(SEARCH_WORKER_SOURCE, {
    self: workerSelf,
    fetch: fakeFetch,
    indexedDB,
    Promise,
    Error,
    Object,
    Array,
    String,
    RegExp,
    Map,
    Set,
    Date,
    queueMicrotask,
  });

  const meta = [
    { id: 'job-act-1', prefix: '公司甲', suffix: '' },
    { id: 'job-act-2', prefix: '公司乙', suffix: '' },
    { id: 'job-exp-1', prefix: '公司丙', suffix: '' },
  ];

  // 1. Active-only init: activeHist served from IDB (0 network), only activeCurr fetched; staleOld pruned!
  await workerSelf.onmessage!({
    data: {
      type: 'init',
      reqId: 1,
      key: 'snap1|active',
      baseKey: 'snap1',
      origin: 'https://example.test',
      paths: [activeHist, activeCurr],
      keepPaths: [activeHist, activeCurr, expiredHist],
      meta,
      requiredIds: ['job-act-1', 'job-act-2'],
    },
  });
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(fetched, [activeCurr]);
  const ready1 = posted.find((m) => m.type === 'ready' && m.reqId === 1);
  assert.equal(ready1?.count, 3);
  assert.equal(ready1?.cachedCount, 1);
  assert.equal(storeData.has(staleOld), false, 'stale shard must be pruned from IDB');
  assert.equal(storeData.has(activeCurr), true, 'newly fetched shard must be persisted to IDB');

  // Active query hits activeHist & activeCurr, does NOT yet match expired body text
  await workerSelf.onmessage!({
    data: { type: 'query', reqId: 2, key: 'snap1|active', query: 'cached_hit' },
  });
  assert.deepEqual(posted[posted.length - 1]?.matchedIds, ['job-act-1']);
  await workerSelf.onmessage!({
    data: { type: 'query', reqId: 3, key: 'snap1|active', query: 'archive_only' },
  });
  assert.deepEqual(posted[posted.length - 1]?.matchedIds, []);

  // 2. Toggle showExpired -> incremental upgrade on SAME baseKey fetches ONLY expiredHist!
  fetched.length = 0;
  await workerSelf.onmessage!({
    data: {
      type: 'init',
      reqId: 4,
      key: 'snap1|all',
      baseKey: 'snap1',
      origin: 'https://example.test',
      paths: [activeHist, activeCurr, expiredHist],
      keepPaths: [activeHist, activeCurr, expiredHist],
      meta,
      requiredIds: ['job-act-1', 'job-act-2', 'job-exp-1'],
    },
  });
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(fetched, [expiredHist], 'active->all upgrade must only fetch expired shards');
  await workerSelf.onmessage!({
    data: { type: 'query', reqId: 5, key: 'snap1|all', query: 'archive_only' },
  });
  assert.deepEqual(posted[posted.length - 1]?.matchedIds, ['job-exp-1']);
  await workerSelf.onmessage!({
    data: { type: 'query', reqId: 6, key: 'snap1|all', query: 'fresh_net' },
  });
  assert.deepEqual(posted[posted.length - 1]?.matchedIds, ['job-act-2']);

  // 3. Corrupt/truncated cached shard self-heals by bypassing IDB once and refetching from network
  storeData.set(activeHist, { savedAt: 1, jobs: {} }); // truncated: missing job-act-1
  fetched.length = 0;
  await workerSelf.onmessage!({
    data: {
      type: 'init',
      reqId: 7,
      key: 'snap2|active',
      baseKey: 'snap2',
      origin: 'https://example.test',
      paths: [activeHist, activeCurr],
      keepPaths: [activeHist, activeCurr],
      meta: meta.slice(0, 2),
      requiredIds: ['job-act-1', 'job-act-2'],
    },
  });
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(fetched.sort(), [activeCurr, activeHist].sort(), 'corrupt cache triggers full network self-heal');
  const readyHeal = posted.find((m) => m.type === 'ready' && m.reqId === 7);
  assert.equal(readyHeal?.count, 2);
  assert.deepEqual(
    (storeData.get(activeHist) as { jobs: Record<string, string> })?.jobs,
    serverData[activeHist],
    'healed shard must overwrite corrupt IDB entry',
  );
});

await test('search worker rolling pool keeps hot shard first, caps concurrency at 4, and preserves last-shard-wins duplicate precedence', async () => {
  const paths = Array.from({ length: 7 }, (_, i) => `/job-assets/search-${String(i).repeat(20)}.json`);
  const order: string[] = [];
  let inFlight = 0;
  let maxInFlight = 0;
  const posted: Array<Record<string, unknown>> = [];
  const workerSelf: {
    onmessage: ((ev: { data: unknown }) => Promise<void> | void) | null;
    postMessage: (msg: Record<string, unknown>) => void;
  } = {
    onmessage: null,
    postMessage(msg) {
      posted.push(structuredClone(msg));
    },
  };

  const fakeFetch = async (url: string) => {
    const p = new URL(url).pathname;
    order.push(p);
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    const idx = paths.indexOf(p);
    await new Promise((r) => setTimeout(r, idx === 1 ? 35 : 5));
    inFlight -= 1;
    return {
      ok: true,
      async json() {
        if (idx === 0) return { jobs: { 'dup-id': 'early_value', 'id-0': 'hot_token' } };
        if (idx === 6) return { jobs: { 'dup-id': 'later_wins_value', 'id-6': 'tail_token' } };
        return { jobs: { [`id-${idx}`]: `shard_${idx}` } };
      },
    };
  };

  vm.runInNewContext(SEARCH_WORKER_SOURCE, {
    self: workerSelf,
    fetch: fakeFetch,
    Promise,
    Error,
    Object,
    Array,
    String,
    RegExp,
    URL,
  });

  const meta = [
    { id: 'dup-id', prefix: '企业A', suffix: '' },
    { id: 'id-0', prefix: '企业0', suffix: '' },
    { id: 'id-6', prefix: '企业6', suffix: '' },
  ];
  await workerSelf.onmessage!({
    data: {
      type: 'init',
      reqId: 1,
      key: 'pool-snap',
      origin: 'https://example.test',
      paths,
      meta,
      requiredIds: ['dup-id', 'id-0', 'id-6'],
    },
  });

  assert.equal(order[0], paths[0], 'hot shard must fetch first');
  assert.ok(maxInFlight <= 4, `expected <=4 concurrent fetches, got ${maxInFlight}`);
  await workerSelf.onmessage!({ data: { type: 'query', reqId: 2, key: 'pool-snap', query: 'later_wins_value' } });
  assert.deepEqual(posted.at(-1)?.matchedIds, ['dup-id']);
  await workerSelf.onmessage!({ data: { type: 'query', reqId: 3, key: 'pool-snap', query: 'early_value' } });
  assert.deepEqual(posted.at(-1)?.matchedIds, []);
});
