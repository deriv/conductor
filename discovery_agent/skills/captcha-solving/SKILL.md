---
name: captcha-solving
description: Handles CAPTCHA challenges encountered during browser automation — including Google reCAPTCHA v2 checkbox, image-grid challenges, and invisible reCAPTCHA v3. Because reCAPTCHA widgets are served from a cross-origin domain (recaptcha.google.com), their iframe content is inaccessible to the browser tool. This skill describes the correct resolution paths — token injection via a third-party solving service, or pausing to ask the user to solve manually.
---

# CAPTCHA Solving

## Important: Why Direct Iframe Interaction Does Not Work

reCAPTCHA v2 and v3 widgets are served inside iframes from `recaptcha.google.com` — a **cross-origin** domain relative to any application under test. The browser tool explicitly states:

> "Cross-origin iframe content is not accessible."

This means:

- `action: snapshot` with `frame=iframe[src*="recaptcha"]` returns empty content or an error — no refs are injected into the cross-origin frame.
- `action: act kind=click` on the "I'm not a robot" checkbox is impossible — the checkbox ref never appears in any snapshot.
- The image-grid challenge (`iframe[src*="recaptcha/api2/bframe"]`) is also cross-origin and equally inaccessible.

**Do not attempt to snapshot or click inside the reCAPTCHA iframe.** It will always fail.

---

## When to Use This Skill

Invoke this skill whenever:

- A page shows "I'm not a robot" / reCAPTCHA checkbox
- A Google sign-in page is blocked after clicking **Next** with a CAPTCHA prompt
- An image grid challenge appears
- A CAPTCHA iframe appears after a form submission or login attempt

---

## Step 0 — Confirm a CAPTCHA Is Present

Take a **snapshot** of the main page (no `frame` parameter).

Look for any of these indicators in the snapshot output:

- An `<iframe>` element whose `src` contains `recaptcha` (visible in the accessibility tree as an iframe node)
- Text like "I'm not a robot", "Verify you're not a robot", or "Security check" in the surrounding page content
- A form submission that is rejected with a generic "verify" message

**If none of these appear, there is no active CAPTCHA.** Return to the interrupted flow and proceed normally.

**Never use raw HTML to detect a CAPTCHA.** Raw HTML may contain hidden CAPTCHA elements that are not shown to the user.

---

## Resolution Paths

### Path A — Token Injection (Preferred, Requires a Solving Service)

If a third-party CAPTCHA solving service token is available (e.g. provided by the user, or a `CAPTCHA_API_KEY` environment variable is configured):

**Step A1 — Extract the reCAPTCHA site key from the page**

Use `evaluate` to read the site key from the page — this is a read-only operation on the main page, not the cross-origin iframe, so it is permitted:

```
action: act
kind: evaluate
fn: |
  const el = document.querySelector('[data-sitekey]');
  if (el) return el.getAttribute('data-sitekey');
  const m = document.documentElement.innerHTML.match(/"sitekey"\s*:\s*"([^"]+)"/);
  return m ? m[1] : null;
```

**Step A2 — Obtain a solution token**

Pass the site key and the current page URL to the solving service. The service returns a `g-recaptcha-response` token string. (This step requires human or API intervention outside the browser tool — ask the user to provide the token if no automated service is configured.)

**Step A3 — Inject the token into the page**

Use `evaluate` to write the token into the hidden textarea that reCAPTCHA uses and dispatch the required callback:

```
action: act
kind: evaluate
fn: |
  const ta = document.getElementById('g-recaptcha-response');
  if (ta) {
    ta.value = '<TOKEN>';
    ta.dispatchEvent(new Event('change', { bubbles: true }));
  }
  if (typeof ___grecaptcha_cfg !== 'undefined') {
    const clients = ___grecaptcha_cfg.clients;
    const id = Object.keys(clients)[0];
    if (id !== undefined && clients[id] && clients[id]['']) {
      clients[id][''].callback('<TOKEN>');
    }
  }
```

Replace `<TOKEN>` with the actual token string received from the solving service.

**Step A4 — Verify and continue**

Take a snapshot. If the form or flow has advanced past the CAPTCHA gate, proceed normally. If the token was rejected (form still blocked), report the failure and ask the user for guidance.

---

### Path B — Ask the User to Solve Manually (Fallback)

If no solving service is available or Path A is not applicable, stop and ask the user:

> "I've hit a reCAPTCHA on this page. The reCAPTCHA widget is served inside a cross-origin iframe
> (`recaptcha.google.com`), which means the browser automation tool cannot see or interact with the
> checkbox or image-grid challenge.
>
> To continue, please:
> 1. Open the browser directly and solve the CAPTCHA manually.
> 2. Let me know once it's done, and I'll continue from where I left off.
>
> Alternatively, if you have a 2captcha / Anti-Captcha API key, share it and I can attempt token
> injection instead."

Wait for the user to confirm before proceeding.

---

## Step 1 — After CAPTCHA Is Cleared

Once the user confirms (or token injection succeeds), verify that the CAPTCHA gate is gone:

1. Take a snapshot of the main page.
2. Confirm the reCAPTCHA iframe is no longer blocking the flow (the form or next-step button should now be interactive).
3. Continue the interrupted flow from where it was blocked.

---

## Step 2 — Handle Invisible reCAPTCHA v3

reCAPTCHA v3 runs silently in the background — there is no checkbox or image grid. If a form submission is blocked and the page shows a generic "please verify" message without any visible widget:

1. Wait 5 seconds (v3 scores are assigned on page interaction).
2. Scroll the page slowly to generate interaction signals.
3. Re-attempt the form submission.
4. If still blocked, report that Google's risk score is too low. The agent cannot raise the score and cannot proceed without human intervention or a v3 token from a solving service.

---

## Handling Failures

| Situation | Action |
|---|---|
| reCAPTCHA iframe visible but no solving service available | Use Path B — ask user to solve manually |
| Token injection accepted but form still blocked | Report failure with snapshot; ask user for guidance |
| reCAPTCHA v3 blocks submission after scroll/wait | Report risk-score block; ask user to solve or provide token |
| New challenge type not covered above | Take a snapshot, describe what is visible, ask the user for guidance |
| Google shows "Try again" indefinitely | Report that Google has flagged the session; recommend the user clear cookies or switch accounts |

---

## Notes

- reCAPTCHA iframes are **cross-origin** (`recaptcha.google.com`). Their DOM is **not accessible** — do not attempt to use `frame=` to snapshot or interact with them. Any such attempt will return empty content or an error.
- The `evaluate` calls in Path A target the **main page** (not the iframe), which is permitted.
- Google may show multiple successive challenges before accepting a token — this is normal; retry token injection with a fresh token if needed.
- If the session has already solved a CAPTCHA recently, Google may skip it entirely. Check the snapshot before invoking this skill.
