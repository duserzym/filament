# UPbDB authentication source

Faithfully ported from duserzym/UPbRPy commit
`9b590873b24db1bb80946f8399cd0ec54dd39c1b` (2026-11-30):

- `UPbRPy/integration/upbdb.py`: `connect_url`, `exchange_code`, `whoami`,
  `sign_out`, keychain storage and memory fallback.
- `GUI/database.py`: `SignInDialog`, `DatabaseLinks.prompt_sign_in` and
  `complete_sign_in`.
- `GUI/launch.py`: `parse_upbr_url` cancellation and account-error messages.

The source depends on Studio's services, settings, session bundles and workers,
so it is ported rather than vendored as a standalone package. Filament keeps its
existing injectable HTTP client, settings, workers and OS URL registration.
The browser uses the same `/app/#/connect` flow and one-time code exchange;
app name/callback and keychain service are filament's own. A pending state is
required, kept only in memory, and bound to the selected server. The connection
dialog remains open while awaiting the browser. No password/token entry UI is
kept alongside this flow. The CLI's `UPBDB_TOKEN` overlay is process-only.

Callback follow-up: accepts either `code`/`state` or `error`/`state`, checking
the pending state before interpreting an error. All returned outcomes end the
attempt, including malformed or mismatched links, so retry starts with fresh
state. Cancellation/account guidance follows Studio; other browser errors use
a plain message without echoing arbitrary callback text. Expired or reused
codes (exchange HTTP 401) prompt a new sign-in and preserve any saved bearer
token: the rejected exchange carried a one-time code, not that bearer.
The server's `docs/authentication.md` and `docs/workflow_api.md` (TIMS desktop
sign-in) confirm the app, callback, state format and JSON exchange parameters.
