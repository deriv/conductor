import { assertEquals } from "jsr:@std/assert@1";
import {
  cancelBuilderPipelinesForClosedIssue,
  handler,
  hubRunMatchesIssue,
  parseActionsRunUrl,
} from "./index.ts";

Deno.test("rejects unsigned GitHub issues payload before database access", async () => {
  Deno.env.set("GITHUB_WEBHOOK_SECRET", "test-secret");
  Deno.env.delete("SUPABASE_URL");
  Deno.env.delete("SUPABASE_SERVICE_ROLE_KEY");

  const response = await handler(
    new Request("http://localhost/sync-github-issue-state", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-github-event": "issues",
      },
      body: JSON.stringify({
        action: "closed",
        repository: { full_name: "your-org-2/production-issues" },
        issue: {
          number: 1,
          state: "closed",
          state_reason: "completed",
          closed_at: "2026-07-14T00:00:00Z",
        },
      }),
    }),
  );

  assertEquals(response.status, 401);
  assertEquals(await response.json(), { error: "Invalid webhook signature" });
});

Deno.test("parseActionsRunUrl extracts owner/repo/run id", () => {
  assertEquals(
    parseActionsRunUrl(
      "https://github.com/your-org/conductor/actions/runs/12345",
    ),
    {
      owner: "your-org",
      repo: "conductor",
      runId: "12345",
    },
  );
  assertEquals(
    parseActionsRunUrl("https://github.com/your-org/conductor/pull/1"),
    null,
  );
});

Deno.test("hubRunMatchesIssue does not treat #660 as #6601", () => {
  assertEquals(
    hubRunMatchesIssue(
      "Issue to Spec your-org/example-web-app#660 abc",
      "your-org/example-web-app",
      660,
    ),
    true,
  );
  assertEquals(
    hubRunMatchesIssue(
      "Issue to Spec your-org/example-web-app#6601 abc",
      "your-org/example-web-app",
      660,
    ),
    false,
  );
});

type Row = Record<string, unknown>;

function createFakeSupabase(state: {
  pipelines: Row[];
  stages: Row[];
  jobs?: Row[];
}) {
  function matches(row: Row, filters: Array<[string, unknown, "eq" | "in"]>) {
    return filters.every(([key, value, op]) => {
      if (op === "in") {
        return Array.isArray(value) && value.includes(row[key]);
      }
      if (key === "dashboard->>pipeline_run_id") {
        const dash =
          row.dashboard &&
            typeof row.dashboard === "object" &&
            !Array.isArray(row.dashboard)
            ? row.dashboard as Record<string, unknown>
            : {};
        return dash.pipeline_run_id === value;
      }
      return row[key] === value;
    });
  }

  function rowsFor(table: string): Row[] {
    if (table === "builder_pipeline_runs") return state.pipelines;
    if (table === "ci_browser_jobs") return state.jobs ?? [];
    return state.stages;
  }

  function from(table: string) {
    const filters: Array<[string, unknown, "eq" | "in"]> = [];
    let updatePayload: Row | null = null;
    const builder = {
      select() {
        return builder;
      },
      update(payload: Row) {
        updatePayload = payload;
        return builder;
      },
      eq(key: string, value: unknown) {
        filters.push([key, value, "eq"]);
        return builder;
      },
      in(key: string, value: unknown) {
        filters.push([key, value, "in"]);
        return builder;
      },
      then(
        onFulfilled: (result: { data: Row[]; error: null }) => unknown,
      ) {
        const rows = rowsFor(table);
        const matched = rows.filter((row) => matches(row, filters));
        if (updatePayload) {
          for (const row of matched) Object.assign(row, updatePayload);
        }
        return Promise.resolve({ data: matched, error: null }).then(
          onFulfilled,
        );
      },
    };
    return builder;
  }

  return { from };
}

Deno.test("cancels active builder pipeline and GitHub runs when issue closes", async () => {
  const state = {
    pipelines: [
      {
        pipeline_run_id: "pipe-1",
        overall_status: "in_progress",
        repository: "your-org/example-web-app",
        source_issue_number: 660,
      },
    ],
    stages: [
      {
        pipeline_run_id: "pipe-1",
        status: "in_progress",
        github_run_id: "99",
        github_run_url:
          "https://github.com/your-org/conductor/actions/runs/99",
      },
      {
        pipeline_run_id: "pipe-1",
        status: "completed",
        github_run_id: "1",
      },
    ],
    jobs: [
      {
        id: "job-1",
        status: "running",
        dashboard: { pipeline_run_id: "pipe-1" },
      },
    ],
  };
  const cancelled: string[] = [];

  const result = await cancelBuilderPipelinesForClosedIssue(
    createFakeSupabase(state) as never,
    "your-org/example-web-app",
    660,
    {
      cancelGitHubRun: async (target) => {
        cancelled.push(`${target.owner}/${target.repo}/${target.runId}`);
        return true;
      },
      listMatchingHubRuns: async () => [
        { owner: "your-org", repo: "conductor", runId: "99" },
        { owner: "your-org", repo: "conductor", runId: "100" },
      ],
    },
  );

  assertEquals(result, { pipelines: 1, stages: 1, github_runs: 2 });
  assertEquals(state.pipelines[0].overall_status, "cancelled");
  assertEquals(state.stages[0].status, "cancelled");
  assertEquals(state.stages[1].status, "completed");
  assertEquals(state.jobs?.[0].status, "cancelled");
  assertEquals(cancelled, [
    "your-org/conductor/99",
    "your-org/conductor/100",
  ]);
});

Deno.test("leaves completed pipelines alone", async () => {
  const state = {
    pipelines: [
      {
        pipeline_run_id: "pipe-1",
        overall_status: "skipped",
        repository: "your-org/example-web-app",
        source_issue_number: 660,
      },
    ],
    stages: [],
  };

  const result = await cancelBuilderPipelinesForClosedIssue(
    createFakeSupabase(state) as never,
    "your-org/example-web-app",
    660,
    { cancelGitHubRun: async () => true },
  );

  assertEquals(result, { pipelines: 0, stages: 0, github_runs: 0 });
  assertEquals(state.pipelines[0].overall_status, "skipped");
});
