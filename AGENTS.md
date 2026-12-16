# Agent notes

## CI triggers

**CI stays quiet.** Workflows run on `v*` tags, `workflow_dispatch`,
and a push to `main` that changes `release-notes/`. Never add
pull-request triggers. Ordinary pushes stay quiet.

## Review rule: no reason not to use it

Set by Yiming on 2026-12-01 for the whole lab app series. Every change and every review must pass both halves:

1. **Effortless.** It should be elegant, beautiful and effortless to use, so there is no reason not to use it. That means:
   - readable at a glance, with calm layouts that never jump;
   - sensible defaults, and essentials shown without extra clicks;
   - few steps for common tasks.
2. **Trustworthy.** It should be robust and comprehensive enough that there is also no reason not to use it. That means:
   - correct data and safe edits;
   - works offline and at scale;
   - covers the real lab workflow end to end, with no dead ends.

A change that fails either half is not finished. Say in each report how it meets both.
