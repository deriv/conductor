import { assertEquals } from "jsr:@std/assert@1";

import {
  aggregateCoreOpenApiResult,
  collectSourceSyncResults,
} from "../_shared/core-openapi-sync.ts";

Deno.test("collectSourceSyncResults continues after a failing source", async () => {
  const calls: string[] = [];
  const errors: string[] = [];

  const { sources, failures } = await collectSourceSyncResults(
    ["a.json", "b.json", "c.json"],
    async (filePath) => {
      calls.push(filePath);
      if (filePath === "b.json") {
        throw new Error("boom");
      }
      return { status: "synced", source_file: filePath };
    },
    (filePath, error) => {
      errors.push(`${filePath}:${error}`);
    },
  );

  assertEquals(calls, ["a.json", "b.json", "c.json"]);
  assertEquals(failures, [{ path: "b.json", error: "boom" }]);
  assertEquals(errors, ["b.json:boom"]);
  assertEquals(sources, [
    { status: "synced", source_file: "a.json" },
    { status: "error", source_file: "b.json", error: "boom" },
    { status: "synced", source_file: "c.json" },
  ]);
});

Deno.test("aggregateCoreOpenApiResult reports partial_failure with failures list", () => {
  const result = aggregateCoreOpenApiResult(
    [
      { status: "synced", source_file: "a.json" },
      { status: "error", source_file: "b.json", error: "boom" },
    ],
    [{ path: "b.json", error: "boom" }],
    42,
  );

  assertEquals(result.status, "partial_failure");
  assertEquals(result.failed_sources, 1);
  assertEquals(result.failures, [{ path: "b.json", error: "boom" }]);
  assertEquals(result.duration_ms, 42);
});

Deno.test("aggregateCoreOpenApiResult stays synced when every source succeeded", () => {
  assertEquals(
    aggregateCoreOpenApiResult(
      [{ status: "synced", source_file: "a.json" }],
      [],
      1,
    ).status,
    "synced",
  );
  assertEquals(
    aggregateCoreOpenApiResult(
      [
        { status: "skipped", source_file: "a.json" },
        { status: "skipped", source_file: "b.json" },
      ],
      [],
      1,
    ).status,
    "skipped",
  );
});
