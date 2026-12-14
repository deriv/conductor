# Saga Pattern for Distributed Transactions

**Skill 22: Saga Pattern for Distributed Transactions**

**When to use:** When implementing multi-step transactions across multiple services that need rollback capability, such as order processing, account creation with multiple steps, or complex workflows requiring compensation logic.

---

## Overview

This skill covers the **Saga pattern** for managing distributed transactions with compensation logic. This pattern is NOT present in the existing codebase.

**What's Already in the Repo:**
- ✅ Sequential workflows with branches
- ✅ Parallel execution
- ✅ Error handling with response builders

**What's NEW in This Skill:**
- 🆕 Saga coordinator with compensation
- 🆕 Transaction state tracking in Redis
- 🆕 Automatic rollback on failure
- 🆕 Saga recovery and resume
- 🆕 Compensation action patterns

---

## Saga Coordinator Pattern

### Pattern Overview

A Saga is a sequence of local transactions where each transaction has a compensating transaction to undo its effects. If any step fails, all previous steps are compensated (rolled back) in reverse order.

**Example:** Provisioning a customer account in an external system involves:
1. Reserve account ID → Compensate: Release account ID
2. Create account in external service → Compensate: Delete account
3. Insert into database → Compensate: Delete from database
4. Send email → Compensate: Send cancellation email

### Implementation

**File: `nodes/saga-coordinator-<uuid>/main.ts`**

```typescript
import { Redis } from "@upstash/redis";
import { logging } from "@buildship/utils";

type SagaStep = {
  name: string;
  action_workflow_id: string; // BuildShip workflow ID for action
  compensation_workflow_id: string; // BuildShip workflow ID for compensation
  action_input: Record<string, any>;
  compensation_input: Record<string, any>;
};

type NodeInputs = {
  saga_id: string;
  steps: SagaStep[];
  upstash_url: string;
  upstash_token: string;
  buildship_project_id?: string;
};

type NodeOutput = {
  success: boolean;
  completed_steps: string[];
  failed_step?: string;
  compensated: boolean;
  saga_state: "completed" | "failed" | "compensating" | "compensated";
  results: Record<string, any>;
};

async function executeWorkflow(
  workflowId: string,
  input: Record<string, any>,
  projectId?: string
): Promise<any> {
  // Call BuildShip workflow using Execute Workflow pattern
  const url = projectId
    ? `https://buildship.run/execute/${projectId}/${workflowId}`
    : `https://buildship.run/execute/${workflowId}`;

  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });

  if (!response.ok) {
    throw new Error(`Workflow execution failed: ${response.status}`);
  }

  return response.json();
}

export default async function sagaCoordinator(
  nodeInputs: NodeInputs,
  options: { logging: typeof logging }
): Promise<NodeOutput> {
  const { saga_id, steps, upstash_url, upstash_token, buildship_project_id } = nodeInputs;
  const { logging } = options;

  const redis = new Redis({
    url: upstash_url,
    token: upstash_token,
  });

  const sagaKey = `saga:${saga_id}`;
  const completedSteps: string[] = [];
  const results: Record<string, any> = {};

  try {
    // Initialize saga state
    await redis.hset(sagaKey, {
      state: "executing",
      started_at: new Date().toISOString(),
    });

    // Execute each step
    for (const step of steps) {
      logging.log(`Executing saga step: ${step.name}`);

      // Mark step as executing
      await redis.hset(sagaKey, `step:${step.name}`, "executing");

      // Execute action workflow
      const result = await executeWorkflow(
        step.action_workflow_id,
        step.action_input,
        buildship_project_id
      );

      results[step.name] = result;

      // Mark step as completed
      await redis.hset(sagaKey, `step:${step.name}`, "completed");
      completedSteps.push(step.name);

      logging.log(`Saga step completed: ${step.name}`);
    }

    // All steps completed
    await redis.hset(sagaKey, {
      state: "completed",
      completed_at: new Date().toISOString(),
    });

    await redis.expire(sagaKey, 86400); // Keep for 24 hours

    logging.log(`Saga ${saga_id} completed successfully`);

    return {
      success: true,
      completed_steps: completedSteps,
      compensated: false,
      saga_state: "completed",
      results,
    };
  } catch (error: any) {
    logging.error(`Saga step failed: ${error.message}, starting compensation`);

    // Mark saga as compensating
    await redis.hset(sagaKey, {
      state: "compensating",
      failed_at: new Date().toISOString(),
      error: error.message,
    });

    // Compensate in reverse order
    for (let i = completedSteps.length - 1; i >= 0; i--) {
      const stepName = completedSteps[i];
      const step = steps.find((s) => s.name === stepName);

      if (!step) continue;

      try {
        logging.log(`Compensating step: ${stepName}`);

        await redis.hset(sagaKey, `step:${stepName}`, "compensating");

        // Execute compensation workflow
        await executeWorkflow(
          step.compensation_workflow_id,
          step.compensation_input,
          buildship_project_id
        );

        await redis.hset(sagaKey, `step:${stepName}`, "compensated");

        logging.log(`Step compensated: ${stepName}`);
      } catch (compensationError: any) {
        logging.error(`Compensation failed for ${stepName}: ${compensationError.message}`);
        
        // Mark compensation failure but continue
        await redis.hset(sagaKey, `step:${stepName}`, "compensation_failed");
      }
    }

    // Mark saga as compensated
    await redis.hset(sagaKey, {
      state: "compensated",
      compensated_at: new Date().toISOString(),
    });

    await redis.expire(sagaKey, 86400);

    return {
      success: false,
      completed_steps: completedSteps,
      failed_step: completedSteps[completedSteps.length] || "unknown",
      compensated: true,
      saga_state: "compensated",
      results,
    };
  }
}
```

**Usage in Workflow:**

```
Trigger (POST /create-account)
  → Generate Saga ID
  → Saga Coordinator
      Step 1: Reserve Account ID (compensate: Release ID)
      Step 2: Create External Account (compensate: Delete Account)
      Step 3: Insert to Database (compensate: Delete from DB)
      Step 4: Send Welcome Email (compensate: Send Cancellation)
  → Branch: Success?
      ├─ Yes → Return Account Details
      └─ No → Return Error (compensation already done)
```

---

## Saga Recovery Pattern

### Pattern Overview

Resume or retry a failed saga from the last successful step.

### Implementation

**File: `nodes/saga-recovery-<uuid>/main.ts`**

```typescript
import { Redis } from "@upstash/redis";
import { logging } from "@buildship/utils";

type NodeInputs = {
  saga_id: string;
  upstash_url: string;
  upstash_token: string;
};

type NodeOutput = {
  saga_state: string;
  completed_steps: string[];
  can_resume: boolean;
  last_successful_step?: string;
};

export default async function sagaRecovery(
  nodeInputs: NodeInputs,
  options: { logging: typeof logging }
): Promise<NodeOutput> {
  const { saga_id, upstash_url, upstash_token } = nodeInputs;
  const { logging } = options;

  const redis = new Redis({
    url: upstash_url,
    token: upstash_token,
  });

  const sagaKey = `saga:${saga_id}`;

  try {
    // Get saga state
    const sagaData = await redis.hgetall(sagaKey);

    if (!sagaData || Object.keys(sagaData).length === 0) {
      logging.log(`Saga ${saga_id} not found`);
      return {
        saga_state: "not_found",
        completed_steps: [],
        can_resume: false,
      };
    }

    const state = sagaData.state as string;
    const completedSteps: string[] = [];
    let lastSuccessfulStep: string | undefined;

    // Extract completed steps
    for (const [key, value] of Object.entries(sagaData)) {
      if (key.startsWith("step:") && value === "completed") {
        const stepName = key.replace("step:", "");
        completedSteps.push(stepName);
        lastSuccessfulStep = stepName;
      }
    }

    const canResume = state === "executing" || state === "failed";

    logging.log(`Saga ${saga_id} state: ${state}, completed steps: ${completedSteps.length}`);

    return {
      saga_state: state,
      completed_steps: completedSteps,
      can_resume: canResume,
      last_successful_step: lastSuccessfulStep,
    };
  } catch (error: any) {
    logging.error(`Saga recovery error: ${error.message}`);
    throw error;
  }
}
```

---

## Summary

### What's NEW (Not in Existing Code)

1. **Saga Coordinator** - Distributed transaction management
2. **Automatic Compensation** - Rollback on failure
3. **Saga State Tracking** - Track progress in Redis
4. **Saga Recovery** - Resume failed sagas

### Example: Retrofitting an Existing Workflow

A typical lock-based account-creation workflow could benefit from the Saga pattern:

**Current approach:**
```
Acquire Lock → Validate → Create Account → Release Lock
```

**With Saga pattern:**
```
Saga Coordinator:
  Step 1: Acquire Lock (compensate: Release Lock)
  Step 2: Validate Rules (compensate: None)
  Step 3: Create External Account (compensate: Delete Account)
  Step 4: Insert to DB (compensate: Delete from DB)
  Step 5: Send Email (compensate: Send Cancellation)
```

If Step 4 fails, Steps 3, 2, 1 are automatically compensated.

### Quick Reference

**Define Saga Steps:**
```typescript
const steps = [
  {
    name: "reserve_inventory",
    action_workflow_id: "workflow-id-1",
    compensation_workflow_id: "workflow-id-comp-1",
    action_input: { item_id: "123" },
    compensation_input: { item_id: "123" },
  },
];
```

**Execute Saga:**
```typescript
const result = await sagaCoordinator({
  saga_id: orderId,
  steps,
  upstash_url,
  upstash_token,
});

if (!result.success) {
  // Compensation already executed
  logging.log(`Saga failed, ${result.completed_steps.length} steps compensated`);
}
```

---

**Related Skills:**
- Skill 18: Complex Branch Conditions (conditional workflows)
- Skill 20: Advanced Redis Caching (state management)
