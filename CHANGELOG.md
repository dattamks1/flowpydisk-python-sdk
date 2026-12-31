# Changelog

All notable changes to this package are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses
[Semantic Versioning](https://semver.org/). While the version is 0.x, a
release may break the API. Each new release raises the last number: 0.3.1, 0.3.2 and so on.

## [Unreleased]

## [0.3.2] - 2026-12-31

A key of the US or the EU finds its own address, and a file can be replaced only if nobody changed it. Nothing in 0.3.1 is removed.

### Added

- With no `base_url`, `FlowpyDisk(key)` and `Data(key)` call the region the key is from: `https://app.flowpydisk.com/us` for a key such as `fd_us_...` or `fdd_us_...`, and `/eu` for the EU. A key with no mark is from India and works as before. A `base_url` that you pass is used as it is. In the rare case that an older key of India happens to begin with `fd_us_` or `fd_eu_` (`fdd_us_`, `fdd_eu_`), pass `base_url` yourself.
- The error `WrongRegion`, for a 421 `wrong_region`: the workspace or key belongs to another region than the one that answered. The message names the address to use.
- `if_match=` on `files.replace_content`, `storage.restore_versions`, `upload.upload_content` and `upload.complete_content`. Give the `content_etag` you last read: a file changed since then is refused with a 412 and left as it is.
- `approval_id=` on permanent deletes, publishing and some other deletes, for an API key that is set to ask before deleting or sending.
- `knowledge.get_text_index` gives the words read from a file or another item, whole or in passages.
- `tables.get_rows` reads one row.

### Fixed

- `verify_webhook` returns `False` for a signature with characters outside ASCII. It used to raise `TypeError`.

### Changed on the server

- A replaced file's answer carries `edit_check` when the call did not check for a newer version. Its `replaced` names the version you wrote over.
- Saving a fact that is there already gives that fact back with `already_saved`, not a second one.

## [0.3.1] - 2026-12-28

Fixes for lists, large uploads and lost answers. Nothing in 0.3.0 is removed.

### Added

- `data.jobs.iter`, `data.webhooks.iter_deliveries`, and `deleted=` on `data.workspaces.iter`.

### Fixed

- `paginate` reads every page of a list that gives fewer rows than asked for, follows a list that pages by cursor, and ends on a list that has no pages. Before, it could stop after the first page or never end.
- `files.upload` sends a large file in parts, as it always said. It used to read the whole file into memory and send it in one request. A part that fails gets a new link and up to three tries, with a wait between them.
- `files.replace_content` works. Every call used to be refused with `object_key_required`.
- The last step of an upload and of a replacement is sent again after a 429, a 5xx or a dropped connection, in both clients. Before, one lost answer failed an upload whose bytes had all arrived.
- A delete that was done but answered 5xx no longer raises `NotFound` when the retry finds nothing. A delete of something that was never there still does.
- An id of `.`, `..` or nothing raises `ValueError`. It used to reach another address.
- `data.memories.iter` takes `cursor=`, as the other lists do.
- A file that changes while it is being sent raises `FlowpyDiskError` with the code `file_changed`, not an error of the transport.

### Changed on the server

- `version=` on `data.records.put` and `data.records.delete` in a store collection is refused with a 400 (use `if_version=`). It used to be ignored, so the call overwrote or deleted a newer record.
- A record whose new text is not read for facts loses the facts read from its old text. Those you edited stay, also when a file is replaced while facts are off.
- For raw requests, a search filter sent beside `query` (`tags`, `kinds` and the rest) or under a misspelt name is refused with a 400. It used to be ignored. This client already sends them inside `filter`.

## [0.3.0] - 2026-12-28

Replace a file and keep its id, write many records in one call, and make short-lived keys for a web page. Nothing in 0.2.0 is removed.

### Added

- `data.files.replace`, `begin_replace` and `complete_replace` put new bytes behind the same file id. The old version is removed for good and can't be restored.
- `data.browser_keys.create` and `delete`: a read only key for a web page, for the origins you name. It lasts 15 minutes unless you say otherwise, and 1 hour at most.
- `atomic=` on `data.records.batch`, which now takes store collections too.
- `date_precision` on `data.memories.create` and `update`: `day`, `week`, `month` or `year`.
- The errors `BatchRefused`, `ReplacementClosed` and `RequestTooLarge`.

### Changed

- `data.records.batch` always sends an `Idempotency-Key`, so it is retried after a 429, a 5xx or a dropped connection.

## [0.2.0] - 2026-12-27

The `Data` client covers the whole developer data API: scopes, links, your own facts, test keys and webhooks. Read the breaking changes before you upgrade.

### Removed

- **Breaking:** nine `workspaces` operations. An API key can no longer make these calls, so do them in the FlowpyDisk web app: `delete_workspaces`, `transfer_ownership_workspaces`, `update_members` (change a role), `delete_members` (remove a member), `invites_workspaces` (send an invitation), `resend_invites`, `get_code_invites`, `code_invites` and `get_link_invites`.
- **Breaking:** `auth.create_sign_in_code`. Sign-in by WhatsApp code has ended. Use the emailed code below.

### Changed

- **Breaking:** `auth.create_verify` now checks an emailed sign-in code (`POST /auth/email-code/verify`). It used to check a WhatsApp code.
- **Breaking:** a call that gets no answer (no connection, a dropped one, a timeout) raises `ConnectionFailed`, a `FlowpyDiskError`. It used to raise the `httpx` error, which is now its `__cause__`.
- Reads, and writes sent with an `idempotency_key`, are sent again after a dropped connection. Any other write is not, because it may have been made.
- A write that names the version it expects carries its own `Idempotency-Key`, so its retry is no longer reported as a `VersionConflict` with itself.
- A retry waits at most 60 seconds, whatever `Retry-After` says.
- `Data.as_reader` needs `visible_to` with at least one label, or `all=True`.

### Added

- `auth.create_send`, which emails a sign-in code, and `auth.create_second_step_send` and `auth.create_second_step_verify` for two-step sign-in.
- `Data`: `memories.update` and `memories.delete`, and the error `FactNotCurrentError` with `current_id`.
- `Data`: `workspaces.wait_until_ready`, which waits for a new workspace's storage.
- `Data`, scopes: `workspaces.create(..., scopes="required")`, `workspaces.require_scopes`, `scope=` on what you write, and `as_reader` for a client that reads as one of your customers.
- `Data`: `links` (create, batch, list, iter, follow, get, delete) and `workspaces.set_links`.
- `Data`: `memories.create`, which writes your own facts.
- `Data`: `workspaces.describe` and `workspaces.set_descriptions` for written descriptions and tags, `workspaces.erase` to delete everything of one boundary or label, and `jobs` (list, get, wait).
- `Data`: `workspaces.restore`, and `workspaces.list(deleted=True)`.
- `EstimateOverBalance`, with the `estimate`, when the free credits do not cover the work.
- `approval_id` on the two canvas card operations that can need a person's approval.
- `Data.search`: filters by tag and along links, and each hit's links. `usage`: split by boundary, and for one workspace.
- `Data.search` and `memories.search`: `mode_reason` in the reply says why `auto` ran as `keyword` (no credits, or meaning search is not available).
- `Data.search`: `full_text`, `min_score`, `include_facts`, `facts_limit` and `fold`. `memories.search`: `min_score` and `fold`.
- `Data`: `webhooks` (list, get, deliveries), to read a workspace's webhooks and what was sent. They are made and changed in the Data console.
- `Data`: test keys (`fdd_test_...`) and the test workspace. `workspaces.create(..., mode="test")`, and `account` names the key's `mode`.
- `KeyLimitReached`, `StorageNeedsCredits` and `TestWorkspaceFull`, each with the numbers of the reply.
- `rag.list_search(..., include="rows")`: a passage that is a table's row comes as a `row`, with its table, in a space whose table rows are indexed.

## [0.1.03] - 2026-12-20

PyPI lists this release as 0.1.3 (it drops the leading zero). It adds a second client, `Data`, for the developer data API.

### Added

- `flowpydisk.Data`, the client for developer accounts and `https://app.flowpydisk.com/data/v1`: `me`, `credits`, `usage`, `workspaces`, `collections`, `records` (store and sync collections, `if_version=` and `version=`, `batch`), `files` (upload, list, get, update, delete, restore, download links), `backups`, `search` (keyword, semantic, auto) and `memories` (facts: list, iter, get, search, extract).
- Indexing controls: `workspaces.set_indexing`, `workspaces.index`, `workspaces.index_status`, `files.index`, `files.forget_index`, `collections.set_index`, `collections.index`, and the facts switch `workspaces.set_facts`.
- Data API error classes: `OutOfCredits`, `CapabilityOff`, `WorkspaceLimit`, `RecordTooLarge`, `CollectionModeConflict` and others, each a subclass of an existing error class.
- Operations from the app API as of 2026-12-20.


## [0.1.02] - 2026-12-09

PyPI lists this release as 0.1.2 (it drops the leading zero).

### Fixed

- The `User-Agent` header and `flowpydisk.__version__` report the released version. 0.1.01 sent `flowpydisk-python/0.0.2`.

## [0.1.01] - 2026-12-09

PyPI lists this release as 0.1.1 (it drops the leading zero).

### Changed

- **Breaking:** the seven redirect operations (the storage raw file, project and chat attachment content, two canvas images, the public meet card and the admin support attachment) return `{"download_url": ...}` instead of `None`. The redirect is not followed. A redirect with no `Location` raises `FlowpyDiskError`. A 304 still returns `None`.

### Added

- 43 operations from the API as of 2026-12-09, among them the `memory` namespace (memories, history, supersede, retract, restore, search, import and export), the `projects` namespace (projects, members, statuses, access requests, tasks, comments and attachments), and `nudge_awaiting_reply` for mail.
- `index.py` documents the `facts` readiness of an item (`state`, `passages_total`, `passages_read`).

## [0.1.0] - 2026-11-30

This is a minor bump (first 0.1.x release) because it adds a new `activity` namespace and changes retry behaviour: a POST is now retried when an `idempotency_key` is passed.

### Added

- Operations from the API as of 2026-11-30 (759 in all), among them a new `activity` namespace (`activity.list_activity()`), duplicate and archive-job reads for files, `storage.extract_files()`, `storage.create_zip()`, batch uploads (`create_batch()`, `complete_batch()`), booking page questions, awaiting-reply mail, tags, and workspace avatars.
- Every generated write takes `idempotency_key=`, sent as the `Idempotency-Key` header. A call with a key is retried on 429 and 5xx whatever its verb, and every attempt carries the same key.
- Every header the API documents is a keyword argument, for example `if_match=` on a file content update, so a write can refuse to overwrite a newer version. A header left unset is not sent.

### Changed

- The missing-key message points to Settings > Developer.

## [0.0.6] - 2026-11-22

### Added

- Operations from the API as of 2026-11-22, third release:
  - `workspaces.create_join()` joins a workspace with an invite's short code.
  - `collab.get_rating_meetings()` and `collab.update_rating_meetings()` read and save a call-quality rating.
  - `mail.summary_threads()` makes a short summary of a mail thread (charged as an AI question). `mail.get_summary_threads()` reads the kept one.
  - `account.list_marketing()` reads the product updates and offers opt-in.
  - Usage answers carry `ai_units.topup_next_expires_at` and `transcription_minutes`. Home carries `get_started` and `counts.trash`.

### Changed

- Every person's `avatar_url` is now a stable `/p/avatar/<token>.jpg` address (or null).

## [0.0.5] - 2026-11-22

### Added

- Operations from the API as of 2026-11-22, second release (728 in all):
  - `storage.create_read()` (`POST /home/brief/read`) marks today's brief read. The brief now carries up to three `items` with targets.
  - Watch progress: `storage.get_position_files()` and `storage.update_position_files()`, plus position routes for board card files, table files and chat attachments.
  - Workspaces: `pinned` and `has_unread` on rows, `workspaces.update_pin_workspaces()` and `workspaces.update_pin()` for the personal space, and opt-in `search`, `limit` and `offset`.

## [0.0.4] - 2026-11-22

### Added

- Operations from the API as of 2026-11-22 (718 in all), among them `booking.duplicate_booking_pages(page_id)`, which copies a booking page (paused, new link, no bookings), the Collab support chat, channel pictures, and stickers.

### Changed

- Several answers carry new fields (file cards' `duration_seconds` and `thumbnail_url`, public channels' `members_preview`, receipts' `read_message_id`). No existing method changed.

### Fixed

- The missing-key error and the quickstart now point to Settings > Developer, where the app keeps API keys.

## [0.0.3] - 2026-11-15

### Added

- Operations from the API as of 2026-11-15 (683 in all): the camera backup destination, a signed note export link, public coupon codes, and the `semantic` search mode (`meaning` is a deprecated alias on the server).

## [0.0.2] - 2026-11-13

### Changed

- README: what the SDK can do, what you need first, and what an API key can reach.
- Package author is Invrsys.

## [0.0.1] - 2026-11-13

### Added

- First public release of the `flowpydisk` package.
- `FlowpyDisk` client with API key auth, retries for safe verbs, and
  `paginate()` for paged listings.
- 677 generated operations across 34 namespaces (storage, calendar, collab,
  graph, knowledge, rag, tables, tasks, mail, webhooks and more).
- `client.files.upload()` for single or resumable uploads, and `client.index`.
- Typed errors: `AuthError`, `NotFound`, `InvalidRequest`, `LimitExceeded`,
  `Throttled`, all subclasses of `FlowpyDiskError`.
- `verify_webhook()` and `sign_inbound_webhook()` helpers.
