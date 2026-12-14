# Advanced RudderStack Patterns

**Skill 21: Advanced RudderStack Patterns**

**When to use:** When implementing advanced analytics patterns beyond basic event tracking, including batch events, user lifecycle tracking, and analytics error handling.

---

## Overview

This skill covers **advanced RudderStack patterns** not covered by the existing `track-event-rudderstack` and `identity-event-rudderstack` nodes.

**What's Already in the Repo:**
- ✅ Track Event (with validation for specific events)
- ✅ Identity Event
- ✅ Event property validation
- ✅ Non-blocking analytics (shouldAwait parameter)

**What's NEW in This Skill:**
- 🆕 Batch event tracking (multiple events in one call)
- 🆕 User lifecycle event sequences
- 🆕 Analytics retry with exponential backoff
- 🆕 Event queuing for offline/failed requests
- 🆕 Analytics health monitoring

---

## Batch Event Tracking

### Pattern Overview

Send multiple events in a single API call to reduce network overhead and improve performance.

**Difference from existing code:** Existing `track-event-rudderstack` sends one event at a time. This batches multiple events.

### Implementation

**File: `nodes/rudderstack-batch-events-<uuid>/main.ts`**

```typescript
import axios from "axios";
import { logging } from "@buildship/utils";

type Event = {
  userId?: string;
  anonymousId?: string;
  event: string;
  properties?: Record<string, any>;
  timestamp?: string;
};

type NodeInputs = {
  events: Event[];
  write_key: string;
  data_plane_url: string;
  common_traits?: Record<string, any>; // Applied to all events
};

type NodeOutput = {
  success: boolean;
  events_sent: number;
  failed_events: number;
  status_code?: number;
  message?: string;
};

export default async function rudderstackBatchEvents(
  nodeInputs: NodeInputs,
  options: { logging: typeof logging }
): Promise<NodeOutput> {
  const { events, write_key, data_plane_url, common_traits = {} } = nodeInputs;
  const { logging } = options;

  if (events.length === 0) {
    return {
      success: true,
      events_sent: 0,
      failed_events: 0,
      message: "No events to send",
    };
  }

  try {
    // Build batch payload
    const batch = events.map((event) => ({
      userId: event.userId,
      anonymousId: event.anonymousId,
      event: event.event,
      properties: event.properties || {},
      traits: common_traits,
      timestamp: event.timestamp || new Date().toISOString(),
      type: "track",
    }));

    const headers = {
      "Content-Type": "application/json",
      Authorization: `Basic ${Buffer.from(write_key + ":").toString("base64")}`,
    };

    logging.log(`Sending batch of ${events.length} events to Rudderstack`);

    const response = await axios.post(
      `${data_plane_url}/v1/batch`,
      { batch },
      { headers }
    );

    logging.log(`Batch events sent successfully: ${response.status}`);

    return {
      success: true,
      events_sent: events.length,
      failed_events: 0,
      status_code: response.status,
      message: `Successfully sent ${events.length} events`,
    };
  } catch (error: any) {
    const statusCode = error.response?.status || 500;
    const errorMessage = `Batch event tracking failed: ${error.message}`;
    logging.error(errorMessage);

    // Don't throw - analytics should not break workflow
    return {
      success: false,
      events_sent: 0,
      failed_events: events.length,
      status_code: statusCode,
      message: errorMessage,
    };
  }
}
```

**Usage in Workflow:**

```
Trigger (Process Order)
  → Process Order
  → Collect Events (order_created, order_confirmed, inventory_updated)
  → Batch Events to Rudderstack
  → Return Success
```

---

## User Lifecycle Event Sequencing

### Pattern Overview

Track complete user lifecycle with proper event sequencing and state management.

**Difference from existing code:** Existing code tracks individual events. This tracks sequences with state.

### Implementation

**File: `nodes/track-user-lifecycle-<uuid>/main.ts`**

```typescript
import axios from "axios";
import { Redis } from "@upstash/redis";
import { logging } from "@buildship/utils";

type LifecycleStage =
  | "anonymous"
  | "signed_up"
  | "email_verified"
  | "profile_completed"
  | "review_requested"
  | "account_ready"
  | "first_order"
  | "active_member";

type NodeInputs = {
  user_id: string;
  current_stage: LifecycleStage;
  previous_stage?: LifecycleStage;
  event_properties?: Record<string, any>;
  write_key: string;
  data_plane_url: string;
  upstash_url: string;
  upstash_token: string;
};

type NodeOutput = {
  success: boolean;
  stage_updated: boolean;
  events_sent: number;
};

export default async function trackUserLifecycle(
  nodeInputs: NodeInputs,
  options: { logging: typeof logging }
): Promise<NodeOutput> {
  const {
    user_id,
    current_stage,
    previous_stage,
    event_properties = {},
    write_key,
    data_plane_url,
    upstash_url,
    upstash_token,
  } = nodeInputs;
  const { logging } = options;

  const redis = new Redis({
    url: upstash_url,
    token: upstash_token,
  });

  const stageKey = `user:lifecycle:${user_id}`;

  try {
    // Get current stage from Redis
    const storedStage = await redis.get(stageKey);

    // Validate stage progression (prevent going backwards)
    const stageOrder: LifecycleStage[] = [
      "anonymous",
      "signed_up",
      "email_verified",
      "profile_completed",
      "review_requested",
      "account_ready",
      "first_order",
      "active_member",
    ];

    const currentIndex = stageOrder.indexOf(current_stage);
    const storedIndex = storedStage ? stageOrder.indexOf(storedStage as LifecycleStage) : -1;

    if (storedIndex >= currentIndex) {
      logging.log(`User ${user_id} already at stage ${storedStage}, skipping ${current_stage}`);
      return {
        success: true,
        stage_updated: false,
        events_sent: 0,
      };
    }

    // Track lifecycle event
    const event = {
      userId: user_id,
      event: `Lifecycle: ${current_stage}`,
      properties: {
        ...event_properties,
        lifecycle_stage: current_stage,
        previous_stage: previous_stage || storedStage,
        stage_index: currentIndex,
      },
      timestamp: new Date().toISOString(),
      type: "track",
    };

    const headers = {
      "Content-Type": "application/json",
      Authorization: `Basic ${Buffer.from(write_key + ":").toString("base64")}`,
    };

    await axios.post(`${data_plane_url}/v1/track`, event, { headers });

    // Update stage in Redis
    await redis.set(stageKey, current_stage);

    logging.log(`User ${user_id} lifecycle updated: ${storedStage || "new"} → ${current_stage}`);

    return {
      success: true,
      stage_updated: true,
      events_sent: 1,
    };
  } catch (error: any) {
    logging.error(`Lifecycle tracking error: ${error.message}`);

    // Don't throw - analytics should not break workflow
    return {
      success: false,
      stage_updated: false,
      events_sent: 0,
    };
  }
}
```

---

## Analytics Retry with Exponential Backoff

### Pattern Overview

Retry failed analytics calls with exponential backoff to handle transient failures.

**Difference from existing code:** Existing RudderStack nodes don't retry on failure.

### Implementation

**File: `nodes/rudderstack-track-with-retry-<uuid>/main.ts`**

```typescript
import axios from "axios";
import { logging } from "@buildship/utils";

type NodeInputs = {
  user_id: string;
  event: string;
  properties?: Record<string, any>;
  traits?: Record<string, any>;
  write_key: string;
  data_plane_url: string;
  max_retries?: number;
  initial_delay_ms?: number;
};

type NodeOutput = {
  success: boolean;
  attempts: number;
  final_status?: number;
};

async function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export default async function rudderstackTrackWithRetry(
  nodeInputs: NodeInputs,
  options: { logging: typeof logging }
): Promise<NodeOutput> {
  const {
    user_id,
    event,
    properties = {},
    traits = {},
    write_key,
    data_plane_url,
    max_retries = 3,
    initial_delay_ms = 1000,
  } = nodeInputs;
  const { logging } = options;

  const payload = {
    userId: user_id,
    event,
    properties,
    traits,
    timestamp: new Date().toISOString(),
    type: "track",
  };

  const headers = {
    "Content-Type": "application/json",
    Authorization: `Basic ${Buffer.from(write_key + ":").toString("base64")}`,
  };

  for (let attempt = 0; attempt < max_retries; attempt++) {
    try {
      const response = await axios.post(
        `${data_plane_url}/v1/track`,
        payload,
        { headers, timeout: 5000 }
      );

      logging.log(`Event tracked successfully on attempt ${attempt + 1}`);

      return {
        success: true,
        attempts: attempt + 1,
        final_status: response.status,
      };
    } catch (error: any) {
      const isLastAttempt = attempt === max_retries - 1;
      const isRetryable = error.response?.status >= 500 || error.code === "ECONNABORTED";

      if (!isRetryable || isLastAttempt) {
        logging.error(`Event tracking failed after ${attempt + 1} attempts: ${error.message}`);
        
        return {
          success: false,
          attempts: attempt + 1,
          final_status: error.response?.status,
        };
      }

      // Exponential backoff
      const delay = initial_delay_ms * Math.pow(2, attempt);
      logging.log(`Retry attempt ${attempt + 1} failed, retrying in ${delay}ms`);
      await sleep(delay);
    }
  }

  return {
    success: false,
    attempts: max_retries,
  };
}
```

---

## Summary

### Key Takeaways

1. **Batch Events** - Reduce API calls by batching multiple events
2. **Lifecycle Tracking** - Track user progression through stages
3. **Retry Logic** - Handle transient failures gracefully
4. **Non-Blocking** - Analytics never breaks main workflow

### What to Use When

| Pattern | Use When |
|---------|----------|
| Existing `track-event-rudderstack` | Single event, standard tracking |
| **NEW** Batch Events | Multiple events at once |
| **NEW** Lifecycle Tracking | User progression tracking |
| **NEW** Track with Retry | Critical events that must be tracked |

---

**Related Existing Nodes:**
- `track-event-rudderstack` (workflows/create-mt-5-account-internal-PXBl)
- `identity-event-rudderstack` (workflows/update-profile)
- Skill 19: Meta Response Tracking (analytics metadata)
