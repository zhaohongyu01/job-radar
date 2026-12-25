import type { Job } from './jobs.ts';
import { effectiveEventCity, effectiveJobSectors, employerBrand } from './jobs.ts';

export interface SearchMetaEntry {
  id: string;
  prefix: string;
  suffix: string;
}

/**
 * Exact two-part split of `buildJobSearchText(j, extraSearchText)`:
 * `[prefix, extraSearchText ?? j.search_text ?? '', suffix].join(' ').toLowerCase()`
 * produces the exact same searchable string as `buildJobSearchText`, so full-text
 * matching off the main thread has 0% recall loss.
 */
export function extractJobSearchMeta(j: Job): SearchMetaEntry {
  const prefix = [
    j.title,
    j.company,
    employerBrand(j.source_id),
    ...(j.talk_events?.map(
      (event) => `${effectiveEventCity(event) ?? ''} ${event.school} ${event.venue} ${event.date}`,
    ) ?? []),
    j.card_summary ? '' : j.excerpt,
    j.education,
    ...(j.directions ?? []),
    ...effectiveJobSectors(j),
    ...(j.location_evidence ?? []),
    ...(j.sample_positions ?? []),
    ...(j.majors ?? []),
    ...(j.positions?.map((p) => `${p.name} ${(p.majors ?? []).join(' ')} ${p.city ?? ''}`) ?? []),
  ]
    .join(' ')
    .toLowerCase();

  return {
    id: j.id,
    prefix,
    suffix: (j.body ?? '').toLowerCase(),
  };
}

export function normalizeSearchKeywords(query: string): string[] {
  return query.trim().toLowerCase().split(/\s+/).filter(Boolean);
}

/**
 * Check whether every term in `prev` is a substring of at least one term in `next`.
 * When true, `match(next)` is mathematically guaranteed to be a subset of `match(prev)`,
 * allowing incremental narrowing with zero false negatives.
 */
export function isQueryNarrowing(prev: readonly string[], next: readonly string[]): boolean {
  if (!prev.length || !next.length) return false;
  return prev.every((oldTerm) => next.some((newTerm) => newTerm.includes(oldTerm)));
}

/**
 * Single-copy flat full-text search engine with lossless incremental narrowing.
 * Used directly in Node tests / fallback mode and mirrored identically inside the Web Worker.
 */
export class JobSearchIndexEngine {
  private readonly ids: string[];
  private readonly docs: string[];
  private lastKeywords: string[] = [];
  private lastIndices: number[] | null = null;

  constructor(metaEntries: readonly SearchMetaEntry[], rawIndex: Record<string, string>) {
    this.ids = [];
    this.docs = [];
    for (let i = 0; i < metaEntries.length; i++) {
      const entry = metaEntries[i];
      const extra = (rawIndex[entry.id] ?? '').toLowerCase();
      this.ids.push(entry.id);
      this.docs.push(`${entry.prefix} ${extra} ${entry.suffix}`);
    }
  }

  get size(): number {
    return this.ids.length;
  }

  search(query: string): Set<string> {
    const keywords = normalizeSearchKeywords(query);
    if (!keywords.length) {
      return new Set(this.ids);
    }
    const candidateIndices =
      this.lastIndices !== null && isQueryNarrowing(this.lastKeywords, keywords)
        ? this.lastIndices
        : null;

    const matchedIndices: number[] = [];
    const matchedIds = new Set<string>();
    const kwCount = keywords.length;

    if (candidateIndices !== null) {
      for (let ci = 0; ci < candidateIndices.length; ci++) {
        const idx = candidateIndices[ci];
        const doc = this.docs[idx];
        let ok = true;
        for (let k = 0; k < kwCount; k++) {
          if (!doc.includes(keywords[k])) {
            ok = false;
            break;
          }
        }
        if (ok) {
          matchedIndices.push(idx);
          matchedIds.add(this.ids[idx]);
        }
      }
    } else {
      for (let idx = 0; idx < this.docs.length; idx++) {
        const doc = this.docs[idx];
        let ok = true;
        for (let k = 0; k < kwCount; k++) {
          if (!doc.includes(keywords[k])) {
            ok = false;
            break;
          }
        }
        if (ok) {
          matchedIndices.push(idx);
          matchedIds.add(this.ids[idx]);
        }
      }
    }

    this.lastKeywords = keywords;
    this.lastIndices = matchedIndices;
    return matchedIds;
  }
}

/**
 * Self-contained off-main-thread full-text search Web Worker source.
 * - Caches immutable content-addressed search shards in IndexedDB (`job-radar-search-shards-v1`)
 *   so returning visitors only fetch the 1-2 changed current-month shards (~1-2 MiB instead of 23+ MiB).
 * - Self-heals corrupt/truncated cached shards by bypassing IDB once and refetching from network.
 * - Supports incremental scope expansion (`active` -> `all` when toggling `showExpired`) in-place
 *   without re-fetching or re-reading already hydrated active shards.
 * - Guards against out-of-order snapshot initializations via `latestInitReqId`, emits per-batch
 *   progress updates, and runs exact multi-term substring search with lossless incremental narrowing.
 */
export const SEARCH_WORKER_SOURCE = `
const PATH_RE = /^\\/job-assets\\/search-[0-9a-f]{20}\\.json$/;
const IDB_NAME = 'job-radar-search-shards-v1';
const IDB_VERSION = 1;
const IDB_STORE = 'search_shards';

let ids = [];
let docs = [];
let idToIndex = new Map();
let pendingMeta = new Map();
let loadedPaths = new Set();
let loadedBaseKey = '';
let loadedKey = '';
let latestInitReqId = 0;
let lastKeywords = [];
let lastIndices = null;

function isNarrowing(prev, next) {
  if (!prev.length || !next.length) return false;
  for (let i = 0; i < prev.length; i++) {
    const oldTerm = prev[i];
    let covered = false;
    for (let j = 0; j < next.length; j++) {
      if (next[j].includes(oldTerm)) { covered = true; break; }
    }
    if (!covered) return false;
  }
  return true;
}

function isValidShardMap(jobs) {
  return Boolean(jobs && !Array.isArray(jobs) && typeof jobs === 'object');
}

function openSearchDb() {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') {
      reject(new Error('IDB unavailable'));
      return;
    }
    const req = indexedDB.open(IDB_NAME, IDB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(IDB_STORE)) {
        db.createObjectStore(IDB_STORE);
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('IDB open failed'));
  });
}

async function readCachedShards(paths) {
  const hits = new Map();
  if (!paths.length || typeof indexedDB === 'undefined') return hits;
  try {
    const db = await openSearchDb();
    try {
      if (!db.objectStoreNames.contains(IDB_STORE)) return hits;
      await new Promise((resolve, reject) => {
        const tx = db.transaction(IDB_STORE, 'readonly');
        const store = tx.objectStore(IDB_STORE);
        for (let i = 0; i < paths.length; i++) {
          const p = paths[i];
          const req = store.get(p);
          req.onsuccess = () => {
            const payload = req.result;
            if (payload && isValidShardMap(payload.jobs)) {
              hits.set(p, payload.jobs);
            }
          };
        }
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
    } finally {
      db.close();
    }
  } catch {
    return new Map();
  }
  return hits;
}

async function writeCachedShards(entries, keepPaths) {
  if ((!entries.length && (!keepPaths || !keepPaths.length)) || typeof indexedDB === 'undefined') return;
  try {
    const db = await openSearchDb();
    try {
      if (!db.objectStoreNames.contains(IDB_STORE)) return;
      const keep = keepPaths && keepPaths.length ? new Set(keepPaths) : null;
      await new Promise((resolve, reject) => {
        const tx = db.transaction(IDB_STORE, 'readwrite');
        const store = tx.objectStore(IDB_STORE);
        const now = Date.now();
        for (let i = 0; i < entries.length; i++) {
          const pair = entries[i];
          if (pair && pair[0] && isValidShardMap(pair[1])) {
            store.put({ savedAt: now, jobs: pair[1] }, pair[0]);
          }
        }
        if (keep) {
          const keysReq = store.getAllKeys();
          keysReq.onsuccess = () => {
            const keys = keysReq.result || [];
            for (let i = 0; i < keys.length; i++) {
              const key = keys[i];
              if (typeof key === 'string' && !keep.has(key)) {
                store.delete(key);
              }
            }
          };
        }
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
    } finally {
      db.close();
    }
  } catch {
    // Quota or private-browsing IndexedDB restrictions degrade silently.
  }
}

async function fetchPartsWithCache(origin, paths, bypassCache, reqId, key, baseLoadedCount, totalCount) {
  for (let i = 0; i < paths.length; i++) {
    if (!PATH_RE.test(paths[i])) throw new Error('数据分片地址异常。');
  }
  const byPath = new Map();
  const newlyFetched = [];
  let cachedCount = 0;

  if (!bypassCache && paths.length > 0) {
    const cached = await readCachedShards(paths);
    if (reqId !== latestInitReqId) return null;
    for (let i = 0; i < paths.length; i++) {
      const p = paths[i];
      const hit = cached.get(p);
      if (hit) {
        byPath.set(p, hit);
        cachedCount += 1;
      }
    }
    if (cachedCount > 0 && totalCount > 1) {
      self.postMessage({
        type: 'progress',
        reqId,
        key,
        loaded: baseLoadedCount + cachedCount,
        total: totalCount,
        cached: cachedCount,
      });
    }
  }

  const missing = [];
  for (let i = 0; i < paths.length; i++) {
    if (!byPath.has(paths[i])) missing.push(paths[i]);
  }

  let offset = 0;
  while (offset < missing.length) {
    const batchSize = (offset === 0 && missing.length > 1) ? 1 : 4;
    const slice = missing.slice(offset, offset + batchSize);
    const batch = await Promise.all(slice.map(async (path) => {
      const res = await fetch(origin + path, { cache: 'force-cache' });
      if (!res.ok) throw new Error('数据分片读取失败，请刷新重试。');
      const part = await res.json();
      if (!part || !isValidShardMap(part.jobs)) {
        throw new Error('全文索引格式异常。');
      }
      return [path, part.jobs];
    }));
    if (reqId !== latestInitReqId) return null;
    for (let i = 0; i < batch.length; i++) {
      byPath.set(batch[i][0], batch[i][1]);
      newlyFetched.push(batch[i]);
    }
    offset += batchSize;
    if (totalCount > 1) {
      self.postMessage({
        type: 'progress',
        reqId,
        key,
        loaded: baseLoadedCount + byPath.size,
        total: totalCount,
        cached: cachedCount,
      });
    }
  }

  const orderedJobs = [];
  for (let i = 0; i < paths.length; i++) {
    orderedJobs.push(byPath.get(paths[i]));
  }
  return { orderedJobs, newlyFetched, cachedCount };
}

function runQuery(query) {
  const keywords = String(query || '').trim().toLowerCase().split(/\\s+/).filter(Boolean);
  if (!keywords.length) return ids.slice();
  const candidates = (lastIndices !== null && isNarrowing(lastKeywords, keywords)) ? lastIndices : null;
  const matchedIndices = [];
  const matchedIds = [];
  const kwLen = keywords.length;
  if (candidates !== null) {
    for (let ci = 0; ci < candidates.length; ci++) {
      const idx = candidates[ci];
      const doc = docs[idx];
      let ok = true;
      for (let k = 0; k < kwLen; k++) {
        if (!doc.includes(keywords[k])) { ok = false; break; }
      }
      if (ok) { matchedIndices.push(idx); matchedIds.push(ids[idx]); }
    }
  } else {
    for (let idx = 0; idx < docs.length; idx++) {
      const doc = docs[idx];
      let ok = true;
      for (let k = 0; k < kwLen; k++) {
        if (!doc.includes(keywords[k])) { ok = false; break; }
      }
      if (ok) { matchedIndices.push(idx); matchedIds.push(ids[idx]); }
    }
  }
  lastKeywords = keywords;
  lastIndices = matchedIndices;
  return matchedIds;
}

self.onmessage = async (event) => {
  const msg = event.data;
  if (!msg) return;
  if (msg.type === 'init') {
    const { reqId, key, origin, paths, meta, requiredIds } = msg;
    const baseKey = msg.baseKey || '';
    const keepPaths = Array.isArray(msg.keepPaths) ? msg.keepPaths : paths;
    const initialBypassCache = Boolean(msg.bypassCache);
    latestInitReqId = reqId;
    try {
      const pathSet = new Set(paths);
      let canExtend = Boolean(
        !initialBypassCache &&
        baseKey &&
        baseKey === loadedBaseKey &&
        ids.length === meta.length &&
        loadedPaths.size > 0,
      );
      if (canExtend) {
        for (const p of loadedPaths) {
          if (!pathSet.has(p)) {
            canExtend = false;
            break;
          }
        }
      }

      if (canExtend) {
        const deltaPaths = paths.filter((p) => !loadedPaths.has(p));
        let attemptBypass = false;
        let resolvedDelta = null;
        while (true) {
          const fetched = await fetchPartsWithCache(
            origin,
            deltaPaths,
            attemptBypass,
            reqId,
            key,
            loadedPaths.size,
            paths.length,
          );
          if (!fetched || reqId !== latestInitReqId) return;
          const deltaRaw = Object.assign({}, ...fetched.orderedJobs);
          let missingReq = false;
          for (let i = 0; i < requiredIds.length; i++) {
            const rid = requiredIds[i];
            const idx = idToIndex.get(rid);
            if (idx === undefined) {
              if (typeof deltaRaw[rid] !== 'string') { missingReq = true; break; }
            } else if (pendingMeta.has(idx) && typeof deltaRaw[rid] !== 'string') {
              missingReq = true;
              break;
            }
          }
          if (!missingReq) {
            resolvedDelta = { fetched, deltaRaw };
            break;
          }
          if (fetched.cachedCount > 0 && !attemptBypass) {
            attemptBypass = true;
            continue;
          }
          // Fall through to full reload if incremental extension somehow missed a required ID
          resolvedDelta = null;
          break;
        }

        if (resolvedDelta) {
          const { fetched, deltaRaw } = resolvedDelta;
          for (const [idx, entry] of pendingMeta.entries()) {
            const extra = deltaRaw[ids[idx]];
            if (typeof extra === 'string') {
              docs[idx] = entry.prefix + ' ' + extra.toLowerCase() + ' ' + entry.suffix;
              pendingMeta.delete(idx);
            }
          }
          for (let i = 0; i < deltaPaths.length; i++) loadedPaths.add(deltaPaths[i]);
          loadedKey = key;
          lastKeywords = [];
          lastIndices = null;
          void writeCachedShards(fetched.newlyFetched, keepPaths);
          const readyMsg = { type: 'ready', reqId, key, count: ids.length };
          if (fetched.cachedCount > 0) readyMsg.cachedCount = fetched.cachedCount;
          self.postMessage(readyMsg);
          return;
        }
      }

      let attemptBypass = initialBypassCache;
      let resolved = null;
      while (true) {
        const fetched = await fetchPartsWithCache(
          origin,
          paths,
          attemptBypass,
          reqId,
          key,
          0,
          paths.length,
        );
        if (!fetched || reqId !== latestInitReqId) return;
        const raw = Object.assign({}, ...fetched.orderedJobs);
        let missingReq = false;
        for (let i = 0; i < requiredIds.length; i++) {
          if (typeof raw[requiredIds[i]] !== 'string') {
            missingReq = true;
            break;
          }
        }
        if (!missingReq) {
          resolved = { fetched, raw };
          break;
        }
        if (fetched.cachedCount > 0 && !attemptBypass) {
          attemptBypass = true;
          continue;
        }
        const err = new Error('全文索引不完整，请点击刷新重试。');
        err.code = 'incomplete';
        throw err;
      }

      if (reqId !== latestInitReqId) return;
      const { fetched, raw } = resolved;
      const nextIds = [];
      const nextDocs = [];
      const nextIdToIndex = new Map();
      const nextPendingMeta = new Map();
      for (let i = 0; i < meta.length; i++) {
        const entry = meta[i];
        const rawVal = raw[entry.id];
        nextIds.push(entry.id);
        nextIdToIndex.set(entry.id, i);
        if (typeof rawVal === 'string') {
          nextDocs.push(entry.prefix + ' ' + rawVal.toLowerCase() + ' ' + entry.suffix);
        } else {
          nextDocs.push(entry.prefix + '  ' + entry.suffix);
          nextPendingMeta.set(i, { prefix: entry.prefix, suffix: entry.suffix });
        }
      }
      ids = nextIds;
      docs = nextDocs;
      idToIndex = nextIdToIndex;
      pendingMeta = nextPendingMeta;
      loadedPaths = new Set(paths);
      loadedBaseKey = baseKey;
      loadedKey = key;
      lastKeywords = [];
      lastIndices = null;
      void writeCachedShards(fetched.newlyFetched, keepPaths);
      const readyMsg = { type: 'ready', reqId, key, count: ids.length };
      if (fetched.cachedCount > 0) readyMsg.cachedCount = fetched.cachedCount;
      self.postMessage(readyMsg);
    } catch (err) {
      if (reqId !== latestInitReqId) return;
      self.postMessage({
        type: 'error',
        reqId,
        key,
        code: (err && err.code) ? err.code : 'error',
        message: (err && err.message) ? err.message : '全文索引读取失败',
      });
    }
    return;
  }
  if (msg.type === 'query') {
    const { reqId, key, query } = msg;
    if (key !== loadedKey) {
      self.postMessage({ type: 'stale', reqId, key });
      return;
    }
    const matchedIds = runQuery(query);
    self.postMessage({ type: 'result', reqId, key, query, matchedIds });
  }
};
`;
