# Testing

## Test suite overview

| File | Type | Requires DB |
|---|---|---|
| `tests/test_schema_loader.py` | Unit – config parsing | No |
| `tests/test_duplicate_config.py` | Unit – `duplicates:` config parsing and validation | No |
| `tests/test_table_manager.py` | Unit – table manager helpers | No |
| `tests/test_auth_tokens.py` | Unit – JWT decoding hardening (`decode_token`) | No |
| `tests/test_api_records.py` | Integration – CRUD, history, revert | Yes |
| `tests/test_api_lifecycle.py` | Integration – lifecycle states, draft/publish/retire | Yes |
| `tests/test_api_import_export.py` | Integration – import/export, upsert, initial_state, import-template download | Yes |
| `tests/test_api_auth.py` | Integration – authentication, token handling | Yes |
| `tests/test_api_permissions.py` | Integration – schema-based access control | Yes |
| `tests/test_api_webhooks.py` | Integration – webhook delivery on publish/retire | Yes |
| `tests/test_validation_rules.py` | Integration – config-based validation rules, `_validation_status` | Yes |
| `tests/test_api_object_counts.py` | Integration – `GET /api/object-counts` (sidebar/home record counts), per-role visibility | Yes |
| `tests/test_api_state_counts.py` | Integration – `GET /api/records/{schema}/{object}/state-counts` (list page tab counts), per-role access | Yes |
| `tests/test_pending_link.py` | Integration – `GET /api/pending-count` and the top-bar Pending link, per-role visibility | Yes |
| `tests/test_top_bar.py` | Template rendering – top bar groups, current-page marker, API Docs link in the sidebar | Yes |
| `tests/test_duplicate_tables.py` | Integration – `_system.duplicate_flags`/`duplicate_scans`: migration 0004 matches the SQLAlchemy definition, constraints | Yes |
| `tests/test_duplicates.py` | Integration – duplicate matching core (normalisation, drafts, dismissals, incremental refresh vs rescan, interrupted scans, automatic rescan, scan audit entries) in its own schema | Yes |
| `tests/test_api_duplicates.py` | Integration – duplicate flags kept current by every write path (create, edit, revert, publish, retire, delete, import, upsert, inbound) | Yes |
| `tests/test_api_duplicates_review.py` | Integration – `/api/duplicates/...` review API, dismiss/reopen permissions per role, scan status and rescan, `duplicates` in `/api/object-counts` | Yes |
| `tests/test_duplicates_page.py` | Template rendering – Duplicates top-bar link per role (count rendered hidden), the `/duplicates` page, the notice container on a record page | Yes |
| `tests/test_templates.py` | Template rendering – page structure | Yes |
| `tests/browser/test_auth.py` | Browser – login/logout, auth redirects | Yes |
| `tests/browser/test_records.py` | Browser – list and create records | Yes |
| `tests/browser/test_edit_delete.py` | Browser – edit, delete, reason enforcement | Yes |
| `tests/browser/test_lifecycle.py` | Browser – draft/publish/retire state machine | Yes |
| `tests/browser/test_history_revert.py` | Browser – history view and revert | Yes |
| `tests/browser/test_import_export.py` | Browser – CSV/TSV import, CSV export download, import-template panel/download | Yes |
| `tests/browser/test_admin.py` | Browser – users page and audit log | Yes |
| `tests/browser/test_validation_rules.py` | Browser – validation-rule confirm/override banner | Yes |
| `tests/browser/test_list_state_counts.py` | Browser – per-state counts on the list page tabs and next to "Show deleted" | Yes |
| `tests/browser/test_record_counts.py` | Browser – record counts in the sidebar and home page cards, locale formatting | Yes |
| `tests/browser/test_duplicates.py` | Browser – Duplicates link/pill counts, review page (dismiss, reopen, rescan), record-page notice, import message | Yes |

Unit tests run anywhere. Integration and template tests require a PostgreSQL test database and are automatically skipped when `TEST_DATABASE_URL` is not set. Browser tests additionally require the Playwright Chromium binary (see below).

## Tested versions

miniMDM supports Python 3.11 or newer and PostgreSQL 15 or newer. CI (`.github/workflows/ci.yml`) tests these combinations on every push and pull request:

| Suite | Python | PostgreSQL |
|---|---|---|
| API, unit and template tests | 3.11, 3.12, 3.13, 3.14 | 16 |
| API, unit and template tests | 3.14 | 15 and 18 |
| Browser tests (Playwright) | 3.14 | 16 |

So PostgreSQL 15 and 18 are only tested with Python 3.14, and PostgreSQL 17 is not tested at all: it sits between two tested versions and no miniMDM code depends on what changed in it. A combination outside the table (for example Python 3.12 with PostgreSQL 18, or PostgreSQL 17) is expected to work but has not been run by CI. Python 3.15 and newer is not supported yet, see [known_issues.md](known_issues.md). The Docker image (`Dockerfile`, Python 3.13) and `docker-compose.yml` (PostgreSQL 16) pin their own versions; both combinations are in the table, but CI does not build the image itself.

The CI jobs run on GitHub's `ubuntu-latest` image, and the browser job installs Chromium with `playwright install chromium --with-deps`, which only works on Ubuntu versions the locked Playwright release supports. When GitHub moves `ubuntu-latest` to a newer Ubuntu, that step can fail before any test runs with `Playwright does not support chromium on ubuntuNN.NN-x64`. The fix is to upgrade Playwright (`uv lock --upgrade-package playwright --upgrade-package pytest-playwright`), as was done for Ubuntu 26.04, which needs Playwright 1.61 or newer (hence the `playwright>=1.61.0` floor in `pyproject.toml`).

When you change the matrix in `ci.yml`, update this table, the requirement lines in `README.md`, `CONTRIBUTING.md`, `docs/installation.md` and `docs/deployment.md`, and the CI sentence in `CLAUDE.md`.

---

## Browser (end-to-end) tests

The browser test suite drives a real Chromium browser against a live miniMDM server to verify that the UI behaves correctly from a user's perspective. These tests complement the API integration tests by catching template bugs, JavaScript errors, and full user flows.

### Prerequisites

Install the Playwright Chromium binary once per machine (this is separate from the Python package):

```bash
uv run playwright install chromium
```

The `playwright` and `pytest-playwright` packages are already included in the `dev` dependency group and are installed by `uv sync --group dev`.

### Running browser tests

**Headless (silent, default — same as CI):**

```bash
TEST_DATABASE_URL=postgresql://minimdm:your_password@localhost:5432/minimdm_test \
  uv run pytest tests/browser/ -v
```

**Headed (a real browser window opens — useful when writing or debugging tests):**

```bash
TEST_DATABASE_URL=postgresql://minimdm:your_password@localhost:5432/minimdm_test \
  uv run pytest tests/browser/ --headed
```

**Slow-motion (headed, 500 ms between each action — useful for stepping through a failing test):**

```bash
TEST_DATABASE_URL=postgresql://minimdm:your_password@localhost:5432/minimdm_test \
  uv run pytest tests/browser/ --headed --slowmo 500
```

**Run all suites together:**

```bash
TEST_DATABASE_URL=postgresql://minimdm:your_password@localhost:5432/minimdm_test \
  uv run pytest tests/ -v
```

### How browser tests work

Each test session spins up a real `uvicorn` subprocess on port 8765, pointing at `TEST_DATABASE_URL`. A dedicated `browser` schema is synced from `tests/browser/test_config.yaml`. An admin user (`browser_admin`) is pre-created in the test database before the server starts.

A `clean_browser_records` fixture (autouse) truncates all `browser`-schema tables and audit log entries before each test, so tests are fully isolated. The server process is terminated when the session ends.

All tests skip automatically when `TEST_DATABASE_URL` is not set, consistent with the rest of the test suite.

### Writing browser tests: gotchas

- **Never use `page.wait_for_function("js string")`.** Evaluating a string as JavaScript violates the app's CSP (`script-src 'self' 'unsafe-inline'`). Use locator-based waits instead, e.g. `expect(locator).not_to_have_text(...)`.
- **Scope button locators to their container.** `button:has-text('Publish')` is ambiguous because both the header button and the modal's confirm button carry that text. Use e.g. `#publish-modal-backdrop .mdm-btn-primary`.
- **Wait for action buttons to be visible before clicking.** `#btn-publish`, `#btn-retire` and `#btn-delete` start as `display:none` and are shown by JavaScript after an async fetch, so waiting for `.mdm-attrs` is not enough. Use `page.wait_for_selector("#btn-X:visible")`.
- **Use auto-retrying assertions after a reload.** After `window.location.reload()` the old DOM is still present when Playwright resumes, so a direct assertion can read stale content. Use `expect(locator).to_have_text("new value")`, which retries.
- **Scope dialog locators to the dialog.** `.modal-backdrop .modal` also matches the hidden help modal, so Playwright's strict mode rejects it. The generic confirm dialog built by `mdmDialog()` (dismiss, reopen, rescan) is `#mdm-dlg`, with `#mdm-dlg-ok` for its confirm button and `#mdm-dlg-reason` for its reason field.
- **The browser suite only logs in as the admin (`browser_admin`).** Per-role behaviour (Viewer, Editor, Publisher) is covered by the API tests, not by browser tests.

### What the browser tests cover

**`test_auth.py`**
- Login page renders for unauthenticated users
- Successful login redirects to home and shows the username in the header
- Wrong password shows an inline error and stays on the login page
- Logout redirects to `/login`
- Direct navigation to a protected route redirects to `/login`

**`test_records.py`**
- Company list page loads and finishes rendering records
- Admin sees the New record button
- New record form submits and navigates to the detail page
- A record created via API appears in the list

**`test_edit_delete.py`**
- Editing a record updates the values shown on the draft detail page
- Edit form pre-fills current field values
- Deleting a record redirects to the object list
- Soft-deleted records do not appear in the default active list view
- A reason supplied at deletion is stored and visible in the record history
- Saving an `audited_item` (require_change_reason) without a reason shows an inline server error

**`test_lifecycle.py`**
- Editing an active record creates a draft with a different UUID
- The draft detail page shows the Publish button
- Publishing a draft navigates back to the original active record with the Retire button visible
- Retiring an active record transitions it to Retired and hides the Edit and Retire buttons
- Creating a `governed_item` (requires_draft) produces a Draft record directly

**`test_history_revert.py`**
- A newly created record shows a Version 1 INSERT entry in history
- A reason supplied during an edit is visible in the draft's history entry
- Reverting to an earlier version (via the `window.prompt` dialog) restores the original field values

**`test_import_export.py`**
- Clicking Export CSV in the Tools menu triggers a `.csv` file download
- Uploading a CSV file via the import modal adds records to the list
- Uploading a TSV file via the import modal adds records to the list
- A non-JSON error response from the import endpoint shows an error message instead of hanging on "Importing…" forever
- Uploading a non-UTF-8 CSV file shows a clear error message instead of hanging
- The "Need a template?" panel stays collapsed until toggled, then shows the field legend
- Clicking a template download button (CSV/TSV/JSON) in the revealed panel triggers a real file download

**`test_admin.py`**
- User Management page renders with the correct heading
- The `browser_admin` user appears in the users table
- The "N users · N active · N admins" summary line keeps its parts and separator dots apart
- The blue Admin pill meets WCAG AA text contrast (4.5:1) in both light and dark theme
- Creating a user via the New user modal adds them to the table
- Audit Log page renders with the correct heading
- After creating a record, its INSERT entry appears in the audit log filtered by schema
- The Auth Events tab shows login activity for the admin user

**`test_validation_rules.py`**
- A rule violation on submit shows a persistent banner (not the auto-dismissing generic error) listing the violated attribute and rule, with "Save anyway" and "Cancel" buttons
- Cancel dismisses the banner without saving and without navigating away from the form
- "Save anyway" resubmits with `confirm_validation_override=true`, saves the record, and the resulting detail page shows the "Invalid" badge

**`test_list_state_counts.py`**
- Each state tab (Active / Draft / Retired / All states) shows its count, zero included, with the exact value as a tooltip
- Switching tabs does not change the tab counts; the "Show deleted (N)" number follows the selected tab and matches the rows ticking the checkbox reveals
- Deleting a row from the list refreshes the tab counts, the deleted count and the sidebar count without a reload
- Editing a record (draft +1) and publishing it again (draft -1) are reflected on the next visit, and the superseded edit draft is not counted as deleted
- A page restored from the back/forward cache reloads its counts
- Numbers use the browser locale (`1,234` in en-US, `1.234` in de-DE) and are abbreviated above 99,999

**`test_record_counts.py`**
- Each sidebar entry shows the active record count for its object (zero included)
- An admin sees a pending-drafts pill next to the count of an object with drafts, and no pill where there are none
- The home page cards show the same counts
- Counts are formatted with the browser locale (`1,234` in en-US, `1.234` in de-DE) and numbers above 99,999 are abbreviated
- Hovering a sidebar entry underlines the object name only, not the counts beside it
- The Pending link leads the top bar, shows the drafts count, stays visible at zero, and filling in the count does not move the other items
- The top bar has three groups separated by dividers, the current top-bar page is underlined, the theme toggle's `aria-pressed` follows the theme, and API Docs sits at the bottom of the sidebar and not in the top bar

## Setting up the test database

Create a dedicated database so tests never touch your production data:

```sql
CREATE DATABASE minimdm_test;
GRANT ALL PRIVILEGES ON DATABASE minimdm_test TO minimdm;
-- Required on PostgreSQL 15 and newer (public schema no longer grants CREATE):
GRANT CREATE ON SCHEMA public TO minimdm;
```

Run these commands as a superuser, for example:

```bash
psql -U postgres -c "CREATE DATABASE minimdm_test;"
psql -U postgres -c "GRANT ALL PRIVILEGES ON DATABASE minimdm_test TO minimdm;"
psql -U postgres -d minimdm_test -c "GRANT CREATE ON SCHEMA public TO minimdm;"
```

The test fixture creates all required schemas and tables automatically at the start of each test run, and drops the `test` schema when the run finishes. No manual schema setup is needed.

## Running the tests

**All tests** (unit tests run; integration tests run if `TEST_DATABASE_URL` is set):

```bash
TEST_DATABASE_URL=postgresql://minimdm:your_password@localhost:5432/minimdm_test \
  uv run pytest tests/ -v
```

**Unit tests only** (no database needed):

```bash
uv run pytest tests/test_schema_loader.py tests/test_table_manager.py tests/test_auth_tokens.py -v
```

**Integration and template tests only:**

```bash
TEST_DATABASE_URL=postgresql://minimdm:your_password@localhost:5432/minimdm_test \
  uv run pytest tests/test_api_records.py tests/test_api_lifecycle.py \
               tests/test_api_import_export.py tests/test_api_auth.py \
               tests/test_api_permissions.py tests/test_templates.py -v
```

**With coverage report:**

```bash
TEST_DATABASE_URL=postgresql://minimdm:your_password@localhost:5432/minimdm_test \
  uv run pytest tests/ --cov=app --cov-report=term-missing
```

**`test_duplicates.py`** (the browser suite logs in as the admin only; who may dismiss or rescan is covered by the API and template tests)
- The sidebar shows an amber pill with the number of open duplicate groups beside an object and the top-bar Duplicates link shows the total; with no duplicates there is no pill or count, but the link is still there
- Filling in the top-bar count does not move any other top-bar item (their bounding boxes are identical with and without it)
- The review page lists a group with its rule name and record count, the values as entered (never the normalised match key), and marks only the column its rule compares; the Open and Dismissed tabs show their counts
- Dismissing a group (with a reason) removes it, updates the tab counts, the sidebar pill and the top-bar count; the Dismissed tab shows who dismissed it and why; Reopen brings it back
- Cancelling the dialog or pressing Escape changes nothing
- In a group of three, one record can be dismissed on its own and the others stay flagged
- Section headings match the Pending page (plain-text schema tag and counts, no pills, no underline on hover, same heading style)
- A flagged record's page shows the notice with the rule, the record's own value and the other record, and "Not a duplicate" dismisses it; an unflagged record shows no notice
- Rescan opens a dialog with the number of records to read and the last scan, then updates the "Last scan" line; the stale-flags banner offers a primary "Rescan now" while the header Rescan button stays secondary
- A completed scan appears on the audit log's Auth Events tab
- The import result links to the Duplicates page

## What the integration tests cover

**`test_auth_tokens.py`** (unit, no database)
- `decode_token` round trip, tampered signature, and a signature segment with non-Base64URL junk appended all behave correctly (`None` for invalid tokens)
- A token whose header is a ~100,000-level nested JSON array returns `None` instead of raising an uncaught `RecursionError` (regression for PyJWT GHSA-8wjv-2p76-3863; fails on PyJWT 2.13.0)

**`test_api_records.py`**
- Create, list (with pagination), get, update, soft-delete
- `include_deleted` query parameter
- Case-insensitive search across string columns
- History entries after INSERT, UPDATE, and DELETE
- Revert to a previous version
- Revert a deleted record (regression: version numbering must not reset to 1)
- 404/400 responses for unknown objects, missing records, and invalid UUIDs

**`test_api_lifecycle.py`**
- New records default to `active` state
- `?state=` filter on list: `active`, `draft`, `retired`, `all`
- Draft copy on edit: PUT on active creates a draft alongside; active is unchanged
- Second PUT on the same active record reuses the existing draft rather than creating a second
- PUT on a draft updates it in place (no new draft created)
- System columns (`_state`, `_draft_of_id`) are silently ignored if included in the request body
- Publish: applies draft data to the active record, soft-deletes the draft, writes `PUBLISH` history entry
- Publish returns 404 for non-draft records and unknown IDs
- Retire: transitions active → retired, writes `RETIRE` history entry
- Retire returns 404 for drafts, already-retired records, and unknown IDs
- Full draft → edit → publish workflow end-to-end
- Export `?state=` filter works correctly for active and draft
- History entries snapshot `_state` on create and on lifecycle transitions

**`test_api_auth.py`**
- Unauthenticated requests return 401
- Login with valid and invalid credentials
- Token revocation (logout)
- Permission grant and revoke events are logged in the audit log
- A `/static`-prefixed path (e.g. a schema named `staticdata`) is not treated as public — only `/static/…` is
- Auth state is read from the database on every request: a demoted admin loses admin access immediately; a password change (admin-set or via reset link) invalidates existing sessions; the login token carries a password fingerprint (`pwv`); tokens issued before `pwv` existed stay valid until they expire

**`test_api_permissions.py`**
- Setting a permission creates or updates the row (all three flags: read/write/publish)
- Deleting a permission removes the row
- Non-admin users are blocked from schemas they have no grant for
- Read-only users cannot write
- A write-only (Editor) permission is blocked from `/publish` and `/retire` (403)
- A `can_publish=true` (Publisher) user succeeds at both `/publish` and `/retire`
- Granting `can_publish` alone also sets `can_write` (publish implies write)
- A real Publisher-role user is still blocked by `allow_direct_active_import: false` (role doesn't override the object-level flag)
- `GET /api/config` only lists schemas the user can read (same rule as `GET /api/schemas`)
- Reverting an **active** record and editing a **retired** record (`PUT`, and an upsert import as draft that matches a retired record) need Publisher — an Editor gets 403 and the record is unchanged; a Publisher succeeds; an Editor can still revert a **draft**
- The HTML object pages (list, detail, history: read; new, edit: write) return 403 without the schema permission — and 403, not 404, for an unknown object, so names can't be probed

**`test_api_import_export.py`**
- Export CSV, TSV, and JSON (empty table and with data)
- Export excludes soft-deleted records
- Export respects `?state=` filter
- CSV, TSV, and JSON import (insert-only)
- Upsert: update on key match, insert when no match, mixed batches
- Upsert creates correct history entries for updated records
- Import with `initial_state=draft` creates records as drafts
- 400 responses for invalid JSON and unknown upsert keys
- 400 response (not an unhandled `UnicodeDecodeError`) for non-UTF-8 CSV and UTF-16 TSV files
- Per-row import errors return the database's one-line message, never the SQL statement or its bound parameters
- `_coerce_value` accepts native JSON booleans, numbers and datetimes (JSON import, inbound push) and raises `ValueError` for values it can't convert
- CSV/TSV export neutralises cells starting with `=`, `+`, `-`, `@` (CWE-1236 formula injection); JSON export and ordinary values are untouched; a CSV export re-imported as an upsert round-trips the original value
- Import template: CSV/TSV return headers only by default and one example row with `?examples=true`; a `reference` attribute's column is `{attr}_id`, not the bare attribute key, and its example value is left blank (no fabricated UUID)
- Import template (JSON): the single placeholder row is always present (unlike CSV/TSV, a JSON array has no header row) — `""` for text-like attributes and `null` for boolean/numeric/date/reference when `examples` is omitted; with `examples=true`, boolean and numeric values are native JSON types (`true`, `1`), not quoted strings, while date stays a quoted ISO string
- The generated CSV example row, taken as-is, imports successfully (round-trip); unknown object and invalid `format` return 404/422

**`test_validation_rules.py`**
- Full rule catalog: `min`/`max`, `char_class: alpha|alnum` (Unicode-aware), `required_if` (value- and presence-scoped), `forbidden_if_absent`, `compare`
- A violation returns 422 with `confirmation_required` and `validation_rule_violations`; `?confirm_validation_override=true` saves with `_validation_status: "invalid"` and a `VALIDATION_OVERRIDE` audit event, on both create and every `update_record` branch
- Cross-field rules are checked against the full merged record on update, not just the submitted fields (editing only one side of a `compare` or `required_if` pair)
- Hard constraints (a genuine type-coercion failure) are never overridable, regardless of `confirm_validation_override`
- A client cannot set `_validation_status` directly in the request body — it's always recomputed
- Publish never blocks on an invalid record and recomputes `_validation_status` fresh (both the brand-new `requires_draft` draft and the draft-of-an-existing-active-record publish paths)
- Bulk import (plain, `?upsert_key=` upsert, and inbound webhook push) never hard-fails a row/push over a rule violation, and flags it correctly
- A rule that cannot work is reported by `rule_warnings()`, ignored by `record_violations()`, and never stops the config from loading: missing attribute references, invalid `compare.op`/`char_class`, incompatible `compare` types (integer/numeric are compatible), bounds and `equals` values that don't fit the column, and rules a `reference` attribute can't follow; `POST /api/config/reload` returns the warnings
- `min`/`max` on number and date attributes (inclusive bounds, quoted and fractional values, whole-day date bounds) and `required_if.equals` read as the compared column's type
- Rules on and against `reference` attributes on every write path (create, edit, publish, revert, import, upsert, inbound)
- A config with unquoted YAML dates loads into JSON-serialisable form, so the pages that embed it still render
- Revert recomputes `_validation_status` (to `invalid` when restoring rule-violating values and back to `valid`)
- Inbound push accepts a native JSON boolean and answers 422 (not 500) for a value that can't be coerced to its column type
- Rules flag but never crash: `compare` across a naive and a timezone-aware date (create and update), `char_class` on a native JSON number for a string attribute, and `record_violations()` on incomparable types all return a violation instead of an uncaught 500

**`test_api_state_counts.py`**
- Counts per state and per deleted state; an empty object returns zeros
- Tab counts equal the list endpoint's `total` for every state (with and without `include_deleted`), so the UI numbers cannot drift from the rows
- A published edit draft is not counted as deleted; a deleted stand-alone draft is
- Counts follow create → edit → publish → retire
- Viewer, Editor and Publisher all get the full breakdown; no access → 403, unauthenticated → 401, unknown object → 404

**`test_api_object_counts.py`**
- Admin sees `active` and `pending` counts for every configured object, including zero-count objects
- Soft-deleted records are never counted; editing an active record counts once as active and once as pending
- Viewers and Editors get `active` only; Publishers get `pending` too
- A user without access to a schema gets no entry for it; an unauthenticated request is rejected

**`test_pending_link.py`**
- `GET /api/pending-count` counts drafts for Admins and Publishers, excludes soft-deleted drafts, and returns 0 for Editors, Viewers and users without access
- The Pending link is rendered for Admins and Publishers (even with no drafts) and not for Editors or Viewers, and it comes first in the top bar
- `/pending` itself still renders for a Viewer: only the link is hidden

**`test_top_bar.py`**
- API Docs is a sidebar link (new tab, `rel="noopener"`, visible to Viewers) and not a top-bar link
- The top bar has three groups for an Admin and two for a Viewer (no empty work group)
- Exactly one top-bar link carries `aria-current="page"` on Pending, Users and Audit Log, and none on other pages
- The theme button exposes `aria-pressed`

**`test_api_query_params.py`**
- `?role=master` returns only active (golden) records
- `?role=draft` returns only draft candidate records
- `?role=master` excludes draft records from results
- `?role=xyz` (invalid value) returns HTTP 400 with list of valid values
- `?role=` and `?state=` combined always returns HTTP 400 regardless of whether values agree

**`test_schema_loader.py`** (governance metadata)
- `owner` and `steward` are parsed from YAML object config into the normalized dict
- Objects without `owner`/`steward` default both fields to `None`
- Existing `test_defaults_filled` asserts `owner: None` and `steward: None` on object level

**`test_templates.py`**
- Every page type (home, list, new, detail, edit, history) renders HTTP 200
- Unknown object returns 404
- New-record form renders without a 500 error (regression: `record_id` was missing from context)
- New-record form outputs `null` for `record_id` in the script block
- Edit form contains the record UUID in the script block
- Column headers in the list page follow config order, not alphabetical order
- `objConfig` JSON embedded in the list page preserves attribute insertion order (regression: Jinja2 `tojson` was applying `sort_keys=True`)
- Owner and steward are displayed on the list page when configured on the object
- Owner/steward block is absent when neither field is set

**`test_duplicate_config.py`** (unit, no database)
- Objects without a `duplicates` block get an empty rule list and the default `dismissed_by: editor`; the installation-wide `rescan` defaults to `on_rule_change`
- Rules are parsed with their defaults (`normalize: text`, an unnamed rule is named after its fields)
- An invalid `rescan`, `dismissed_by` or `normalize` value, an unknown or repeated field, and a duplicate rule name are validation errors; a structurally wrong block (not a mapping, empty `fields`, a bad identifier) raises when the config is loaded

**`test_duplicate_tables.py`**
- The SQLAlchemy definitions of `_system.duplicate_flags` and `duplicate_scans` match the database, and re-running migration 0004 from scratch (in a rolled-back transaction) creates the same columns and indexes
- The flag status is constrained, a record can be flagged once per rule and match, and can sit in two groups

**`test_duplicates.py`** (own schema and `TableManager`, not the shared `client`)
- Matching: exact and normalised values, punctuation kept apart from spacing (`a@bc.com` is not `ab@c.com`), empty values never match, `digits`, composite rules need every field, date/integer/numeric/reference fields are compared exactly
- Drafts: a draft copy never matches its own golden record, a new draft matches an active record, a draft edit moves the record between groups and publishing keeps it consistent, delete and retire dissolve groups
- Dismissals survive unrelated edits, are dropped when the value changes, and are reopened when a newcomer joins
- A full rescan equals the incremental result, finds records written without a check, keeps dismissals, and purges flags of removed rules; the fingerprint and `needs_rescan` follow the rules; indexes follow the rules
- A requested rescan is cleared only by a scan that began after it; `only_if_needed` skips work that is already done; an interrupted scan leaves the flags and scan state untouched and releases its lock
- Automatic rescan after a config load scans changed objects in the background, only reports in `manual` mode, and purges flags when all rules are removed
- Every completed scan writes one `DUPLICATE_SCAN` audit entry with its trigger; skipped and interrupted scans write none

**`test_api_duplicates.py`**
- Each write path flags and clears duplicates: create, edit of an active record (draft copy), edit of a draft in place, publish (both branches) and revert, retire, delete, import (inline and upsert), a failed strict import (no flags left behind), a big import (committed first, scanned in the background, request remembered if the scan never runs) and inbound pushes (new draft, update, draft copy of an active record)
- Objects without rules are untouched: no `possible_duplicates`, no `duplicate_check`

**`test_api_duplicates_review.py`**
- Listing, pagination, `counts` for both statuses, `fields`, the `dismissed` status, draft copies shown through their golden record, flags of removed rules ignored
- Dismiss and reopen (one record, a whole group, repeated, invalid input, a flag of another object), a newcomer reopening a dismissed group, a reason required when the object requires one
- Per role: Viewers and users without access are refused everywhere; an Editor may dismiss under `dismissed_by: editor` but not `publisher`; a Publisher may dismiss under `publisher`; only an Admin may rescan
- Scan status and rescan (including a held lock showing `running` and blocking a second scan), and the `duplicates` figure in `/api/object-counts` (writers only, objects with rules only)

**`test_duplicates_page.py`**
- The top-bar Duplicates link is rendered by the server for writers (not Viewers), sits in the work group, carries `aria-current` on its own page, and its count is rendered `hidden` inside CSS-reserved space, so filling it in cannot shift the bar
- `/duplicates` has a section per object with rules, a Rescan button for admins only, the per-column and rule data for the script, and refuses Viewers and users without access
- A record page has the notice container for writers on objects with rules, and not for Viewers or objects without rules

## Test isolation

Each integration test that creates or modifies data requests the `clean_records` fixture, which deletes all rows from the test schema tables before the test runs. The session-scoped `client` fixture creates the schema once for the whole run and drops it on teardown. Tests that only read HTML (template tests) do not need `clean_records`.

Because the `client` fixture is session-scoped and shares one app instance, a test must never mutate app-wide state (for example by calling the config reload endpoint): it would change the configuration for every test that runs after it. Tests that need a config of their own (`test_duplicates.py`, `test_table_manager.py`) create a dedicated schema with their own `TableManager` and engine and drop it afterwards. The duplicate-detection test objects (`dup_item`, `dup_governed_item`, `dup_audited_item`) live in `SAMPLE_CONFIG`, and `clean_records` also clears their flags, scan state and `DUPLICATE_SCAN` audit entries.

## Known test gaps (pre-next-release)

Found via a full coverage audit: the v0.5.0 manual test plan cross-checked against the automated suite, plus a broader sweep of API/UI surfaces. To be closed before the next release. Grouped by priority.

### Backend behavior — no coverage at any level
- **Rate limiting**: none of the 10/min login, 10/min import, or 120/min inbound limits are ever driven to a 429.
- **Security headers**: `SecurityHeadersMiddleware` output (CSP, `X-Frame-Options`, `X-Content-Type-Options`) is never asserted.
- **Webhook SSRF guard**: `_is_private_ip()` in `schema_loader.py`, which blocks webhook URLs targeting private/loopback addresses, has zero test exercise.
- **`POST /api/config/reload` validation path**: only the admin/auth boundary (401/403) is tested — no test posts malformed YAML or an invalid parent/reference and checks the validation-error response.
- **Natural JWT/reset-token expiry**: explicit revocation (logout) and reset-token reuse-after-consumption are both tested; a token that's simply timed out (past `exp`) is not.
- **Webhook non-delivery on draft creation**: the existing test for `requires_draft` only asserts `_state == "draft"`; it doesn't verify `record.created` was actually suppressed.

### UI copy/interaction — behavior exists and may be API-tested, but never driven through a browser
- State filter label "Active (Master)"; detail-page state badges are covered, the filter label text is not.
- Help modal (Lifecycle states / Source & provenance / Import & Export sections) — no test ever opens it.
- Audit log user-filter typing/clearing, on both Data Changes and Auth Events tabs (only the underlying `?user=` query param is tested).
- Source metadata strip text ("Source: erp / ERP-001") on the detail page.
- "Show deleted" checkbox toggle (the `include_deleted` API param is tested).
- Inbound-keys admin UI — Keys tab, generate-key modal, revoke button (the API is fully tested in `test_api_inbound.py`).
- Password-reset form driven end-to-end through the browser (the API flow, including reuse rejection, is solidly tested).
- Column-header click-to-sort (API sorting itself is tested in `test_api_query_params.py`).
- Child-record panels and reference dropdowns on detail/form pages.
- Client-side numeric `badInput` validation before submit.
- Deleted-reference display-name resolution and "deleted" badge when a record references a soft-deleted record — the `include_deleted` primitive is tested on the record's own endpoint, but not the display-time resolution behavior on a referencing record.

### Documentation debt
If you add tests for a gap listed here, update the relevant table entry in the same PR so this file stays accurate.
