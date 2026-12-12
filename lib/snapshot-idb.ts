import type { Job } from './jobs.ts';
import type { SnapshotShardStore } from './snapshot-loader.ts';

const DB_NAME = 'job-radar-snapshot-v1';
const DB_VERSION = 3;
const SHARD_STORE_NAME = 'index_shards';

interface CachedShardPayload {
  savedAt: number;
  jobs: Job[];
}

function openSnapshotDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') {
      reject(new Error('IndexedDB unavailable'));
      return;
    }
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      // v2 also stored a full copy of the jobs already present in index_shards.
      if (db.objectStoreNames.contains('snapshots')) db.deleteObjectStore('snapshots');
      if (!db.objectStoreNames.contains(SHARD_STORE_NAME)) {
        db.createObjectStore(SHARD_STORE_NAME);
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('IndexedDB open failed'));
  });
}

export async function readCachedIndexShards(paths: readonly string[]): Promise<Map<string, Job[]>> {
  const hits = new Map<string, Job[]>();
  if (!paths.length) return hits;
  try {
    const db = await openSnapshotDb();
    try {
      if (!db.objectStoreNames.contains(SHARD_STORE_NAME)) return hits;
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(SHARD_STORE_NAME, 'readonly');
        const store = tx.objectStore(SHARD_STORE_NAME);
        for (const path of paths) {
          const req = store.get(path);
          req.onsuccess = () => {
            const payload = req.result as CachedShardPayload | undefined;
            if (payload && Array.isArray(payload.jobs)) {
              hits.set(path, payload.jobs);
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

export async function writeCachedIndexShards(
  entries: ReadonlyArray<readonly [string, Job[]]>,
  activePaths?: readonly string[],
): Promise<void> {
  if (!entries.length && !activePaths?.length) return;
  try {
    const db = await openSnapshotDb();
    try {
      if (!db.objectStoreNames.contains(SHARD_STORE_NAME)) return;
      const keep = activePaths ? new Set(activePaths) : null;
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(SHARD_STORE_NAME, 'readwrite');
        const store = tx.objectStore(SHARD_STORE_NAME);
        const now = Date.now();
        for (const [path, jobs] of entries) {
          if (!path || !Array.isArray(jobs)) continue;
          const payload: CachedShardPayload = { savedAt: now, jobs };
          store.put(payload, path);
        }
        if (keep) {
          const keysReq = store.getAllKeys();
          keysReq.onsuccess = () => {
            for (const key of keysReq.result) {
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

export function createIndexedDbShardStore(): SnapshotShardStore {
  return {
    readMany: readCachedIndexShards,
    writeMany: writeCachedIndexShards,
  };
}
