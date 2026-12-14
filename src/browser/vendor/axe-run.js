() => {
  if (!window.axe || typeof window.axe.run !== "function") {
    return Promise.resolve({ error: "axe_not_loaded" });
  }
  return window.axe
    .run(document, {
      runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag22aa"] },
    })
    .then((results) => ({
      url: location.href,
      testEngine: results.testEngine,
      timestamp: results.timestamp,
      violations: (results.violations || []).map((v) => ({
        id: v.id,
        impact: v.impact,
        help: v.help,
        helpUrl: v.helpUrl,
        tags: v.tags,
        nodes: (v.nodes || []).slice(0, 25).map((n) => ({
          target: n.target,
          html: String(n.html || "").slice(0, 300),
          failureSummary: n.failureSummary,
        })),
      })),
      incomplete: (results.incomplete || []).map((v) => ({
        id: v.id,
        impact: v.impact,
        help: v.help,
        nodes: (v.nodes || []).slice(0, 10).map((n) => ({
          target: n.target,
          html: String(n.html || "").slice(0, 200),
        })),
      })),
    }))
    .catch((err) => ({
      error: "axe_run_failed",
      message: String((err && err.message) || err),
    }));
}
