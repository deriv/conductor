import { assertEquals, assertInstanceOf } from "jsr:@std/assert@1";

import {
  classifyOpenspecFolders,
  clampMaxReposPerTick,
  EmptyRepositoryError,
  loadLastSyncedAt,
  parseAllowedOrgs,
  pickReposForTick,
  resolveHeadSha,
} from "./index.ts";

Deno.test("classifies OpenSpec change folders, including archives without proposal.md", () => {
  assertEquals(
    classifyOpenspecFolders(
      [
        { type: "tree", path: "add-search" },
        { type: "tree", path: "archive" },
        { type: "blob", path: "README.md" },
        { type: "tree", path: "nested/oops" },
      ],
      [
        { type: "tree", path: "2026-08-01-add-login" },
        { type: "blob", path: "notes.md" },
      ],
    ),
    [
      {
        specPath: "openspec/changes/add-search/proposal.md",
        status: "not_built",
      },
      {
        specPath: "openspec/changes/archive/2026-08-01-add-login/proposal.md",
        status: "implemented",
      },
    ],
  );
});

Deno.test("empty allowlist means all orgs", () => {
  assertEquals(parseAllowedOrgs(undefined), null);
  assertEquals(parseAllowedOrgs(""), null);
  assertEquals(parseAllowedOrgs("  ,  "), null);
  assertEquals(parseAllowedOrgs([]), null);
  assertEquals(
    parseAllowedOrgs("your-org, your-org-2"),
    new Set(["your-org", "your-org-2"]),
  );
  assertEquals(
    parseAllowedOrgs(["your-org", " your-org-2 "]),
    new Set(["your-org", "your-org-2"]),
  );
});

Deno.test("clamps max repos per tick to 1..500", () => {
  assertEquals(clampMaxReposPerTick(undefined), 100);
  assertEquals(clampMaxReposPerTick("100"), 100);
  assertEquals(clampMaxReposPerTick(0), 1);
  assertEquals(clampMaxReposPerTick(501), 500);
});

Deno.test("round-robins oldest repos first and caps the tick", () => {
  assertEquals(
    pickReposForTick(
      ["your-org/b", "your-org/a", "your-org/c"],
      new Map([
        ["your-org/a", "2026-08-28T00:10:00Z"],
        ["your-org/b", "2026-08-28T00:01:00Z"],
      ]),
      2,
    ),
    ["your-org/c", "your-org/b"],
  );
});

Deno.test("pages past the PostgREST 1000-row cap so no repo looks never-synced", async () => {
  const all = Array.from({ length: 1118 }, (_, index) => ({
    repository: `your-org/repo-${String(index).padStart(4, "0")}`,
    last_synced_at: "2026-08-28T03:00:00Z",
  }));
  const ranges: Array<[number, number]> = [];
  const supabase = {
    from: () => ({
      select: () => ({
        order: () => ({
          // deno-lint-ignore require-await
          range: async (from: number, to: number) => {
            ranges.push([from, to]);
            return { data: all.slice(from, to + 1), error: null };
          },
        }),
      }),
    }),
    // deno-lint-ignore no-explicit-any
  } as any;

  const lastSyncedAt = await loadLastSyncedAt(supabase);

  assertEquals(lastSyncedAt.size, all.length);
  assertEquals(ranges, [[0, 999], [1000, 1999]]);
  // The repos beyond the first page must not read back as never-synced.
  assertEquals(
    pickReposForTick(all.map((row) => row.repository), lastSyncedAt, 3),
    ["your-org/repo-0000", "your-org/repo-0001", "your-org/repo-0002"],
  );
});

Deno.test("a commitless repo reports itself empty instead of a raw 409", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = (input: string | URL | Request) => {
    const url = String(input instanceof Request ? input.url : input);
    // GitHub serves repo metadata but 409s every ref/commit read while empty.
    const body = url.endsWith("/repos/your-org/payops-it")
      ? { status: 200, payload: { default_branch: "master" } }
      : { status: 409, payload: { message: "Git Repository is empty." } };
    return Promise.resolve(
      new Response(JSON.stringify(body.payload), { status: body.status }),
    );
  };
  try {
    for (const branch of [undefined, "master"]) {
      const error = await resolveHeadSha("token", "your-org", "payops-it", branch)
        .then(() => null, (caught: unknown) => caught);
      assertInstanceOf(error, EmptyRepositoryError);
    }
  } finally {
    globalThis.fetch = realFetch;
  }
});
