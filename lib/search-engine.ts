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
 * Fetches & parses all search shards inside the worker, stores a single flat lowercase
 * document array (halving peak RAM vs keeping both raw searchIndex + Map on main thread),
 * guards against out-of-order snapshot initializations via `latestInitReqId`,
 * and runs exact multi-term substring search with lossless incremental narrowing.
 */
export const SEARCH_WORKER_SOURCE = `
const PATH_RE = /^\\/job-assets\\/search-[0-9a-f]{20}\\.json$/;
let ids = [];
let docs = [];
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

async function fetchParts(origin, paths) {
  const parts = [];
  for (let offset = 0; offset < paths.length; offset += 4) {
    const slice = paths.slice(offset, offset + 4);
    const batch = await Promise.all(slice.map(async (path) => {
      if (!PATH_RE.test(path)) throw new Error('数据分片地址异常。');
      const res = await fetch(origin + path, { cache: 'force-cache' });
      if (!res.ok) throw new Error('数据分片读取失败，请刷新重试。');
      return await res.json();
    }));
    parts.push(...batch);
  }
  return parts;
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
    latestInitReqId = reqId;
    try {
      const parts = await fetchParts(origin, paths);
      if (reqId !== latestInitReqId) return;
      for (let i = 0; i < parts.length; i++) {
        const part = parts[i];
        if (!part || !part.jobs || Array.isArray(part.jobs) || typeof part.jobs !== 'object') {
          throw new Error('全文索引格式异常。');
        }
      }
      const raw = Object.assign({}, ...parts.map((p) => p.jobs));
      for (let i = 0; i < requiredIds.length; i++) {
        if (typeof raw[requiredIds[i]] !== 'string') {
          throw new Error('全文索引不完整，请点击刷新重试。');
        }
      }
      if (reqId !== latestInitReqId) return;
      const nextIds = [];
      const nextDocs = [];
      for (let i = 0; i < meta.length; i++) {
        const entry = meta[i];
        const extra = (raw[entry.id] || '').toLowerCase();
        nextIds.push(entry.id);
        nextDocs.push(entry.prefix + ' ' + extra + ' ' + entry.suffix);
      }
      ids = nextIds;
      docs = nextDocs;
      loadedKey = key;
      lastKeywords = [];
      lastIndices = null;
      self.postMessage({ type: 'ready', reqId, key, count: ids.length });
    } catch (err) {
      if (reqId !== latestInitReqId) return;
      self.postMessage({ type: 'error', reqId, key, message: (err && err.message) ? err.message : '全文索引读取失败' });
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
