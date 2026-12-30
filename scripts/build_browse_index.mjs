// No npm packages or network requests: uses the exact frontend domain logic.
import { readFileSync, writeFileSync, renameSync, mkdirSync, realpathSync, readdirSync, lstatSync, unlinkSync } from 'node:fs';
import { resolve, relative, isAbsolute, dirname } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';
import { performance } from 'node:perf_hooks';
import { projectBrowsingJobs, validateBrowsingJob } from '../lib/browse-index.ts';
import { compareJobsByNewest, isExpired } from '../lib/jobs.ts';

const hash = (buffer) => createHash('sha256').update(buffer).digest('hex');
const limit = 25 * 1024 * 1024;
const DEFAULT_SHARD_BUDGET = 4 * 1024 * 1024;
const STABLE_BUCKET_TARGET = 3.5 * 1024 * 1024;
const HOT_SHARD_BUDGET = 256 * 1024;
const previewCities = ['济南', '青岛', '北京', '成都'];
const cityPreviewLimit = 120;
const assetPattern = /^\/job-assets\/(?:index|search)-([a-f0-9]{20})\.json$/;
const managedAssetPattern = /^\/job-assets\/(?:detail-[0-9a-f]{2,20}|search|index|coverage)-[0-9a-f]{20}\.json$/;
const within = (root, path) => { const rel = relative(root, path); return !isAbsolute(rel) && rel !== '..' && !rel.startsWith('..\\') && !rel.startsWith('../'); };

export function splitRows(rows, firstBudget = DEFAULT_SHARD_BUDGET) {
  const batches = []; let batch = [], size = 32, budget = firstBudget;
  for (const row of rows) {
    const length = Buffer.byteLength(JSON.stringify(row)) + 1;
    if (batch.length && size + length > budget) { batches.push(batch); batch = []; size = 32; budget = DEFAULT_SHARD_BUDGET; }
    batch.push(row); size += length;
  }
  if (batch.length) batches.push(batch);
  return batches;
}

function recentMonthCutoff(snapshotNow, keepMonths = 12) {
  const d = new Date(snapshotNow + 8 * 3600000);
  let year = d.getUTCFullYear();
  let month = d.getUTCMonth() + 1 - (keepMonths - 1);
  while (month <= 0) {
    month += 12;
    year -= 1;
  }
  return `${year}-${String(month).padStart(2, '0')}`;
}

function stableMonthKey(job, archiveBeforeMonth = '') {
  const raw = String(job.published_at || job.first_seen_at || job.updated_at || '').trim();
  const match = raw.match(/^(\d{4}-\d{2})/);
  if (!match) return 'archive';
  if (archiveBeforeMonth && match[1] < archiveBeforeMonth) return 'archive';
  return match[1];
}

function compareBucketKeysDesc(a, b) {
  if (a === b) return 0;
  if (a === 'archive') return 1;
  if (b === 'archive') return -1;
  return b.localeCompare(a);
}

function stableHashSlot(id, bucketCount) {
  const hex = String(id || '').slice(0, 8);
  const parsed = Number.parseInt(hex, 16);
  const num = Number.isFinite(parsed)
    ? parsed
    : Number.parseInt(hash(String(id || '')).slice(0, 8), 16);
  return num % bucketCount;
}

/**
 * Partition browsing rows into a small recent hot shard (for instant progressive preview)
 * plus deterministic month-based historical buckets (sub-sharded by stable job ID hash
 * only when a single month exceeds the target shard size). Adding new jobs or editing a
 * single historical job only changes the affected bucket(s) instead of shifting every shard.
 */
export function partitionStableBrowseBatches(orderedJobs, snapshotNow) {
  if (!orderedJobs.length) return [];
  const currentMonth = new Date(snapshotNow + 8 * 3600000).toISOString().slice(0, 7);
  const archiveBeforeMonth = recentMonthCutoff(snapshotNow, 12);
  const hotBatch = [];
  let hotBytes = 32;
  const bucketMap = new Map();

  for (const job of orderedJobs) {
    const month = stableMonthKey(job, archiveBeforeMonth);
    const rowBytes = Buffer.byteLength(JSON.stringify(job)) + 1;
    // Only pull hot-shard rows from the active month so newly added jobs never push
    // older historical-month rows across bucket boundaries.
    if (month === currentMonth && hotBytes + rowBytes <= HOT_SHARD_BUDGET) {
      hotBatch.push(job);
      hotBytes += rowBytes;
      continue;
    }
    let list = bucketMap.get(month);
    if (!list) {
      list = [];
      bucketMap.set(month, list);
    }
    list.push(job);
  }

  // Fallback if the active month has no rows (e.g. archived test fixtures): keep a small
  // first preview shard from the newest bucket only.
  const monthsDesc = [...bucketMap.keys()].sort(compareBucketKeysDesc);
  if (!hotBatch.length && monthsDesc.length) {
    const newestMonth = monthsDesc[0];
    const newestRows = bucketMap.get(newestMonth);
    const keepInBucket = [];
    for (const job of newestRows) {
      const rowBytes = Buffer.byteLength(JSON.stringify(job)) + 1;
      if (hotBatch.length === 0 || hotBytes + rowBytes <= HOT_SHARD_BUDGET) {
        hotBatch.push(job);
        hotBytes += rowBytes;
      } else {
        keepInBucket.push(job);
      }
    }
    if (keepInBucket.length) bucketMap.set(newestMonth, keepInBucket);
    else bucketMap.delete(newestMonth);
  }

  const batches = [];
  if (hotBatch.length) batches.push(hotBatch);

  for (const month of [...bucketMap.keys()].sort(compareBucketKeysDesc)) {
    const rows = bucketMap.get(month);
    // Sort deterministically by ID within each stable historical bucket so bucket hashes
    // never depend on volatile upstream ordering.
    rows.sort((a, b) => String(a.id).localeCompare(String(b.id)));
    let totalBytes = 32;
    for (const row of rows) totalBytes += Buffer.byteLength(JSON.stringify(row)) + 1;
    if (totalBytes <= DEFAULT_SHARD_BUDGET) {
      batches.push(rows);
      continue;
    }
    // Power-of-two deterministic sub-bucketing by ID keeps each sub-shard independent
    // when a single historical job is edited or withdrawn.
    const rawSubCount = Math.ceil(totalBytes / STABLE_BUCKET_TARGET);
    let subCount = 1;
    while (subCount < rawSubCount) subCount *= 2;
    const subBuckets = Array.from({ length: subCount }, () => []);
    for (const row of rows) {
      subBuckets[stableHashSlot(row.id, subCount)].push(row);
    }
    for (const sub of subBuckets) {
      if (!sub.length) continue;
      for (const part of splitRows(sub, DEFAULT_SHARD_BUDGET)) batches.push(part);
    }
  }
  return batches;
}

export function buildBrowseIndex(directory) {
  const started = performance.now(), root = realpathSync(directory);
  const read = (name) => {
    const path = realpathSync(resolve(root, name));
    if (!within(root, path)) throw Error('Snapshot path escaped input directory');
    return readFileSync(path);
  };
  const indexBytes = read('jobs.json'), snapshot = JSON.parse(indexBytes), manifest = JSON.parse(read('snapshot-manifest.json'));
  if (hash(indexBytes) !== manifest.index_sha256) throw Error('Snapshot manifest mismatch');
  if (![2, 3].includes(snapshot.schema_version) || !Array.isArray(snapshot.jobs)) throw Error('Unsupported canonical snapshot');
  const loadAsset = (path) => {
    const match = typeof path === 'string' && path.match(assetPattern);
    if (!match) throw Error('Invalid canonical asset path');
    const buffer = read(path.slice(1));
    if (buffer.length > limit || hash(buffer).slice(0, 20) !== match[1]) throw Error('Canonical asset missing or corrupt');
    return JSON.parse(buffer);
  };
  const rows = snapshot.index_shards?.length ? snapshot.index_shards.flatMap((path) => {
    const part = loadAsset(path);
    if (!Array.isArray(part.jobs)) throw Error('Invalid canonical index');
    return part.jobs;
  }) : snapshot.jobs;
  if (!rows.length || new Set(rows.map((j) => j.id)).size !== rows.length ||
      (snapshot.index_shards?.length && rows.length !== snapshot.index_count)) throw Error('Canonical index incomplete');
  const canonicalSearchPaths = [snapshot.search_url, ...(snapshot.search_shards || [])];
  const canonicalSearchParts = canonicalSearchPaths.map((path) => {
    const part = loadAsset(path);
    if (!part.jobs || Array.isArray(part.jobs) || typeof part.jobs !== 'object') throw Error('Invalid canonical search');
    return { path, jobs: part.jobs };
  });
  const search = Object.assign({}, ...canonicalSearchParts.map((part) => part.jobs));
  if (rows.some((row) => typeof search[row.id] !== 'string')) throw Error('Canonical search incomplete');
  // The already-loaded canonical search assets contain the complete source
  // text. Extract introductions/responsibilities offline, without fetching
  // detail shards on first render or changing canonical filter/search fields.
  const { jobs, excerpts } = projectBrowsingJobs(rows, search);
  jobs.forEach(validateBrowsingJob);
  const parsedGenAt = Date.parse(snapshot.generated_at || '');
  const snapshotNow = Number.isFinite(parsedGenAt) ? parsedGenAt : Date.now();
  const orderedJobs = jobs.slice().sort((a, b) => compareJobsByNewest(a, b, snapshotNow));
  mkdirSync(resolve(root, 'job-assets'), { recursive: true });
  if (!within(root, realpathSync(resolve(root, 'job-assets')))) throw Error('Asset directory escaped input directory');
  const atomic = (name, bytes) => {
    const target = resolve(root, name), temporary = target + `.tmp-${process.pid}`;
    if (!within(root, realpathSync(dirname(target)))) throw Error('Output directory escaped input');
    writeFileSync(temporary, bytes); renameSync(temporary, target);
  };
  const asset = (kind, payload) => {
    const bytes = JSON.stringify(payload);
    if (Buffer.byteLength(bytes) > limit) throw Error('Browsing asset exceeds 25 MiB');
    const path = `/job-assets/${kind}-${hash(bytes).slice(0, 20)}.json`;
    atomic(path.slice(1), bytes); return path;
  };
  const cityPreviewShards = {};
  const previews = new Map(previewCities.map(city => [city, []]));
  const remainingJobs = [];
  for (const job of orderedJobs) {
    const city = job.kind !== '宣讲会' && !isExpired(job, snapshotNow) &&
      !job.listing_facts?.selection_notice && previewCities.find(name =>
        previews.get(name).length < cityPreviewLimit && job.cities?.includes(name));
    if (city) previews.get(city).push(job);
    else remainingJobs.push(job);
  }
  const shards = partitionStableBrowseBatches(remainingJobs, snapshotNow).map(batch => asset('index', { jobs: batch }));
  for (const [city, batch] of previews) {
    if (!batch.length) continue;
    const paths = splitRows(batch, 256 * 1024).map(part => asset('index', { jobs: part }));
    cityPreviewShards[city] = paths;
    shards.push(...paths);
  }
  // Classify canonical search shards zero-copy into active vs expired groups,
  // and keep supplements separated so default (non-expired) searches never fetch
  // expired shards while preserving 100% full-text + excerpt recall.
  const activeJobIdSet = new Set();
  const expiredJobIdSet = new Set();
  for (const job of orderedJobs) {
    if (isExpired(job, snapshotNow)) expiredJobIdSet.add(job.id);
    else activeJobIdSet.add(job.id);
  }
  const activeCanonicalSearch = [];
  const expiredCanonicalSearch = [];
  const rescuedActiveIds = new Set();
  for (const { path, jobs: shardJobs } of canonicalSearchParts) {
    let activeCount = 0;
    let expiredCount = 0;
    const activeIdsInShard = [];
    for (const id of Object.keys(shardJobs)) {
      if (activeJobIdSet.has(id)) {
        activeCount += 1;
        activeIdsInShard.push(id);
      } else if (expiredJobIdSet.has(id)) {
        expiredCount += 1;
      }
    }
    if (activeCount === 0) {
      expiredCanonicalSearch.push(path);
    } else if (activeCount <= 25 && expiredCount >= 100) {
      expiredCanonicalSearch.push(path);
      for (const id of activeIdsInShard) rescuedActiveIds.add(id);
    } else {
      activeCanonicalSearch.push(path);
    }
  }
  const activeSupplements = [];
  const expiredSupplements = [];
  for (const job of orderedJobs) {
    const baseText = search[job.id];
    const missingExcerpt = !baseText.includes(excerpts[job.id]);
    const fullText = missingExcerpt ? `${baseText}\n${excerpts[job.id]}` : baseText;
    if (activeJobIdSet.has(job.id)) {
      if (missingExcerpt || rescuedActiveIds.has(job.id)) {
        activeSupplements.push([job.id, fullText]);
      }
    } else if (missingExcerpt) {
      expiredSupplements.push([job.id, fullText]);
    }
  }
  const activeSuppPaths = splitRows(activeSupplements).map((batch) =>
    asset('search', { jobs: Object.fromEntries(batch) }),
  );
  const expiredSuppPaths = splitRows(expiredSupplements).map((batch) =>
    asset('search', { jobs: Object.fromEntries(batch) }),
  );
  const activeSearchShards = [...activeCanonicalSearch, ...activeSuppPaths];
  const expiredSearchShards = [...expiredCanonicalSearch, ...expiredSuppPaths];
  // Supplements always come after canonical shards so overlay excerpts win in full-union loads.
  const searchShards = [
    ...activeCanonicalSearch,
    ...expiredCanonicalSearch,
    ...activeSuppPaths,
    ...expiredSuppPaths,
  ];
  const next = {
    ...snapshot,
    browse_index: {
      version: 2,
      count: jobs.length,
      shards,
      search_shards: searchShards,
      active_search_shards: activeSearchShards,
      expired_search_shards: expiredSearchShards,
      city_preview_shards: cityPreviewShards,
    },
  };
  const bytes = JSON.stringify(next);
  // All immutable assets exist before publishing the entry point. Canonical
  // index/detail/search paths and collection timestamps remain unchanged.
  atomic('jobs.json', bytes);
  atomic('snapshot-manifest.json', JSON.stringify({ ...manifest, index_sha256: hash(bytes) }));
  const referenced = new Set([
    ...Object.values(next.detail_shards || {}),
    next.search_url,
    ...(next.index_shards || []),
    ...(next.search_shards || []),
    next.coverage_url,
    ...(next.browse_index?.shards || []),
    ...(next.browse_index?.search_shards || []),
    ...(next.browse_index?.active_search_shards || []),
    ...(next.browse_index?.expired_search_shards || []),
  ].filter((path) => typeof path === 'string'));
  const assetsDir = realpathSync(resolve(root, 'job-assets'));
  if (within(root, assetsDir)) {
    for (const name of readdirSync(assetsDir)) {
      const rel = `/job-assets/${name}`;
      if (!managedAssetPattern.test(rel) || referenced.has(rel)) continue;
      const candidate = resolve(assetsDir, name);
      if (lstatSync(candidate).isSymbolicLink()) continue;
      if (within(assetsDir, realpathSync(candidate))) unlinkSync(candidate);
    }
  }
  return { canonical_records: rows.length, browsing_records: jobs.length, shards: shards.length,
    seconds: Number(((performance.now() - started) / 1000).toFixed(3)), network_requests: 0 };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const args = process.argv.slice(2);
  if (args.length !== 2 || args[0] !== '--public-dir') throw Error('Usage: node --experimental-strip-types scripts/build_browse_index.mjs --public-dir DIR');
  console.log(JSON.stringify(buildBrowseIndex(args[1])));
}
