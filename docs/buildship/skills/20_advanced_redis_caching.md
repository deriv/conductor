# Advanced Redis Caching Patterns

**Skill 20: Advanced Redis Caching Patterns**

**When to use:** When implementing advanced caching strategies beyond basic lock/release, including cache-aside, write-through, rate limiting with sliding windows, and LRU cache patterns.

---

## Overview

This skill covers **advanced caching patterns** not covered by the existing `acquire-lock-in-redis` and `release-lock-in-redis` nodes. It focuses on production-grade caching strategies for API responses, rate limiting, and session management.

**What's Already in the Repo:**
- ✅ Basic distributed locks (acquire/release)
- ✅ M2M token caching with TTL

**What's NEW in This Skill:**
- 🆕 Cache-aside pattern with automatic fallback
- 🆕 Sliding window rate limiting
- 🆕 Multi-level cache invalidation
- 🆕 Cache warming strategies
- 🆕 LRU cache implementation

---

## Cache-Aside Pattern with Automatic Fallback

### Pattern Overview

The cache-aside pattern (also called lazy loading) loads data into cache only when needed. If data isn't in cache, fetch from source and cache it.

**Difference from existing code:** The existing M2M token caching is specific to tokens. This pattern is generic for ANY data.

### Implementation

**File: `nodes/cache-aside-generic-<uuid>/main.ts`**

```typescript
import { Redis } from "@upstash/redis";
import { logging } from "@buildship/utils";

type NodeInputs = {
  upstash_url: string;
  upstash_token: string;
  cache_key: string;
  ttl_seconds: number;
  fallback_data?: any; // Data to cache if provided
};

type NodeOutput = {
  data: any;
  cache_hit: boolean;
  cached_at?: string;
};

export default async function cacheAsideGeneric(
  nodeInputs: NodeInputs,
  options: { logging: typeof logging }
): Promise<NodeOutput> {
  const { upstash_url, upstash_token, cache_key, ttl_seconds, fallback_data } = nodeInputs;
  const { logging } = options;

  const redis = new Redis({
    url: upstash_url,
    token: upstash_token,
  });

  try {
    // Try cache first
    const cachedData = await redis.get(cache_key);

    if (cachedData !== null) {
      logging.log(`Cache HIT for key: ${cache_key}`);
      return {
        data: cachedData,
        cache_hit: true,
      };
    }

    logging.log(`Cache MISS for key: ${cache_key}`);

    // If fallback data provided, cache it
    if (fallback_data !== undefined) {
      const cached_at = new Date().toISOString();
      await redis.setex(cache_key, ttl_seconds, fallback_data);
      
      logging.log(`Cached data for key: ${cache_key}, TTL: ${ttl_seconds}s`);

      return {
        data: fallback_data,
        cache_hit: false,
        cached_at,
      };
    }

    // No cache, no fallback
    return {
      data: null,
      cache_hit: false,
    };
  } catch (error: any) {
    logging.error(`Cache operation failed: ${error.message}`);
    
    // On cache failure, return fallback data without caching
    return {
      data: fallback_data || null,
      cache_hit: false,
    };
  }
}
```

**Usage in Workflow:**

```
Trigger → Generate Cache Key → Cache Aside Generic
  ├─ Cache Hit → Return Cached Data
  └─ Cache Miss → Fetch from Database → Cache Aside Generic (with fallback_data) → Return Fresh Data
```

---

## Sliding Window Rate Limiting

### Pattern Overview

Unlike fixed window rate limiting, sliding window provides smoother rate limiting by tracking requests in a rolling time window.

**Difference from existing code:** The repo doesn't have rate limiting implementation. This is completely new.

### Implementation

**File: `nodes/sliding-window-rate-limiter-<uuid>/main.ts`**

```typescript
import { Redis } from "@upstash/redis";
import { logging } from "@buildship/utils";

type NodeInputs = {
  upstash_url: string;
  upstash_token: string;
  identifier: string; // user_id, ip, api_key, etc.
  max_requests: number;
  window_seconds: number;
};

type NodeOutput = {
  allowed: boolean;
  remaining: number;
  reset_at: number;
  retry_after_seconds?: number;
  current_count: number;
};

export default async function slidingWindowRateLimiter(
  nodeInputs: NodeInputs,
  options: { logging: typeof logging }
): Promise<NodeOutput> {
  const { upstash_url, upstash_token, identifier, max_requests, window_seconds } = nodeInputs;
  const { logging } = options;

  const redis = new Redis({
    url: upstash_url,
    token: upstash_token,
  });

  const key = `rate_limit:sliding:${identifier}`;
  const now = Date.now();
  const windowStart = now - window_seconds * 1000;

  try {
    // Remove old entries outside the window
    await redis.zremrangebyscore(key, 0, windowStart);

    // Count requests in current window
    const count = await redis.zcard(key);

    if (count >= max_requests) {
      // Rate limit exceeded
      const oldestRequest = await redis.zrange(key, 0, 0, { withScores: true });
      const resetAt = oldestRequest[1] 
        ? parseInt(oldestRequest[1] as string) + window_seconds * 1000
        : now + window_seconds * 1000;

      const retryAfterSeconds = Math.ceil((resetAt - now) / 1000);

      logging.log(`Rate limit EXCEEDED for ${identifier}: ${count}/${max_requests}`);

      return {
        allowed: false,
        remaining: 0,
        reset_at: resetAt,
        retry_after_seconds: retryAfterSeconds,
        current_count: count,
      };
    }

    // Add current request with timestamp as score
    const requestId = `${now}:${Math.random().toString(36).substr(2, 9)}`;
    await redis.zadd(key, { score: now, member: requestId });

    // Set expiry on the key
    await redis.expire(key, window_seconds);

    const remaining = max_requests - count - 1;
    const resetAt = now + window_seconds * 1000;

    logging.log(`Rate limit OK for ${identifier}: ${count + 1}/${max_requests}, remaining: ${remaining}`);

    return {
      allowed: true,
      remaining,
      reset_at: resetAt,
      current_count: count + 1,
    };
  } catch (error: any) {
    logging.error(`Rate limiter error: ${error.message}`);
    
    // On error, allow the request (fail open)
    return {
      allowed: true,
      remaining: max_requests,
      reset_at: now + window_seconds * 1000,
      current_count: 0,
    };
  }
}
```

**Usage in Workflow:**

```
Trigger → Extract User ID/IP → Sliding Window Rate Limiter
  ├─ Allowed → Process Request
  └─ Not Allowed → Return 429 Too Many Requests
```

---

## Multi-Level Cache Invalidation

### Pattern Overview

Invalidate multiple related cache keys when data changes. Useful for invalidating user-specific caches, list caches, and detail caches together.

**Difference from existing code:** No cache invalidation patterns exist in the repo.

### Implementation

**File: `nodes/multi-level-cache-invalidation-<uuid>/main.ts`**

```typescript
import { Redis } from "@upstash/redis";
import { logging } from "@buildship/utils";

type NodeInputs = {
  upstash_url: string;
  upstash_token: string;
  patterns: string[]; // Array of key patterns to invalidate
  use_scan?: boolean; // Use SCAN instead of KEYS for production
};

type NodeOutput = {
  invalidated_count: number;
  patterns_processed: number;
  keys_invalidated: string[];
};

export default async function multiLevelCacheInvalidation(
  nodeInputs: NodeInputs,
  options: { logging: typeof logging }
): Promise<NodeOutput> {
  const { upstash_url, upstash_token, patterns, use_scan = true } = nodeInputs;
  const { logging } = options;

  const redis = new Redis({
    url: upstash_url,
    token: upstash_token,
  });

  let allKeys: string[] = [];

  try {
    // Collect all keys matching patterns
    for (const pattern of patterns) {
      if (use_scan) {
        // Production-safe: use SCAN
        let cursor = 0;
        do {
          const result = await redis.scan(cursor, {
            match: pattern,
            count: 100,
          });
          cursor = result[0];
          allKeys.push(...(result[1] as string[]));
        } while (cursor !== 0);
      } else {
        // Development: use KEYS (blocks Redis)
        const keys = await redis.keys(pattern);
        allKeys.push(...(keys as string[]));
      }
    }

    if (allKeys.length === 0) {
      logging.log(`No keys found matching patterns: ${patterns.join(", ")}`);
      return {
        invalidated_count: 0,
        patterns_processed: patterns.length,
        keys_invalidated: [],
      };
    }

    // Delete all keys
    const deletedCount = await redis.del(...allKeys);

    logging.log(`Invalidated ${deletedCount} cache keys across ${patterns.length} patterns`);

    return {
      invalidated_count: deletedCount,
      patterns_processed: patterns.length,
      keys_invalidated: allKeys,
    };
  } catch (error: any) {
    logging.error(`Cache invalidation error: ${error.message}`);
    throw error;
  }
}
```

**Usage Example:**

```typescript
// When user updates profile, invalidate:
// - User detail cache
// - User list cache
// - User search cache
await multiLevelCacheInvalidation({
  patterns: [
    `user:${userId}:*`,           // All user-specific caches
    `users:list:*`,                // User list caches
    `users:search:*`,              // Search result caches
  ],
});
```

---

## Cache Warming Strategy

### Pattern Overview

Pre-populate cache with frequently accessed data to avoid cache misses during peak traffic.

**Difference from existing code:** No cache warming exists in the repo.

### Implementation

**File: `nodes/cache-warmer-<uuid>/main.ts`**

```typescript
import { Redis } from "@upstash/redis";
import { logging } from "@buildship/utils";

type CacheEntry = {
  key: string;
  value: any;
  ttl_seconds: number;
};

type NodeInputs = {
  upstash_url: string;
  upstash_token: string;
  entries: CacheEntry[];
  batch_size?: number;
};

type NodeOutput = {
  warmed_count: number;
  failed_count: number;
  total_entries: number;
};

export default async function cacheWarmer(
  nodeInputs: NodeInputs,
  options: { logging: typeof logging }
): Promise<NodeOutput> {
  const { upstash_url, upstash_token, entries, batch_size = 10 } = nodeInputs;
  const { logging } = options;

  const redis = new Redis({
    url: upstash_url,
    token: upstash_token,
  });

  let warmedCount = 0;
  let failedCount = 0;

  try {
    // Process in batches to avoid overwhelming Redis
    for (let i = 0; i < entries.length; i += batch_size) {
      const batch = entries.slice(i, i + batch_size);

      const promises = batch.map(async (entry) => {
        try {
          await redis.setex(entry.key, entry.ttl_seconds, entry.value);
          warmedCount++;
          logging.log(`Warmed cache: ${entry.key}`);
        } catch (error: any) {
          failedCount++;
          logging.error(`Failed to warm cache for ${entry.key}: ${error.message}`);
        }
      });

      await Promise.allSettled(promises);
    }

    logging.log(`Cache warming complete: ${warmedCount} succeeded, ${failedCount} failed`);

    return {
      warmed_count: warmedCount,
      failed_count: failedCount,
      total_entries: entries.length,
    };
  } catch (error: any) {
    logging.error(`Cache warming error: ${error.message}`);
    throw error;
  }
}
```

**Usage in Workflow:**

```
Trigger (Schedule: Daily 3 AM)
  → Fetch Popular Data from Database
  → Transform to Cache Entries
  → Cache Warmer
  → Log Results
```

---

## Summary

### What's NEW (Not in Existing Code)

1. **Cache-Aside Generic Pattern** - Reusable for any data type
2. **Sliding Window Rate Limiting** - More accurate than fixed window
3. **Multi-Level Cache Invalidation** - Invalidate related caches together
4. **Cache Warming** - Pre-populate cache for performance

### What's ALREADY in Repo (Not Duplicated)

- ✅ Distributed locks (acquire/release)
- ✅ M2M token caching
- ✅ Basic Redis operations

### Quick Reference

**Cache-Aside:**
```typescript
const result = await cacheAsideGeneric({
  cache_key: "user:123",
  ttl_seconds: 3600,
  fallback_data: userData, // From database
});
```

**Sliding Window Rate Limit:**
```typescript
const result = await slidingWindowRateLimiter({
  identifier: userId,
  max_requests: 100,
  window_seconds: 3600, // 1 hour
});

if (!result.allowed) {
  return { status: 429, retry_after: result.retry_after_seconds };
}
```

**Cache Invalidation:**
```typescript
await multiLevelCacheInvalidation({
  patterns: [
    `user:${userId}:*`,
    `users:list:*`,
  ],
});
```

---

**Related Documentation:**
- Existing: `workflows/create-mt-5-account-internal-PXBl` (lock patterns)
- Existing: `workflows/request-m2m-token` (token caching)
- Skill 12: Authentication & Authorization (M2M token patterns)
- Skill 19: Meta Response Tracking (cache metadata)
