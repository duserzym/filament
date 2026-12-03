# Attach runs and publish ratios to upbdb

Choose **Database → Connection / Sign in…** (also available from **Export → Database → Connect**). Enter the server address and choose **Sign in…**. As in UPbRPy Studio, your browser opens UPbDB's own page, where you sign in with ORCID, Google, GitHub or a password and approve the app. Keep the connection dialog open while the browser returns to filament. A one-time code and matching pending state complete the sign-in; the callback never selects the server. The dialog shows the signed-in account. **Use saved sign-in** verifies the OS keychain token, and **Sign out** requests server revocation and forgets the local token (even if the server is unreachable). A failed offline revocation cannot invalidate an already issued token on the server; revoke it from the server's token settings when connected if needed.

Declining in the browser shows **Sign-in was cancelled in the browser**. Browser errors, missing or mismatched state, and expired or already-used codes end that attempt with a plain message; choose **Sign in…** to try again. The dialog never stays waiting after a returned failure. Codes last five minutes and can be exchanged only once. Failed or cancelled attempts preserve an existing saved connection. Both success and error callbacks must match the state of the pending browser sign-in; direct provider callbacks without that state are refused.

All database features share this connection and the existing `database/server` setting. Tokens use filament's own OS keychain service; if the keychain is unavailable they remain only in process memory. No token is saved in files, sessions, links or logs. The connection dialog has no password or pasted-token fields. **Use offline cache** is available after a prior connection. Fraction/batch links cannot supply a server or token. This workflow requires the TIMS reduction API deployment described in upbdb's `docs/tims-reduction-api.md`. The server now registers app `filament` with callback `filament://auth/callback`; see its `docs/authentication.md` and `docs/workflow_api.md` (TIMS desktop sign-in). Authentication source/port details are in [UPbDB auth source](upbdb-auth-source.md).

## Attach instrument evidence

Choose **Database → Attach runs**. Enter the lab UUID, add one or several run folders (or loose XLS/TRIP files), then choose **Scan / suggest**. A parent folder may contain multiple `.raw` directories, exported workbooks, reruns, aborted exports, and loose projects. Every regular raw-folder leaf is retained as evidence. Symbolic links are refused inside raw bundles. Empty or aborted workbooks remain visible and attachable; they are not selected for reduction.

The table shows the parsed barrel, position, sample, fraction and element, candidate fractions, match status, files, state and any read problem. Folder scans request suggestions in ordered batches of up to 500 names. At most ten candidates are shown per name; **more matches** marks a truncated list, whose status remains ambiguous. Check each row to confirm it. **Confirm unique matches** checks only unique suggestions. For ambiguous or missing matches, choose a candidate, enter an explicitly chosen fraction UUID, or leave the acquisition unlinked. No suggestion writes a link by itself. Choose the element if the filename and workbook cannot identify it.

**Upload confirmed runs** sends verified, content-addressed evidence with resumable chunks of at most 8 MiB. Repeat attachment compares digests with the target fraction's existing runs; unlinked runs use indexed lab/element/digest/unlinked filters, without scanning the lab catalogue. Each create also sends the round 2 `content_key`: SHA-256 of the canonical array of file kind/digest identities sorted by `(kind,sha256)`, retaining repeated files. Raw identities use the bundle manifest digest. Names, account, fraction, state and file IDs do not affect this key. The server atomically reuses one acquisition within the lab, including when two accounts attach concurrently.

A replay returns the original file IDs, creator, link, state and notes. When a confirmed row chooses a fraction for an existing unlinked acquisition, filament sends a separate link request with expected fraction null. A conflicting non-null link or element stops attachment for explicit reconciliation; replay never overwrites it. Acquisition IDs and allocation request keys are retained locally to recover interrupted replies. Each workbook in a raw directory is a separate selectable acquisition; the raw bundle may be shared. A rerun with different bytes remains separate. Unreadable workbooks retain their read error for inspection; attaching them does not certify scientific usability. Existing server acquisitions are not backfilled with content keys. For distinct real runs with byte-identical evidence, notebook callers may deliberately create separate acquisitions with `content_key:null` and distinct allocation identities; normal folder attachment deduplicates identical evidence.

## Open database evidence and reduce

Choose **Database → Open fraction / sample / batch**, choose the selector and enter its UUID. The overview is fetched in pages and batches. Select a fraction, then **Choose runs and open**. A direct `filament://fraction/<UUID>` link opens this picker for one fraction; `filament://batch/<UUID>` opens its chemistry batch. The picker exposes the current ratio and stale-date status.

Choose the workbook feeding Pb and U. When reruns exist there is no automatic choice. A missing U run is allowed. An attached Tripoli project is offered separately: choosing it invokes the existing strict source/value correspondence replay. A wrong source or incompatible project stops opening; it is never approximately aligned. Legacy per-ratio rejections retain their existing review/union behavior.

If one workbook has several exact-source `.trip` projects (for example `_U_partial.trip` and `_U_partial_MS.trip`), both stay attached and selectable. **Open** requires a project choice or the explicit **Keep workbook selection; do not import legacy rejections** choice. A default skip does not resolve an ambiguous set of projects. The chosen project file ID is pinned in revision evidence.

Downloaded bytes are SHA-256/length verified, including cached bytes. Raw manifests and member hashes are checked before opening. The local run view keeps raw files beside the selected workbook so the normal reduction controls continue to work. Perform cycle rejection and parameter changes in the normal session. Saving a session preserves its database fraction, explicit evidence selection, opened parent revision and expected-current pointer in the presentation metadata.

For an already reduced local session, choose **Database → Publish ratios → Choose attached evidence for this local session**. Enter the fraction UUID and explicitly choose the byte-identical attached workbook for each element. A raw-route session also needs its exact numerical raw inputs in an attached bundle. An original attached Tripoli project may also be pinned after strict source validation, preserving later local edits. This binds provenance while preserving the local masks and reduction results. Attach evidence first if it is absent from upbdb.

## Preview, draft and make current

Choose **Database → Publish ratios**. The authenticated author UUID is filled when returned by the connection. **Preview / refresh changes** shows the full-precision `idtims-fractions/1` row (including Fraction UID), selected file IDs, warnings, parent/expected-current IDs, and parameter, mask/history and row changes against the parent. Original per-ratio Tripoli masks require the explicit legacy-mask checkbox. Pb-only publications carry a warning.

**Publish draft** creates an immutable ratio revision without moving current. **Publish and make current** creates the draft and then requests approval with the expected pointer and parent. If another user has moved current, the draft remains saved and a conflict message asks for explicit reconciliation. Reopen/review the current fraction or use UPb Lab Review to compare the saved draft before approval; the client never silently overwrites the newer pointer. Making a ratio current retains an older date pointer and makes that date stale until a new date revision is calculated and approved.

Published content includes the ordinary engine row, independent Pb/U parameters and mappings, this fraction's session/masks/undo/redo history (excluding other open fractions), evidence IDs, versions and scientific warnings. Display precision does not alter publication precision. Volatile export/save timestamps are omitted from the publication snapshot; acquisition times are not guessed.

Preview refreshes the fraction's database link using the same snapshot and contract writer as linked file export. This pins clarification-10 identity and chemistry fields: `Spike Solution` as `<registry id>/<subfraction>/<version>`, `Spike Version UID`, full-precision spike weight, Capsule Set/Beaker, chemistry batch, source grain/spot UIDs and labels, annealing/abrasion and applied chemistry steps. Batch details supply all selected fractions in one request per chemistry batch; fractions without a batch share paged sample requests. The normal file-export rules preserve explicitly typed setup values and report disagreements. A fraction without a recorded database spike addition still publishes, with a plain warning that date reduction needs a pinned spike and weight. The original session setup is preserved; the publication snapshot carries the refreshed link.

`Sample Weight (mg)` comes from the database Fraction's `sample_weight_mg`, entered in UPb Lab. Publication retains the exact positive decimal string in the JSON row and pins `sample_weight_estimated` in the saved database-link snapshot. It uses no nominal default, dimension estimate or typed local replacement. If the database weight is missing, the row carries null and a plain warning. A later database weight or estimated-status edit counts as a publication change. No new contract column is invented for the estimated flag.

An unchanged publication reuses the current or latest ratio revision. The comparison checks the full-precision row, parameter content, session/masks/history and selected evidence. Reopening the same verified evidence creates fresh local run IDs and cache paths; those, refreshed lookup/confirmation times and parent-pointer bookkeeping do not count as scientific edits. On a match, filament retains the existing row hash, parameter set, exact session blob, evidence and original database-read timestamp. It creates no new revision or uploads. Mask, undo/redo history, mapping, parameter, chemistry or evidence changes still produce a new draft. The headless result includes `unchanged:true`, the existing revision and an explanatory message. The GUI disables **Publish draft** with **Nothing changed — already published**. If the matching revision is a draft, **Make existing revision current** remains available and uses the expected-current check; an already current match needs no pointer write.

## Pb composition publication

In **Mode → Pb composition**, confirm an IC / DS pair, select a versioned 74
spike, then choose **Results & export → Publish to upbdb**. Search sample names
and choose a fraction with `run_kind = pb_composition`. The creation dialog
asks for a fraction name, mineral, material and leach step, then requires explicit
confirmation; `L3` supplies ordinal 3. Enter the target lab UUID.

**Preview publication** verifies the originals against the saved arrays and
SHA-256 identities, stages local copies and pins the reduction, both uncertainty
covariances, summaries, masks/history, spike version/hash and expected current.
**Publish and make current** uses the existing authenticated transport, resumable
uploads, acquisition content keys and account-scoped journal. Acquisitions have
element Pb and roles `pb_ic` / `pb_ds`. A `pbcomp` version 1 parameter set and an
immutable Pb composition revision precede the expected-current update. All
canonical hashes use the ratio-revision canonical JSON encoder.

A failure names the step and retains attachments and any saved draft. Retry
reuses pinned bytes and request keys, even if originals move or the local review
changes. Unfinished saved publications are listed in the dialog after restart.
A 409 shows the returned current-change details and offers **Reload changed
current**; review and preview again before publishing. It never silently changes
an intent's expected-current pointer. Offline reduction and export use saved
sessions or local spike registries; publication requires a database spike UUID
and content hash. No live server is contacted by the synthetic tests.

## Offline and retries

A verified local evidence cache and SQLite operation journal are scoped by server and account. Offline attachment snapshots confirmed evidence locally, so originals may subsequently be moved. Database context must be fetched before offline preview; cached context retains its original read time. Revision intents pin author, database context, evidence, parameters, masks, parent and expected-current at preview time before sending. Sending an outbox does not refresh or replace those pinned inputs. Choose **Database → Send outbox** after reconnecting. Publication retries reuse exact content; upload and acquisition allocation retries retain their request keys and returned IDs. Current conflicts require review and are not automatically replayed against a newer pointer. Do not delete the app's database cache while it holds unsent work. Evidence/run views are retained locally; this release does not evict them automatically.

## Headless and notebook use

The engine client and workflow have no Qt imports. Sign in through the app first. The CLI uses its mirrored nonsecret address and the existing OS keychain. Automation may provide `UPBDB_TOKEN` through the process environment; a nonempty value takes precedence over the keychain and is never copied into it or a cache file. There is no token command-line argument. If only a process-memory token was available in the GUI, a separate CLI process needs its own authorized token; no token is copied into cache files. An explicit `--server` may select an existing connection.

```sh
python -m rawtims.upbdb_publish /path/to/invented-runs --lab-id LAB_UUID --confirm-unique --dry-run
python -m rawtims.upbdb_publish /path/to/invented-runs --lab-id LAB_UUID --confirm-unique
python -m rawtims.upbdb_publish --flush-outbox
```

`--dry-run` prints attachment digests, proposed confirmed fractions, workbook/project publication plans and warnings without server writes. Omitting `--confirm-unique` leaves suggestions unconfirmed. `--matches chosen.json` supplies explicit `{exact_run_name: fraction_uuid}` choices. `--selection choices.json` supplies `{fraction_uuid: {"Pb": "exact workbook name or file UUID", "U": "..."}}` for reruns. Ambiguous reruns leave that fraction undecided until selected. A single attached project is replayed automatically in the headless path; `--require-shared-masks` can refuse retained legacy masks; by default this explicit headless replay pipeline preserves them and publishes a warning. `--trip-selection` supplies `{fraction_uuid: {"Pb": "project UUID or exact name", "U": null}}` to choose among multiple projects or explicitly skip a project. `--make-current` opts into pointer approval; default publication is a draft.

Several projects for one selected workbook require `--trip-selection`. Each named fraction has one `trip_choices` entry per element, with the selected workbook, candidate `projects`, `choice_required`, `selected` and `explicit_skip`. Rerun selection is honored before listing projects, so a project is not listed for every rerun or replayed twice. `project_files` supplies attached file UUIDs; new files have null IDs until uploaded, so select them by exact name. `trip_choice_required:true` and the fraction's warnings identify unresolved projects. `trip_replay` includes resolved selections only; a JSON null explicitly skips replay. A project belonging to another rerun is refused rather than silently skipped.

A live batch publishes every fully decided fraction and returns `revisions` plus named `undecided` entries containing issues and candidates. The CLI prints the complete JSON result to stdout, names undecided fractions and projects on stderr, and exits **1** when any choices remain. Those fractions' evidence is still attached; no ratio revision is published for them. Resolve their choices and rerun: unchanged earlier publications are reused. Dry-run exits **0** after printing its plan, even when `ready:false` entries still need attention. Acquisition, permission, strict replay and server errors remain errors; the partial-result behavior concerns unresolved selection choices.

For notebooks, use `rawtims.upbdb.Client`, `rawtims.upbdb_publish.attach_and_publish`, or the individual functions in `rawtims.upbdb_workflow`. The transport is injectable for in-process tests. `Client.link_acquisition` and `set_acquisition_state` expose explicit expected-value checks and required notes. `acquisition_content_key` in `rawtims.upbdb_transfer` computes the wire identity from file kind/digest records; low-level `create_acquisition` callers supply it in the payload when deduplication is wanted.

Use `prepare_database_publication(client, fraction, context, session_state, author_id=...)` for a notebook preview with current database context and unchanged-publication detection, then `queue_publication`/`send_publication`. The lower-level `prepare_publication` remains a pure local writer for an already pinned `DatabaseLink`.

When opening several parent revisions, the headless workflow uses bulk details. `Client.revision_details("ratio"|"date", ids)` deduplicates IDs in first-occurrence order and sends at most 200 per request. It retries only `remaining_ids`, fetches `too_large_ids` individually, and splits defensive 413 responses before using a singleton GET fallback. Its result contains complete details in input order, omitting missing or hidden IDs; publication refuses a missing parent. Read-only POST metadata uses account- and selection-body-specific ETags/cache entries and has no allocation idempotency key. Single-fraction views retain individual reads. No dates are calculated by filament.

## Verification before deployment

Synthetic in-process tests cover canonical hashes, upload interruption/dedupe/resume, manifests, empty exports, strict Tripoli replay, selected raw/workbook evidence, draft/current/stale-date behavior, offline outboxes, and compact offscreen dialogs. A supervisor must test the deployed server's auth/storage/proxy limits, macOS Finder/LaunchServices events, Windows per-user protocol registration, and UPb Lab-to-filament browser launch. No ports, installers or live data are used by the tests.

On Windows the portable package includes `register-url-scheme.ps1` beside the executable. After moving the application to its final directory, run that script to register the current location under HKCU. The build also emits a `.reg` file for its build location. macOS uses the existing app URL-scheme declaration and the new file-open event handler. Packaging metadata was edited without building or installing anything.
