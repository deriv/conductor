import { assertEquals } from "jsr:@std/assert@1";

import {
  classifyFiledBugSource,
  parseAllowedOrgs,
  parseSearchIssue,
} from "./index.ts";

Deno.test("classifies verifier ahead of quality-check", () => {
  assertEquals(classifyFiledBugSource(["bug", "qa:verifier"]), "verifier");
  assertEquals(
    classifyFiledBugSource(["qa:quality-check", "qa:verifier"]),
    "verifier",
  );
  assertEquals(
    classifyFiledBugSource(["builder", "qa:quality-check"]),
    "quality_check",
  );
  assertEquals(classifyFiledBugSource(["builder", "bug"]), null);
});

Deno.test("parses GitHub search issues and skips pull requests", () => {
  assertEquals(
    parseSearchIssue({
      html_url: "https://github.com/your-org/demo/issues/9",
      title: "Broken login",
      state: "open",
      created_at: "2026-08-28T00:00:00Z",
      labels: [{ name: "qa:verifier" }, { name: "bug" }],
    }),
    {
      repository: "your-org/demo",
      issueNumber: 9,
      htmlUrl: "https://github.com/your-org/demo/issues/9",
      title: "Broken login",
      state: "open",
      source: "verifier",
      labels: ["qa:verifier", "bug"],
      githubCreatedAt: "2026-08-28T00:00:00Z",
    },
  );
  assertEquals(
    parseSearchIssue({
      html_url: "https://github.com/your-org/demo/pull/9",
      labels: [{ name: "qa:quality-check" }],
    }),
    null,
  );
});

Deno.test("empty allowlist means all orgs", () => {
  assertEquals(parseAllowedOrgs(undefined), null);
  assertEquals(
    parseAllowedOrgs("your-org, your-org-2"),
    new Set(["your-org", "your-org-2"]),
  );
});
