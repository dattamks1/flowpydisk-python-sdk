# flowpydisk

The official Python SDK for [FlowpyDisk](https://flowpydisk.com), a product by
Invrsys. FlowpyDisk is a workspace for files, calendar, meetings, chat and AI
search, in one place.

## What you can do

- Files and folders: upload, download, move, rename, versions, trash and restore
- Sharing: share links and permissions
- Search: by name, inside content, and by meaning
- Calendar and meetings: events, invites, booking pages, transcripts and recordings
- Tables, notes, canvases, forms and tasks
- Workspaces: members, invites, usage and plan limits
- Webhooks: subscribe to events and check deliveries

Billing and account security are not reachable with an API key. They need a
signed-in session in the app.

## Before you start

You need:

1. A FlowpyDisk account. Sign up at https://app.flowpydisk.com
2. A FlowpyDisk API key, made in the app under **Settings > API keys & webhooks**
3. Python 3.11 or newer

## Install

```bash
pip install flowpydisk
```

The only dependency is `httpx`.

## Authenticate

Create an API key in the app under **Settings > API keys & webhooks**, then pass it to the
client. Keep it out of your code, for example in an environment variable.

```python
import os
from flowpydisk import FlowpyDisk

client = FlowpyDisk(api_key=os.environ["FLOWPYDISK_API_KEY"])
```

Make one client and use it for everything: the examples below all use this one.
Call `client.close()` when your program is done, or open it with
`with FlowpyDisk(...) as client:`, which closes it at the end of the block.

### Regions

An account lives in India, the US or the EU, and its keys say which: `fd_us_...` and `fd_eu_...`, or no mark for India.
The client calls the key's own region, so you need no `base_url`. If you pass one, it is used as it is. A call to the
wrong region raises `WrongRegion`, and its message names the address to use. An account that moves keeps its keys, so
set `base_url` to the new address then.

### What a key can reach

- A key acts as the person who made it, and never does more than they can.
  If they lose access to something, so does the key.
- A key works in one space only. A personal key works in your personal space.
  A workspace key works in that workspace and no other. To work in several
  workspaces, make one key in each.
- A key can be read only, or read and write.
- A workspace key can also reach its maker's own drive in that workspace, if
  that option is turned on for the key.

## Files and folders

```python
folder = client.storage.create_folders(json={"name": "Reports"})

uploaded = client.files.upload("q3.pdf", folder=folder["id"])  # a large file is sent in parts for you

client.storage.list_files(scope="all")
for f in client.paginate("storage/files"):                     # every page
    print(f["name"])

current = client.storage.get_files(uploaded["id"])
client.files.replace_content(uploaded["id"], "q3-v2.pdf", if_match=current["content_etag"])  # a 412 if it changed since
client.storage.delete_files(uploaded["id"])                    # to trash, can be restored
client.storage.restore_files(uploaded["id"])
```

`client.paginate(path)` walks every page of a list, however the list pages. A list that has no pages comes back once.

## Calendar, meetings and live calls

```python
event = client.calendar.create_events(json={
    "title": "Weekly sync",
    "start_at": "2026-11-20T10:00:00Z",
    "end_at": "2026-11-20T10:30:00Z",
})
client.calendar.list_events()

client.collab.meeting_events(event["id"])            # open the meeting on the event
client.collab.get_meetings(meeting_id)                # a meeting, before joining
client.collab.list_live_calls()                       # calls on now in this space
```

Calendar sync (subscriptions and conflicts) needs a personal API key. Connect
the calendar account in the web app first.

## Search

```python
client.storage.list_search(q="invoice")             # files by name
client.knowledge.list_search(q="onboarding")        # everything, by name, description and tag
client.rag.list_search(q="what did we agree on pricing")   # by meaning, over document content
client.graph.list_search(q="Acme")                  # graph search: matches plus their neighbours
client.graph.list_graph()                           # the knowledge graph you can see
```

## Other namespaces

Every API area is a namespace on the client, for example:

- `client.tables`, `client.tasks`, `client.forms`, `client.canvas`
- `client.collab` (chat, meetings), `client.comments`, `client.notifications`
- `client.mail`, `client.booking`, `client.publishing`, `client.sharing`
- `client.webhooks`, `client.inbound_webhooks`, `client.backups`, `client.workspaces`

Method names follow the HTTP verb and the path (`list_`, `get_`, `create_`,
`update_`, `delete_` and so on). Each method's docstring shows its route.
`client.get/post/patch/delete(path, ...)` reach any route directly.

## Data client

`flowpydisk.Data` is the second client in this package, for developer accounts and the data API at `https://app.flowpydisk.com/data/v1` (`/us/data/v1` and `/eu/data/v1` for a key of the US or the EU, chosen for you). It takes a developer key (`fdd_...`, made in the Data console), shares the transport, retries and errors with `FlowpyDisk`, and is not interchangeable with it.

```python
import os
import time
from flowpydisk import Data, VersionConflict

data = Data(api_key=os.environ["FLOWPYDISK_DATA_KEY"])
ws = data.workspaces.create("Acme", external_ref="cust-1")
data.workspaces.wait_until_ready(ws["id"])  # its storage takes a moment, and an upload needs it

# Records
data.collections.put(ws["id"], "orders", "store")
rec = data.records.put(ws["id"], "orders", "o-1", {"total": 5}, tags=["new"])
try:
    data.records.put(ws["id"], "orders", "o-1", {"total": 6}, if_version=rec["version"])
except VersionConflict as e:
    print(e.current)  # the stored record

# Files, indexing and search (indexing is off for a new workspace)
f = data.files.upload(ws["id"], "notes.txt")
data.files.index(ws["id"], f["id"])  # this file, now and on replacement

# Indexing runs in the background, and search finds a file once it is indexed
for _ in range(60):
    files = data.workspaces.index_status(ws["id"])["files"]
    if not files.get("pending") and not files.get("running"):
        break
    time.sleep(2)

hits = data.search(ws["id"], "who leads the survey", mode="auto")
print(hits["mode"], [h["passage"]["text"][:80] for h in hits["results"]])
```

- **New workspaces:** `workspaces.wait_until_ready` reads the workspace until its storage is ready, usually under 30 seconds. An upload before that raises with `storage_not_ready`.
- **Indexing:** `workspaces.set_indexing(ws, enabled=..., types={...})` sets the workspace and type levels, `files.index` and `workspaces.index` (up to 500 files) index on request, `files.forget_index` removes a file's index and turns it off, `collections.set_index` and `collections.index` do the same for records. `workspaces.index_status` counts files, records and facts by state. Audio and video are not indexed yet.
- **Search:** `mode` is `keyword`, `semantic` or `auto` (the default). Semantic search is charged in credits. `auto` runs as `keyword` with no credits, or when meaning search is not available. The reply's `mode` says which ran and `mode_reason` why.
- **Lists:** `list` gives one page. `iter` walks them all: `workspaces`, `records`, `files`, `memories`, `links` and `jobs` have it, and `webhooks.iter_deliveries`.
- **Ids of your own:** a record id may hold spaces and most signs. An empty one, `.` and `..` raise `ValueError`.
- **Retries:** creates take `idempotency_key=`. Send a fresh UUID per intended change, and the client retries a 429, a 5xx or a dropped connection with the same key while the server makes the change once. Without a key a create is sent once and never retried, but for `records.batch`, which makes a key by itself.
- **Errors:** data API codes raise their own subclasses (`OutOfCredits`, `CapabilityOff`, `WorkspaceLimit`, `RecordTooLarge`, ...) of the classes below, so `except LimitExceeded` and `except AuthError` still catch them.

### Many records in one call

Each item is applied on its own, so read the results: a refused one raises nothing. `data.me()["limits"]["record_batch_max"]` is the most one call takes.

```python
done = data.records.batch(ws["id"], "orders", [
    {"op": "upsert", "external_id": "o-1", "data": {"total": 6}},
    {"op": "upsert", "data": {"total": 7}},                  # the server makes the id
    {"op": "delete", "external_id": "o-9"},
])
refused = [r for r in done["results"] if r["reason"] == "error"]
```

`atomic=True` writes all of them or none, and raises `BatchRefused` with `results` when one is refused.

### Replace a file

```python
out = data.files.replace(ws["id"], f["id"], "notes-v2.txt", if_version=f["version"])
print(out["file"]["version"], out["replaced"])
```

The file keeps its id, tags, metadata, scope and links. The old version is removed for good and can't be restored. It raises `NotFound` while replacing files is not turned on.

### Facts

Facts are off for a new workspace. Once on, they are read from what is indexed after that, in the background, so they come some time after the file does. You can also write your own:

```python
data.workspaces.set_facts(ws["id"], True)
data.memories.create(ws["id"], "Acme", "Acme pays by bank transfer.")
found = data.memories.search(ws["id"], "how does Acme pay")
for fact in data.memories.iter(ws["id"]):
    print(fact["statement"])
```

`memories.extract` reads facts from content that was indexed before the switch was on.

### Links

Links join files, records and facts, and can be followed up to three steps:

```python
order = {"collection": "orders", "external_id": "o-1"}
data.links.create(ws["id"], order, {"file_id": f["id"]}, "invoiced_by")
for hit in data.links.follow(ws["id"], order, steps=2)["items"]:
    print(hit["steps"], hit["item"])
```

### Who may read what

In a workspace that requires scopes, each item says who may read it and each read names a reader:

```python
private = data.workspaces.create("Acme private", scopes="required")
data.collections.put(private["id"], "orders", "store")
data.records.put(private["id"], "orders", "o-1", {"total": 5},
                 scope={"boundary": "account:42", "visible_to": ["user:7"]})

mine = data.as_reader(boundary="account:42", visible_to=["user:7", "role:editor"])
mine.records.get(private["id"], "orders", "o-1")
```

`visible_to` needs at least one label. `data.as_reader(all=True)` reads everything, with a key made by an owner or an admin.

### Browser keys

A web page must never hold your API key. Your server makes a short lived, read only key for one visitor:

```python
made = data.browser_keys.create(ws["id"], ["https://app.example.com"],
                                scope={"boundary": ["account:42"], "visible_to": ["user:7"]})
page_config = {"key": made["key"], "expires_at": made["expires_at"]}  # 15 minutes unless you say expires_in=
data.browser_keys.delete(ws["id"], made["id"])                        # when they sign out
```

The origin check stops another website, not a script with a stolen key, so keep keys short. It raises `NotFound` while browser keys are not turned on.

### Long work

`workspaces.describe` (written descriptions and tags) and `workspaces.erase` (delete everything of one boundary or label, for good) can answer with a job:

```python
for job in data.jobs.iter(ws["id"]):
    done = data.jobs.wait(ws["id"], job["id"], timeout=600)
```

### Webhooks

An owner or an admin makes a webhook in the Data console. `data.webhooks.list`, `get` and `deliveries` read them and what was sent. Check the signature on the raw body before you trust an event:

```python
from flowpydisk import SIGNATURE_HEADER, verify_webhook

def receive(request):
    if not verify_webhook(secret, request.headers[SIGNATURE_HEADER], request.body):
        return 400
    return 200  # answer within 10 seconds, and work after. The same event may come twice
```

### Test keys

A test key (`fdd_test_...`, made in the Data console) works in the account's test workspace and in no live one. The same code runs with either. The test workspace holds 1 GB of files (`TestWorkspaceFull` past it), and AI work costs the usual credits.

## Errors

Every refusal raises a subclass of `FlowpyDiskError`:

| Class | Status | Meaning |
| --- | --- | --- |
| `AuthError` | 401, 403 | Key wrong, expired or not allowed |
| `NotFound` | 404 | Missing, or outside the key's space |
| `InvalidRequest` | 400, 422 | The call itself was wrong |
| `LimitExceeded` | 402, 413 | Quota, file size or plan limit |
| `WrongRegion` | 421 | The key or workspace belongs to another region |
| `Throttled` | 429 | Too many requests |
| `ConnectionFailed` | none | No answer came: no connection, a dropped one or a timeout |

Any other refusal, such as a 409, a 410 or a 503, raises `FlowpyDiskError` itself or a subclass for its code
(`VersionConflict`, `BatchRefused`), so end with `except FlowpyDiskError`.
After `ConnectionFailed` on a write, look before you send it again: it may have been made.

Each error has `.status`, `.code` (the stable value to branch on), `.detail`
and `.response`. The API's error body also says why it failed and what to do
next:

```python
from flowpydisk import FlowpyDiskError, LimitExceeded

try:
    client.files.upload("big.zip")
except LimitExceeded as e:
    print(e.code)                                   # for example "file_too_large"
except FlowpyDiskError as e:
    print(e.status, e.code, e.detail)
    try:
        body = e.response.json()
    except (AttributeError, ValueError):            # no answer came, or a proxy sent a page
        body = {}
    print(body.get("why"), body.get("next"))
```

## Rate limits

Requests are limited per minute by plan. Over the limit the API answers 429
with a `Retry-After` header, and the SDK raises `Throttled` with
`e.retry_after` in seconds. GET, HEAD, PUT and DELETE are retried
automatically on 429 and 5xx (twice by default, set `retries=`), and a wait is
60 seconds at most. After a dropped connection a read is sent again too. POST
and PATCH are not retried unless you pass an `idempotency_key=`: the server then
makes the change once and replays its first reply, so a retry never creates a
second row. The last step of an upload is safe to repeat, so the SDK repeats it.

## API reference

- Website: https://flowpydisk.com
- Public API catalogue: https://app.flowpydisk.com/api/v1/public/api

## Contributions

This repository does not accept contributions, pull requests or issues for now.

## License

Apache-2.0. See [LICENSE](LICENSE).
