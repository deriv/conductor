# Meta Response Tracking (Timing, Endpoint Metadata)

**Skill 19: Meta Response Tracking**

**When to use:** When implementing response metadata, tracking execution timing, adding endpoint information, monitoring performance, or providing debugging context in API responses.

---

## Table of Contents

1. [Overview](#overview)
2. [Meta Response Structure](#meta-response-structure)
3. [Timing Tracking Patterns](#timing-tracking-patterns)
4. [Endpoint Metadata](#endpoint-metadata)
5. [Request Context Tracking](#request-context-tracking)
6. [Performance Monitoring](#performance-monitoring)
7. [Complete Implementation Examples](#complete-implementation-examples)
8. [Testing Meta Responses](#testing-meta-responses)
9. [Common Mistakes](#common-mistakes)

---

## Overview

Meta response tracking adds valuable context to API responses, including execution timing, endpoint information, request tracking, and performance metrics. This enables better debugging, monitoring, and client-side optimization.

### Core Principles

1. **Consistent Structure**: Use standardized meta object format
2. **Non-Intrusive**: Meta data should not interfere with main response
3. **Performance Aware**: Minimize overhead of tracking
4. **Security Conscious**: Don't expose sensitive system details
5. **Actionable**: Provide useful information for debugging and optimization

---

## Meta Response Structure

### Standard Meta Object Schema

```json
{
  "data": {
    // Main response data
  },
  "meta": {
    "request_id": "<string>",           // Unique request identifier
    "timestamp": "<ISO8601>",           // Response timestamp
    "execution_time_ms": <number>,      // Total execution time
    "endpoint": {
      "path": "<string>",               // API endpoint path
      "method": "<string>",             // HTTP method
      "version": "<string>"             // API version
    },
    "timing": {
      "validation_ms": <number>,        // Validation time
      "database_ms": <number>,          // Database query time
      "processing_ms": <number>,        // Business logic time
      "external_api_ms": <number>       // External API calls time
    },
    "pagination": {                     // Optional: for paginated responses
      "page": <number>,
      "per_page": <number>,
      "total_pages": <number>,
      "total_items": <number>
    },
    "cache": {                          // Optional: cache information
      "hit": <boolean>,
      "ttl_seconds": <number>
    }
  }
}
```

### Field Descriptions

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `request_id` | string | ✅ Yes | Unique identifier for request tracing |
| `timestamp` | string | ✅ Yes | ISO 8601 timestamp of response |
| `execution_time_ms` | number | ✅ Yes | Total execution time in milliseconds |
| `endpoint.path` | string | ✅ Yes | API endpoint path |
| `endpoint.method` | string | ✅ Yes | HTTP method (GET, POST, etc.) |
| `endpoint.version` | string | ⚪ Optional | API version |
| `timing.*` | number | ⚪ Optional | Breakdown of execution time |
| `pagination.*` | various | ⚪ Optional | Pagination metadata |
| `cache.*` | various | ⚪ Optional | Cache hit/miss information |

---

## Timing Tracking Patterns

### Pattern 1: Basic Timing Tracker Node

**File: `nodes/timing-tracker-<uuid>/config.json`**

```json
{
  "id": "timing-tracker-<uuid>",
  "type": "script",
  "label": "Timing Tracker",
  "description": "Tracks execution timing for workflow segments",
  "inputs": {
    "properties": {
      "start_time": {
        "type": "number",
        "title": "Start Time",
        "description": "Start timestamp in milliseconds",
        "buildship": {
          "sensitive": false
        }
      },
      "segment_name": {
        "type": "string",
        "title": "Segment Name",
        "description": "Name of the timed segment (e.g., 'validation', 'database')",
        "buildship": {
          "sensitive": false
        }
      }
    },
    "required": ["start_time", "segment_name"],
    "type": "object"
  },
  "output": {
    "type": "object",
    "title": "Timing Result",
    "description": "Timing information for the segment"
  }
}
```

**File: `nodes/timing-tracker-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";

type NodeInputs = {
  start_time: number;
  segment_name: string;
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  segment_name: string;
  start_time: number;
  end_time: number;
  duration_ms: number;
};

export default async function timingTracker(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const { start_time, segment_name } = nodeInputs;
  const { logging } = options;

  const end_time = Date.now();
  const duration_ms = end_time - start_time;

  logging.info(`Timing: ${segment_name}`, {
    duration_ms,
    start_time,
    end_time,
  });

  return {
    segment_name,
    start_time,
    end_time,
    duration_ms,
  };
}
```

### Pattern 2: Workflow Start Time Initializer

**File: `nodes/initialize-timing-<uuid>/config.json`**

```json
{
  "id": "initialize-timing-<uuid>",
  "type": "script",
  "label": "Initialize Timing",
  "description": "Initializes timing tracking for the workflow",
  "inputs": {
    "properties": {},
    "type": "object"
  },
  "output": {
    "type": "object",
    "title": "Timing Context",
    "description": "Initial timing context with start time and request ID"
  }
}
```

**File: `nodes/initialize-timing-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";
import { randomUUID } from "crypto";

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  request_id: string;
  workflow_start_time: number;
  timestamp: string;
};

export default async function initializeTiming(
  nodeInputs: {},
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const { logging } = options;

  const request_id = randomUUID();
  const workflow_start_time = Date.now();
  const timestamp = new Date().toISOString();

  logging.info("Workflow timing initialized", {
    request_id,
    workflow_start_time,
  });

  return {
    request_id,
    workflow_start_time,
    timestamp,
  };
}
```

### Pattern 3: Segment Timing Aggregator

**File: `nodes/aggregate-timing-<uuid>/config.json`**

```json
{
  "id": "aggregate-timing-<uuid>",
  "type": "script",
  "label": "Aggregate Timing",
  "description": "Aggregates timing data from multiple segments",
  "inputs": {
    "properties": {
      "workflow_start_time": {
        "type": "number",
        "title": "Workflow Start Time",
        "description": "Initial workflow start timestamp",
        "buildship": {
          "sensitive": false
        }
      },
      "timing_segments": {
        "type": "array",
        "title": "Timing Segments",
        "description": "Array of timing segment objects",
        "buildship": {
          "sensitive": false
        }
      }
    },
    "required": ["workflow_start_time"],
    "type": "object"
  },
  "output": {
    "type": "object",
    "title": "Aggregated Timing",
    "description": "Complete timing breakdown"
  }
}
```

**File: `nodes/aggregate-timing-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";

type TimingSegment = {
  segment_name: string;
  duration_ms: number;
};

type NodeInputs = {
  workflow_start_time: number;
  timing_segments?: TimingSegment[];
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  total_execution_time_ms: number;
  timing_breakdown: Record<string, number>;
  unaccounted_time_ms: number;
};

export default async function aggregateTiming(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const { workflow_start_time, timing_segments = [] } = nodeInputs;
  const { logging } = options;

  const workflow_end_time = Date.now();
  const total_execution_time_ms = workflow_end_time - workflow_start_time;

  // Build timing breakdown
  const timing_breakdown: Record<string, number> = {};
  let accounted_time = 0;

  for (const segment of timing_segments) {
    timing_breakdown[segment.segment_name] = segment.duration_ms;
    accounted_time += segment.duration_ms;
  }

  const unaccounted_time_ms = Math.max(0, total_execution_time_ms - accounted_time);

  logging.info("Timing aggregated", {
    total_execution_time_ms,
    accounted_time,
    unaccounted_time_ms,
    segments: timing_segments.length,
  });

  return {
    total_execution_time_ms,
    timing_breakdown,
    unaccounted_time_ms,
  };
}
```

---

## Endpoint Metadata

### Pattern 1: Endpoint Info Extractor

**File: `nodes/extract-endpoint-info-<uuid>/config.json`**

```json
{
  "id": "extract-endpoint-info-<uuid>",
  "type": "script",
  "label": "Extract Endpoint Info",
  "description": "Extracts endpoint metadata from request context",
  "inputs": {
    "properties": {
      "request": {
        "type": "object",
        "title": "Request Object",
        "description": "HTTP request object from context",
        "buildship": {
          "sensitive": false
        }
      }
    },
    "required": ["request"],
    "type": "object"
  },
  "output": {
    "type": "object",
    "title": "Endpoint Info",
    "description": "Extracted endpoint metadata"
  }
}
```

**File: `nodes/extract-endpoint-info-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";

type NodeInputs = {
  request: any;
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  endpoint: {
    path: string;
    method: string;
    version: string;
    full_url: string;
  };
  client: {
    ip: string;
    user_agent: string;
  };
};

export default async function extractEndpointInfo(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const { request } = nodeInputs;
  const { logging } = options;

  // Extract endpoint information
  const path = request.url || request.path || "/";
  const method = request.method || "GET";
  const version = request.headers?.["x-api-version"] || "v1";
  const full_url = request.url || `${method} ${path}`;

  // Extract client information
  const ip =
    request.headers?.["x-forwarded-for"]?.split(",")[0]?.trim() ||
    request.headers?.["x-real-ip"] ||
    request.connection?.remoteAddress ||
    "unknown";

  const user_agent = request.headers?.["user-agent"] || "unknown";

  logging.info("Endpoint info extracted", {
    path,
    method,
    version,
    ip,
  });

  return {
    endpoint: {
      path,
      method,
      version,
      full_url,
    },
    client: {
      ip,
      user_agent,
    },
  };
}
```

### Pattern 2: API Version Manager

**File: `nodes/api-version-manager-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";

type NodeInputs = {
  request: any;
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  version: string;
  is_deprecated: boolean;
  deprecation_date?: string;
  sunset_date?: string;
  latest_version: string;
};

const VERSION_INFO: Record<
  string,
  {
    deprecated: boolean;
    deprecation_date?: string;
    sunset_date?: string;
  }
> = {
  v1: {
    deprecated: true,
    deprecation_date: "2024-01-01",
    sunset_date: "2024-06-01",
  },
  v2: {
    deprecated: false,
  },
  v3: {
    deprecated: false,
  },
};

const LATEST_VERSION = "v3";

export default async function apiVersionManager(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const { request } = nodeInputs;
  const { logging } = options;

  // Extract version from header or path
  const version =
    request.headers?.["x-api-version"] ||
    request.path?.match(/\/(v\d+)\//)?.[1] ||
    LATEST_VERSION;

  const versionInfo = VERSION_INFO[version] || VERSION_INFO[LATEST_VERSION];

  logging.info("API version determined", {
    version,
    is_deprecated: versionInfo.deprecated,
  });

  return {
    version,
    is_deprecated: versionInfo.deprecated,
    deprecation_date: versionInfo.deprecation_date,
    sunset_date: versionInfo.sunset_date,
    latest_version: LATEST_VERSION,
  };
}
```

---

## Request Context Tracking

### Pattern 1: Request Context Builder

**File: `nodes/build-request-context-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";
import { randomUUID } from "crypto";

type NodeInputs = {
  request: any;
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  request_id: string;
  correlation_id: string;
  timestamp: string;
  endpoint: {
    path: string;
    method: string;
    version: string;
  };
  client: {
    ip: string;
    user_agent: string;
  };
  auth: {
    user_id?: string;
    client_id?: string;
    scopes?: string[];
  };
};

export default async function buildRequestContext(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const { request } = nodeInputs;
  const { logging } = options;

  // Generate or extract request IDs
  const request_id = request.headers?.["x-request-id"] || randomUUID();
  const correlation_id = request.headers?.["x-correlation-id"] || request_id;

  // Extract endpoint info
  const path = request.url || request.path || "/";
  const method = request.method || "GET";
  const version = request.headers?.["x-api-version"] || "v1";

  // Extract client info
  const ip =
    request.headers?.["x-forwarded-for"]?.split(",")[0]?.trim() ||
    request.headers?.["x-real-ip"] ||
    "unknown";

  const user_agent = request.headers?.["user-agent"] || "unknown";

  // Extract auth info (if available)
  const auth_header = request.headers?.["authorization"];
  const auth: any = {};

  if (auth_header) {
    // Parse JWT or extract user info
    // This is a simplified example
    auth.user_id = request.user?.id;
    auth.client_id = request.client?.id;
    auth.scopes = request.scopes || [];
  }

  const timestamp = new Date().toISOString();

  logging.info("Request context built", {
    request_id,
    correlation_id,
    path,
    method,
  });

  return {
    request_id,
    correlation_id,
    timestamp,
    endpoint: {
      path,
      method,
      version,
    },
    client: {
      ip,
      user_agent,
    },
    auth,
  };
}
```

### Pattern 2: Correlation ID Propagator

**File: `nodes/propagate-correlation-id-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";

type NodeInputs = {
  correlation_id: string;
  external_api_url: string;
  request_body?: any;
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  response: any;
  correlation_id: string;
};

export default async function propagateCorrelationId(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const { correlation_id, external_api_url, request_body } = nodeInputs;
  const { logging } = options;

  logging.info("Making external API call with correlation ID", {
    correlation_id,
    url: external_api_url,
  });

  // Make external API call with correlation ID in headers
  const response = await fetch(external_api_url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Correlation-ID": correlation_id,
      "X-Request-ID": correlation_id, // Some APIs use this
    },
    body: JSON.stringify(request_body),
  });

  const data = await response.json();

  return {
    response: data,
    correlation_id,
  };
}
```

---

## Performance Monitoring

### Pattern 1: Performance Metrics Collector

**File: `nodes/collect-performance-metrics-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";

type NodeInputs = {
  workflow_start_time: number;
  timing_segments: Array<{
    segment_name: string;
    duration_ms: number;
  }>;
  database_queries?: number;
  external_api_calls?: number;
  cache_hits?: number;
  cache_misses?: number;
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  performance: {
    total_execution_time_ms: number;
    timing_breakdown: Record<string, number>;
    database: {
      query_count: number;
      total_time_ms: number;
      avg_time_ms: number;
    };
    external_apis: {
      call_count: number;
      total_time_ms: number;
      avg_time_ms: number;
    };
    cache: {
      hit_rate: number;
      total_hits: number;
      total_misses: number;
    };
  };
  warnings: string[];
};

export default async function collectPerformanceMetrics(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const {
    workflow_start_time,
    timing_segments,
    database_queries = 0,
    external_api_calls = 0,
    cache_hits = 0,
    cache_misses = 0,
  } = nodeInputs;
  const { logging } = options;

  const total_execution_time_ms = Date.now() - workflow_start_time;

  // Build timing breakdown
  const timing_breakdown: Record<string, number> = {};
  let database_time = 0;
  let external_api_time = 0;

  for (const segment of timing_segments) {
    timing_breakdown[segment.segment_name] = segment.duration_ms;

    if (segment.segment_name.includes("database")) {
      database_time += segment.duration_ms;
    }
    if (segment.segment_name.includes("external_api")) {
      external_api_time += segment.duration_ms;
    }
  }

  // Calculate averages
  const avg_database_time = database_queries > 0 ? database_time / database_queries : 0;
  const avg_external_api_time =
    external_api_calls > 0 ? external_api_time / external_api_calls : 0;

  // Calculate cache hit rate
  const total_cache_requests = cache_hits + cache_misses;
  const cache_hit_rate =
    total_cache_requests > 0 ? (cache_hits / total_cache_requests) * 100 : 0;

  // Generate performance warnings
  const warnings: string[] = [];

  if (total_execution_time_ms > 5000) {
    warnings.push("Total execution time exceeds 5 seconds");
  }

  if (database_queries > 10) {
    warnings.push(`High number of database queries: ${database_queries}`);
  }

  if (avg_database_time > 500) {
    warnings.push(`Slow database queries detected (avg: ${avg_database_time.toFixed(2)}ms)`);
  }

  if (cache_hit_rate < 50 && total_cache_requests > 0) {
    warnings.push(`Low cache hit rate: ${cache_hit_rate.toFixed(2)}%`);
  }

  logging.info("Performance metrics collected", {
    total_execution_time_ms,
    database_queries,
    external_api_calls,
    cache_hit_rate,
    warnings_count: warnings.length,
  });

  return {
    performance: {
      total_execution_time_ms,
      timing_breakdown,
      database: {
        query_count: database_queries,
        total_time_ms: database_time,
        avg_time_ms: avg_database_time,
      },
      external_apis: {
        call_count: external_api_calls,
        total_time_ms: external_api_time,
        avg_time_ms: avg_external_api_time,
      },
      cache: {
        hit_rate: cache_hit_rate,
        total_hits: cache_hits,
        total_misses: cache_misses,
      },
    },
    warnings,
  };
}
```

### Pattern 2: Performance Threshold Checker

**File: `nodes/check-performance-thresholds-<uuid>/main.ts`**

```typescript
import { logging } from "@buildship/utils";

type NodeInputs = {
  execution_time_ms: number;
  database_time_ms: number;
  external_api_time_ms: number;
};

type NodeScriptOptions = {
  ctx: {
    request: any;
    env: Record<string, string>;
  };
  logging: typeof logging;
};

type NodeOutput = {
  within_thresholds: boolean;
  violations: Array<{
    metric: string;
    value: number;
    threshold: number;
    severity: "warning" | "critical";
  }>;
};

const THRESHOLDS = {
  total_execution_ms: {
    warning: 3000,
    critical: 5000,
  },
  database_ms: {
    warning: 1000,
    critical: 2000,
  },
  external_api_ms: {
    warning: 2000,
    critical: 4000,
  },
};

export default async function checkPerformanceThresholds(
  nodeInputs: NodeInputs,
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const { execution_time_ms, database_time_ms, external_api_time_ms } = nodeInputs;
  const { logging } = options;

  const violations: Array<{
    metric: string;
    value: number;
    threshold: number;
    severity: "warning" | "critical";
  }> = [];

  // Check total execution time
  if (execution_time_ms >= THRESHOLDS.total_execution_ms.critical) {
    violations.push({
      metric: "total_execution_time",
      value: execution_time_ms,
      threshold: THRESHOLDS.total_execution_ms.critical,
      severity: "critical",
    });
  } else if (execution_time_ms >= THRESHOLDS.total_execution_ms.warning) {
    violations.push({
      metric: "total_execution_time",
      value: execution_time_ms,
      threshold: THRESHOLDS.total_execution_ms.warning,
      severity: "warning",
    });
  }

  // Check database time
  if (database_time_ms >= THRESHOLDS.database_ms.critical) {
    violations.push({
      metric: "database_time",
      value: database_time_ms,
      threshold: THRESHOLDS.database_ms.critical,
      severity: "critical",
    });
  } else if (database_time_ms >= THRESHOLDS.database_ms.warning) {
    violations.push({
      metric: "database_time",
      value: database_time_ms,
      threshold: THRESHOLDS.database_ms.warning,
      severity: "warning",
    });
  }

  // Check external API time
  if (external_api_time_ms >= THRESHOLDS.external_api_ms.critical) {
    violations.push({
      metric: "external_api_time",
      value: external_api_time_ms,
      threshold: THRESHOLDS.external_api_ms.critical,
      severity: "critical",
    });
  } else if (external_api_time_ms >= THRESHOLDS.external_api_ms.warning) {
    violations.push({
      metric: "external_api_time",
      value: external_api_time_ms,
      threshold: THRESHOLDS.external_api_ms.warning,
      severity: "warning",
    });
  }

  const within_thresholds = violations.length === 0;

  if (!within_thresholds) {
    logging.warn("Performance threshold violations detected", {
      violations_count: violations.length,
      violations,
    });
  }

  return {
    within_thresholds,
    violations,
  };
}
```

---

## Complete Implementation Examples

### Example 1: Basic Meta Response Workflow

**Workflow Structure:**

```
Trigger (GET /users/:id)
  → Initialize Timing
  → Extract Endpoint Info
  → Validate Input (track timing)
  → Query Database (track timing)
  → Build Meta Response
  → Return Response
```

**nodes.json:**

```json
[
  {
    "id": "initialize-timing-uuid",
    "type": "script",
    "label": "Initialize Timing"
  },
  {
    "id": "extract-endpoint-uuid",
    "type": "script",
    "label": "Extract Endpoint Info"
  },
  {
    "id": "validation-start-uuid",
    "type": "script",
    "label": "Validation Start Time"
  },
  {
    "id": "validate-input-uuid",
    "type": "script",
    "label": "Validate Input"
  },
  {
    "id": "validation-end-uuid",
    "type": "script",
    "label": "Track Validation Time"
  },
  {
    "id": "database-start-uuid",
    "type": "script",
    "label": "Database Start Time"
  },
  {
    "id": "query-database-uuid",
    "type": "script",
    "label": "Query Database"
  },
  {
    "id": "database-end-uuid",
    "type": "script",
    "label": "Track Database Time"
  },
  {
    "id": "build-meta-response-uuid",
    "type": "script",
    "label": "Build Meta Response"
  },
  {
    "id": "return-response-uuid",
    "type": "output",
    "label": "Return Response"
  }
]
```

**Build Meta Response Node:**

```typescript
export default async function buildMetaResponse(
  nodeInputs: {
    data: any;
    request_id: string;
    workflow_start_time: number;
    endpoint_info: any;
    validation_time_ms: number;
    database_time_ms: number;
  },
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const {
    data,
    request_id,
    workflow_start_time,
    endpoint_info,
    validation_time_ms,
    database_time_ms,
  } = nodeInputs;

  const total_execution_time_ms = Date.now() - workflow_start_time;

  return {
    status: 200,
    body: {
      data,
      meta: {
        request_id,
        timestamp: new Date().toISOString(),
        execution_time_ms: total_execution_time_ms,
        endpoint: endpoint_info.endpoint,
        timing: {
          validation_ms: validation_time_ms,
          database_ms: database_time_ms,
          processing_ms: total_execution_time_ms - validation_time_ms - database_time_ms,
        },
      },
    },
  };
}
```

**Response Example:**

```json
{
  "data": {
    "id": "user-123",
    "name": "Sample User",
    "email": "sample@example.com"
  },
  "meta": {
    "request_id": "550e8400-e29b-41d4-a716-446655440000",
    "timestamp": "2024-01-15T10:30:00.000Z",
    "execution_time_ms": 245,
    "endpoint": {
      "path": "/users/user-123",
      "method": "GET",
      "version": "v1"
    },
    "timing": {
      "validation_ms": 12,
      "database_ms": 187,
      "processing_ms": 46
    }
  }
}
```

### Example 2: Paginated Response with Meta

**Build Paginated Meta Response Node:**

```typescript
export default async function buildPaginatedMetaResponse(
  nodeInputs: {
    items: any[];
    page: number;
    per_page: number;
    total_items: number;
    request_id: string;
    workflow_start_time: number;
    endpoint_info: any;
  },
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const {
    items,
    page,
    per_page,
    total_items,
    request_id,
    workflow_start_time,
    endpoint_info,
  } = nodeInputs;

  const total_pages = Math.ceil(total_items / per_page);
  const total_execution_time_ms = Date.now() - workflow_start_time;

  return {
    status: 200,
    body: {
      data: items,
      meta: {
        request_id,
        timestamp: new Date().toISOString(),
        execution_time_ms: total_execution_time_ms,
        endpoint: endpoint_info.endpoint,
        pagination: {
          page,
          per_page,
          total_pages,
          total_items,
          has_next_page: page < total_pages,
          has_previous_page: page > 1,
        },
      },
    },
  };
}
```

**Response Example:**

```json
{
  "data": [
    {"id": "1", "name": "Item 1"},
    {"id": "2", "name": "Item 2"}
  ],
  "meta": {
    "request_id": "550e8400-e29b-41d4-a716-446655440000",
    "timestamp": "2024-01-15T10:30:00.000Z",
    "execution_time_ms": 156,
    "endpoint": {
      "path": "/items",
      "method": "GET",
      "version": "v1"
    },
    "pagination": {
      "page": 1,
      "per_page": 20,
      "total_pages": 5,
      "total_items": 95,
      "has_next_page": true,
      "has_previous_page": false
    }
  }
}
```

### Example 3: Cached Response with Meta

**Build Cached Meta Response Node:**

```typescript
export default async function buildCachedMetaResponse(
  nodeInputs: {
    data: any;
    cache_hit: boolean;
    cache_ttl_seconds?: number;
    request_id: string;
    workflow_start_time: number;
    endpoint_info: any;
  },
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const {
    data,
    cache_hit,
    cache_ttl_seconds,
    request_id,
    workflow_start_time,
    endpoint_info,
  } = nodeInputs;

  const total_execution_time_ms = Date.now() - workflow_start_time;

  return {
    status: 200,
    body: {
      data,
      meta: {
        request_id,
        timestamp: new Date().toISOString(),
        execution_time_ms: total_execution_time_ms,
        endpoint: endpoint_info.endpoint,
        cache: {
          hit: cache_hit,
          ttl_seconds: cache_ttl_seconds,
        },
      },
    },
  };
}
```

**Response Example:**

```json
{
  "data": {
    "counts": {
      "item-1": 10,
      "item-2": 8,
      "item-3": 7
    }
  },
  "meta": {
    "request_id": "550e8400-e29b-41d4-a716-446655440000",
    "timestamp": "2024-01-15T10:30:00.000Z",
    "execution_time_ms": 23,
    "endpoint": {
      "path": "/item-counts",
      "method": "GET",
      "version": "v1"
    },
    "cache": {
      "hit": true,
      "ttl_seconds": 3600
    }
  }
}
```

### Example 4: Performance Monitoring Response

**Build Performance Meta Response Node:**

```typescript
export default async function buildPerformanceMetaResponse(
  nodeInputs: {
    data: any;
    request_id: string;
    workflow_start_time: number;
    endpoint_info: any;
    performance_metrics: any;
  },
  options: NodeScriptOptions
): Promise<NodeOutput> {
  const {
    data,
    request_id,
    workflow_start_time,
    endpoint_info,
    performance_metrics,
  } = nodeInputs;
  const { logging } = options;

  const total_execution_time_ms = Date.now() - workflow_start_time;

  // Only include performance details in non-production
  const include_performance_details = process.env.NODE_ENV !== "production";

  const meta: any = {
    request_id,
    timestamp: new Date().toISOString(),
    execution_time_ms: total_execution_time_ms,
    endpoint: endpoint_info.endpoint,
  };

  if (include_performance_details) {
    meta.performance = performance_metrics.performance;
    meta.warnings = performance_metrics.warnings;
  }

  // Log performance warnings
  if (performance_metrics.warnings?.length > 0) {
    logging.warn("Performance warnings detected", {
      request_id,
      warnings: performance_metrics.warnings,
    });
  }

  return {
    status: 200,
    body: {
      data,
      meta,
    },
  };
}
```

**Response Example (Development):**

```json
{
  "data": {
    "result": "success"
  },
  "meta": {
    "request_id": "550e8400-e29b-41d4-a716-446655440000",
    "timestamp": "2024-01-15T10:30:00.000Z",
    "execution_time_ms": 3245,
    "endpoint": {
      "path": "/complex-operation",
      "method": "POST",
      "version": "v1"
    },
    "performance": {
      "total_execution_time_ms": 3245,
      "timing_breakdown": {
        "validation": 45,
        "database": 1876,
        "external_api": 1234,
        "processing": 90
      },
      "database": {
        "query_count": 12,
        "total_time_ms": 1876,
        "avg_time_ms": 156.33
      },
      "external_apis": {
        "call_count": 3,
        "total_time_ms": 1234,
        "avg_time_ms": 411.33
      },
      "cache": {
        "hit_rate": 75.0,
        "total_hits": 9,
        "total_misses": 3
      }
    },
    "warnings": [
      "Total execution time exceeds 3 seconds",
      "High number of database queries: 12"
    ]
  }
}
```

---

## Testing Meta Responses

### Unit Test Template

**File: `workflows/<workflow-name>/tests/meta-responses.test.ts`**

```typescript
import { describe, it, expect } from "@jest/globals";

describe("Meta Response Tracking", () => {
  describe("Basic Meta Response", () => {
    it("should include all required meta fields", async () => {
      const response = await testWorkflow({
        query: { id: "test-123" },
      });

      expect(response.status).toBe(200);
      expect(response.body.meta).toBeDefined();
      expect(response.body.meta).toHaveProperty("request_id");
      expect(response.body.meta).toHaveProperty("timestamp");
      expect(response.body.meta).toHaveProperty("execution_time_ms");
      expect(response.body.meta).toHaveProperty("endpoint");
    });

    it("should have valid timestamp format", async () => {
      const response = await testWorkflow({});

      const timestamp = response.body.meta.timestamp;
      expect(timestamp).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/);
      expect(new Date(timestamp).toString()).not.toBe("Invalid Date");
    });

    it("should have positive execution time", async () => {
      const response = await testWorkflow({});

      expect(response.body.meta.execution_time_ms).toBeGreaterThan(0);
      expect(typeof response.body.meta.execution_time_ms).toBe("number");
    });
  });

  describe("Endpoint Metadata", () => {
    it("should include endpoint path and method", async () => {
      const response = await testWorkflow({
        method: "POST",
        path: "/users",
      });

      expect(response.body.meta.endpoint.path).toBe("/users");
      expect(response.body.meta.endpoint.method).toBe("POST");
    });

    it("should include API version", async () => {
      const response = await testWorkflow({
        headers: {
          "x-api-version": "v2",
        },
      });

      expect(response.body.meta.endpoint.version).toBe("v2");
    });
  });

  describe("Timing Breakdown", () => {
    it("should include timing breakdown", async () => {
      const response = await testWorkflow({});

      expect(response.body.meta.timing).toBeDefined();
      expect(response.body.meta.timing).toHaveProperty("validation_ms");
      expect(response.body.meta.timing).toHaveProperty("database_ms");
      expect(response.body.meta.timing).toHaveProperty("processing_ms");
    });

    it("should have timing sum close to total execution time", async () => {
      const response = await testWorkflow({});

      const timing = response.body.meta.timing;
      const sum =
        timing.validation_ms + timing.database_ms + timing.processing_ms;
      const total = response.body.meta.execution_time_ms;

      // Allow 10% variance for overhead
      expect(sum).toBeGreaterThan(total * 0.9);
      expect(sum).toBeLessThan(total * 1.1);
    });
  });

  describe("Pagination Meta", () => {
    it("should include pagination metadata", async () => {
      const response = await testWorkflow({
        query: { page: "2", per_page: "20" },
      });

      expect(response.body.meta.pagination).toBeDefined();
      expect(response.body.meta.pagination.page).toBe(2);
      expect(response.body.meta.pagination.per_page).toBe(20);
      expect(response.body.meta.pagination).toHaveProperty("total_pages");
      expect(response.body.meta.pagination).toHaveProperty("total_items");
    });

    it("should correctly calculate has_next_page", async () => {
      const response = await testWorkflow({
        query: { page: "1", per_page: "20" },
      });

      const pagination = response.body.meta.pagination;
      const expectedHasNext = pagination.page < pagination.total_pages;
      expect(pagination.has_next_page).toBe(expectedHasNext);
    });
  });

  describe("Cache Meta", () => {
    it("should include cache hit information", async () => {
      const response = await testWorkflow({
        query: { id: "cached-item" },
      });

      expect(response.body.meta.cache).toBeDefined();
      expect(response.body.meta.cache).toHaveProperty("hit");
      expect(typeof response.body.meta.cache.hit).toBe("boolean");
    });

    it("should have faster execution time on cache hit", async () => {
      // First request (cache miss)
      const response1 = await testWorkflow({
        query: { id: "test-123" },
      });

      // Second request (cache hit)
      const response2 = await testWorkflow({
        query: { id: "test-123" },
      });

      if (response2.body.meta.cache.hit) {
        expect(response2.body.meta.execution_time_ms).toBeLessThan(
          response1.body.meta.execution_time_ms
        );
      }
    });
  });

  describe("Performance Metrics", () => {
    it("should include performance metrics in development", async () => {
      process.env.NODE_ENV = "development";

      const response = await testWorkflow({});

      expect(response.body.meta.performance).toBeDefined();
      expect(response.body.meta.performance).toHaveProperty("database");
      expect(response.body.meta.performance).toHaveProperty("external_apis");
    });

    it("should not include performance details in production", async () => {
      process.env.NODE_ENV = "production";

      const response = await testWorkflow({});

      expect(response.body.meta.performance).toBeUndefined();
    });
  });
});
```

### Manual Testing Checklist

- [ ] **Request ID**: Verify unique request ID is generated
- [ ] **Timestamp**: Verify ISO 8601 format
- [ ] **Execution Time**: Verify positive number in milliseconds
- [ ] **Endpoint Info**: Verify path, method, version are correct
- [ ] **Timing Breakdown**: Verify sum is close to total execution time
- [ ] **Pagination**: Verify page calculations are correct
- [ ] **Cache Info**: Verify cache hit/miss is accurate
- [ ] **Performance Metrics**: Verify only included in non-production
- [ ] **Correlation ID**: Verify propagated to external APIs
- [ ] **Client Info**: Verify IP and user agent extraction

---

## Common Mistakes

### ❌ Mistake 1: Not Initializing Timing at Start

**Wrong:**
```typescript
// Timing initialized in the middle of workflow
const start_time = Date.now();
```

**Correct:**
```typescript
// Initialize timing as first node after trigger
const workflow_start_time = Date.now();
```

### ❌ Mistake 2: Exposing Sensitive Performance Data in Production

**Wrong:**
```json
{
  "meta": {
    "performance": {
      "database_queries": [
        "SELECT * FROM users WHERE password = '...'",
        "SELECT * FROM api_keys WHERE key = '...'"
      ]
    }
  }
}
```

**Correct:**
```json
{
  "meta": {
    "performance": {
      "database": {
        "query_count": 2,
        "total_time_ms": 145
      }
    }
  }
}
```

### ❌ Mistake 3: Incorrect Timing Calculation

**Wrong:**
```typescript
// Using different time sources
const start = Date.now();
// ... operations ...
const end = performance.now(); // Different time source!
const duration = end - start;
```

**Correct:**
```typescript
// Use consistent time source
const start = Date.now();
// ... operations ...
const end = Date.now();
const duration = end - start;
```

### ❌ Mistake 4: Not Propagating Correlation ID

**Wrong:**
```typescript
// External API call without correlation ID
await fetch(external_api_url, {
  method: "POST",
  body: JSON.stringify(data),
});
```

**Correct:**
```typescript
// Propagate correlation ID to external APIs
await fetch(external_api_url, {
  method: "POST",
  headers: {
    "X-Correlation-ID": correlation_id,
  },
  body: JSON.stringify(data),
});
```

### ❌ Mistake 5: Missing Meta in Error Responses

**Wrong:**
```json
{
  "errors": [
    {
      "status": 500,
      "code": "InternalServerError",
      "message": "An error occurred"
    }
  ]
}
```

**Correct:**
```json
{
  "errors": [
    {
      "status": 500,
      "code": "InternalServerError",
      "message": "An error occurred"
    }
  ],
  "meta": {
    "request_id": "550e8400-e29b-41d4-a716-446655440000",
    "timestamp": "2024-01-15T10:30:00.000Z",
    "execution_time_ms": 245
  }
}
```

---

## Summary

### Key Takeaways

1. **Initialize timing at workflow start** - Capture accurate execution time
2. **Generate unique request IDs** - Enable request tracing
3. **Track timing segments** - Identify performance bottlenecks
4. **Include endpoint metadata** - Provide context for debugging
5. **Propagate correlation IDs** - Enable distributed tracing
6. **Add pagination metadata** - Help clients navigate results
7. **Include cache information** - Show cache effectiveness
8. **Monitor performance metrics** - Detect performance issues
9. **Protect sensitive data** - Don't expose system details in production
10. **Include meta in all responses** - Even error responses

### Quick Reference

**Basic Meta Structure:**
```json
{
  "data": {},
  "meta": {
    "request_id": "<uuid>",
    "timestamp": "<ISO8601>",
    "execution_time_ms": <number>,
    "endpoint": {
      "path": "<string>",
      "method": "<string>",
      "version": "<string>"
    }
  }
}
```

**With Timing Breakdown:**
```json
{
  "meta": {
    "timing": {
      "validation_ms": <number>,
      "database_ms": <number>,
      "processing_ms": <number>
    }
  }
}
```

**With Pagination:**
```json
{
  "meta": {
    "pagination": {
      "page": <number>,
      "per_page": <number>,
      "total_pages": <number>,
      "total_items": <number>
    }
  }
}
```

---

**Related Skills:**
- Skill 01: Critical Rules
- Skill 05: Standard Patterns
- Skill 07: Validation & Testing
- Skill 17: Error Response Standardization
