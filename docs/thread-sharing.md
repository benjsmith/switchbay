# Thread sharing

A thread can be shared with other Switch Bay installs. The bytes that
leave the machine are ciphertext. The sync server stores them and
forwards them. It does not get the thread key.

There is no peer-to-peer connection. Everyone talks to one server over
HTTPS and WebSocket. The same client interface is what a later
Microsoft Teams or Slack adapter will implement. This version ships
the self-hosted server.

## Roles

| Role | Post messages | Invite, add, and remove | Bring a shared agent | Merge group threads |
|---|---|---|---|---|
| Owner | yes | yes | yes | yes |
| Editor | yes | no | yes | no |
| Viewer | no | no | no | no |

A thread can have more than one owner. An owner can promote another
member to owner, and can transfer ownership and hosting to another
member. That transfer changes roles and the designated host of shared
agent profiles. It does not move the sync server. Moving the relay is
a separate step, and it checks that the new relay already has the
thread log. The audit log records the transfer. Removal and key
rotation need at least one remaining owner, not the original owner
alone.

Several people can each run their own sync server. Each shared thread
keeps the server it lives on. A person can host one thread and join
another on a different server. Guests do not publish the host's sync
server.

A viewer can read the thread. The composer on their machine is told
the thread is read-only, and the server rejects a post from them.

## What stays on the machine

A shared thread is a group room. Web, Browser use, and Computer use
stay off for that thread, including after a join. Those switches
cannot be turned on while the thread is shared.

A human line is posted to the room. A local assistant reply is not
posted on its own. Tool calls and their traces stay on the machine
where they ran. An editor can share a trace on purpose; that sends
the text they chose, not a live tool channel.

Remote human and agent text is marked untrusted when it is assembled
into a model prompt. That text cannot authorise a tool action.

Each member, including the owner, can attach several parallel local
threads to one group thread, for planning, research, or documentation.
A local thread uses that member's own Web, Browser, and Computer
settings. Approvals there can be remembered for the turn or the
thread. A workspace-wide or session-wide remembered approval does
not apply. Incoming group lines never start a local Act run.

A local thread starts private. Teammates do not see it in the group
thread picker, and a private thread does not publish its title. The
member can mark it visible; teammates then see its title in the
indented tree, greyed out and not selectable. Its messages and traces
still stay on that machine. A viewer can open a local thread. Only an
owner or editor can post a draft or turn on auto-post.

The personal agent can draft a short update for the group. Posting
that draft takes one tap. Auto-post of concise updates is off until
the member turns it on for that side-thread.

Approvals on a linked side-thread can be remembered for the turn or
the thread. A workspace-wide or session-wide remembered approval does
not apply there.

## Shared agents

An editor can save a shared agent profile on the thread: a name,
instructions, an optional model hint, and an optional designated
host. Every member sees the same profiles.

An editor invokes a shared agent with an `@` mention, for example
`@Reviewer`, then confirms. The mention stays on the invoker's
machine until that confirm. The agent runs on the invoking member's
machine, or on the designated host when that host is online. A
viewer cannot invoke a shared agent. The invoker pays the token cost
and uses their own model. The confirm
control says that invoking runs on your model and uses your token
quota. Act stays off. The reply is posted with the agent name.
While it runs, presence shows `agent running`.

## Closing and reviving

Closing a local thread from the switcher archives it immediately. The
events stay in `conversations.db`. Closing a shared thread asks first,
so a durable group room is not dismissed by accident. Archive is not
purge: Settings → History is the hard-delete path.

`/thread-history list` opens a transient History tab of archived
threads. Each row shows a list number starting at 1, a short thread
id, the short name, and a description of about 150 characters from
the thread. Clicking a row revives that thread and closes the tab.

`/thread-history revive` accepts the list number from the latest
list, a thread id or unique id prefix, or the short name, quoted or
unquoted, case-insensitive. Reviving a shared thread puts it back in
the switcher and resumes syncing with the group.

## Thread picker

The thread picker shows a group thread with an indented tree of
attached local threads. Your own local threads are listed first and
can be opened. Teammates' visible local threads are listed below,
greyed out, and cannot be opened.

## Cross-thread messages and merge

A group thread can send a targeted message to another group thread
with `@` and that thread's name. That does not copy every later
message between the two threads.

An owner can merge two group threads. `history_mode` is
`full_history` or `future_only`. Full history copies the source
thread's human lines into the target. Future only sends later source
messages to the target as well, without copying the old log.

A member's own local threads can `@` each other. A local thread
cannot message another member's local thread. The client refuses
that route, and the sync server rejects an event that names another
member's local thread.

## Voice

In a shared thread, voice chat speaks only your own linked-agent
replies and shared-agent replies that you invoked. Remote human and
remote agent messages are not spoken. Dictation still types into the
box, and you send it yourself.

## Set a server

Sharing stays off until a server URL is saved. Sharing lets
collaborators work together on a shared thread.

1. Run a sync server (below), or use one already reachable on a
   shared network such as Tailscale.
2. In Settings → Sharing → Thread sharing, paste the server URL and save.
3. On the thread bar, choose Share, then Share this thread. Share
   an invite link with collaborators who are not already in the
   server directory.

Settings → Sharing → Thread sharing → **more info** opens a rail
thread that asks for this page at the installed version's docs tag.

The Switch Bay UI stays on the local machine. Collaborators reach the
sync server, and optionally shared Live Preview. They do not open the
owner's UI.

On a tailnet the usual URLs are:

| What | Local | Shared URL |
|---|---|---|
| Switch Bay UI | `http://127.0.0.1:8765` | not shared |
| Sync server | `http://127.0.0.1:8443` | `https://<host>.<tailnet>.ts.net:8443` |
| Live Preview | `http://<workspace>.localhost:8769/` | `https://<host>.<tailnet>.ts.net:8769/<workspace>/` |

Keep those three local ports distinct. A local listener and a tailnet
Serve port may use the same number. When sharing is configured with this machine's tailnet sync URL, or
with a loopback URL saved on this install, Switch Bay treats the sync
server as running on this computer. It publishes tailnet `8443` to
local `8443` when it can learn this machine's tailnet name. It learns
that name from Tailscale when `SWITCHBAY_TAILSCALE_HOST` is not set.
A sharing URL for another machine does not publish this machine's
sync server. A loopback URL that arrived in an invite is not treated
as this machine hosting the server, and joining does not publish
because of it. Live Preview uses tailnet `8769` when remote preview
is on. See [Remote Live Preview](remote-preview.md).

The Share button stays off the rail when an admin file sets
`features.thread_sharing` to false, unless that thread is already
shared. A local-only workspace does not create sharing tables until
sharing is actually used.

An admin file can set the URL and lock it. Until then, each install
chooses its own server. See [Enterprise packaging](enterprise.md#thread-sharing).

The install creates a signing key and a key-exchange key the first
time it needs them. They are stored under the Switch Bay state
directory in `sync/sync-identity.json`, readable only by that user.
Linking a second device to the same key is not in this version.

## Adding people

The share panel searches the server directory by name or handle and
adds a colleague directly. The owner wraps the current thread key to
that member's registered public key.

A signed invite link is still available for someone who is not in
the directory. The link looks like `switchbay-share:v1.…`. It carries
the role, the server URL, the thread id, and a 24-hour expiry. It
can optionally name the recipient's public id, in which case only
that install can use it. Each link works once.

When this machine creates an invite for a thread hosted on this
machine's sync server, the invite carries this machine's tailnet sync
URL, even if Settings still shows the loopback address. An invite for
a thread hosted on someone else's server keeps that thread's server
URL.

The recipient pastes the link into Join on their share panel. Their
install opens a thread named Shared thread, switches to it, and pulls
the history it can decrypt. If that install had no sync server URL
yet, joining saves the URL from the invite. That saved invite URL does
not make the joining machine publish a sync server. Joining may keep
a local unpublished copy of the encrypted log on local `8443`. The
owner publishes the current thread key to them on the next sync.
Messages from before they joined use that key. After a removal, a new
key is used and the removed person does not receive it.

A collaborator on the owner's tailnet needs:

1. Tailscale access to the owner's machine.
2. The sync server URL, usually `https://<host>.<tailnet>.ts.net:8443`.
3. An invite link, or a directory add after both installs have used
   the same server.
4. For Live Preview, the tailnet preview link and Tailscale access to
   port `8769`. The owner's UI is not required.

The share panel also shows who is online and whether a shared agent
is running.

## Run the server

From a checkout:

```bash
python -m switchbay sync-server --http --host 127.0.0.1 --port 8443 --data ./sync-data
```

`--http` is refused on a non-loopback address unless
`--allow-insecure-http` is set. Without `--http` the process writes a
self-signed certificate into the data directory and serves HTTPS.
Point `--cert` and `--key` at a certificate you already have when you
have one.

Useful flags and environment variables:

| Flag | Environment | Default |
|---|---|---|
| `--data` | `SWITCHBAY_SYNC_DATA` | `./switchbay-sync-data` |
| `--host` | `SWITCHBAY_SYNC_HOST` | `127.0.0.1` |
| `--port` | `SWITCHBAY_SYNC_PORT` | `8443` |
| `--database` | `SWITCHBAY_SYNC_DATABASE` | SQLite file in the data directory |
| `--max-bytes` | `SWITCHBAY_SYNC_MAX_BYTES` | 26214400 (25 MB) |
| `--retention-days` | `SWITCHBAY_SYNC_RETENTION_DAYS` | 0, keep blobs |
| `--blob-backend` | `SWITCHBAY_SYNC_BLOB_BACKEND` | `disk` |
| `--oidc-issuer` | `SWITCHBAY_SYNC_OIDC_ISSUER` | unset |
| `--oidc-audience` | `SWITCHBAY_SYNC_OIDC_AUDIENCE` | unset |
| `--oidc-jwks-url` | `SWITCHBAY_SYNC_OIDC_JWKS` | unset |

`SWITCHBAY_SYNC_RETENTION_SECONDS` overrides the day count when you
need a shorter window.

Postgres: set `--database` to a `postgresql://` URL. The process
imports `psycopg` at startup. SQLite does not need it.

```bash
pip install 'psycopg[binary]'
python -m switchbay sync-server --database 'postgresql://sync:secret@db/switchbay'
```

S3-compatible blobs:

```bash
python -m switchbay sync-server \
  --blob-backend s3 \
  --s3-bucket switchbay-sync \
  --s3-region us-east-1 \
  --s3-endpoint https://s3.example \
  --s3-access-key "$ACCESS" \
  --s3-secret-key "$SECRET"
```

The same values exist as `SWITCHBAY_SYNC_S3_BUCKET`,
`SWITCHBAY_SYNC_S3_REGION`, `SWITCHBAY_SYNC_S3_ENDPOINT`,
`SWITCHBAY_SYNC_S3_ACCESS_KEY`, and `SWITCHBAY_SYNC_S3_SECRET_KEY`.

### Docker

The image in `Dockerfile` runs the server as a non-root user and keeps
SQLite and blobs under `/var/lib/switchbay-sync`.

```bash
docker build -t switchbay-sync .
docker run --rm -p 8443:8443 -v switchbay-sync:/var/lib/switchbay-sync switchbay-sync
```

The container listens on HTTPS with a certificate generated on first
start. Mount your own `tls.crt` and `tls.key` into the data directory,
or pass `--cert` and `--key`. `SWITCHBAY_SYNC_PORT` sets the listen
port when `--port` is omitted. An explicit `--port` wins over that
variable. The image command passes `--port 8443`, so changing only
`SWITCHBAY_SYNC_PORT` does not move the container listener. On a
tailnet, Switch Bay publishes that local port on tailnet `8443` when
sharing is configured. Do not turn Funnel on.

### OIDC

When `--oidc-issuer` is set, every request except `GET /health` needs
`Authorization: Bearer` for a token whose issuer, audience, and
signature match the JWKS, and the usual device signature. `GET /health`
stays open for a load balancer.

The directory uses the token's subject, display name, and handle when
those claims are present. A member still registers a device key.

## Encryption and removal

Each thread has a symmetric key, AES-256-GCM. The owner wraps that key
to each member's key-exchange key. Every message records the
`key_epoch` it was sealed with, so a member who still holds an old
epoch can read those messages.

Removing a member does four things, in one server operation:

1. The member is marked revoked. Further requests from them are refused.
2. Any WebSocket they have open is closed.
3. The owner generates a new thread key and a new epoch.
4. The new key is wrapped only to the members who remain.

The audit log on the server, and a copy on each install, records
joins, role changes, key rotations, and removals.

## Offline

If the server cannot be reached, new replies are stored in the
workspace `conversations.db` and sent when the connection returns.
The server assigns the sequence number when the event arrives. Two
messages queued on one machine keep the order they were queued in.
A message another person sent while you were offline is numbered
ahead of yours if it arrived first. There is no merge of conflicting
edits; the log is append-only.

## If the current relay goes offline

While the current relay is online, each participant keeps a copy of
the encrypted thread log. One relay assigns message order. A second
copy does not accept new posts, so the log cannot split.

Switch Bay records reachable standby addresses while the relay is up.
If the relay cannot be reached, it fails over to a standby that is
already reachable and already has the log.

If no standby is reachable, the share panel can ask members of that
shared thread whether someone already running Tailscale for Switch Bay
can host the network path. Each machine checks locally. A machine that
is not running Tailscale for Switch Bay ignores the request, and the
person who asked is not told who was skipped. The person who accepts
is shown, because the others need the new address. Accepting asks them
to share access on their tailnet. Switch Bay does not change tailnet
policy.

A local copy stays unpublished until that machine is the active relay.
Then Switch Bay publishes it on that machine's tailnet port `8443`.
Invites and failover addresses use the reachable tailnet URL of the
machine currently relaying that thread.

People only see users and threads they share a thread with. Someone
on another member's other thread or tailnet is not revealed.

## Attachments

A file is encrypted with the current thread key and uploaded as one
blob. The server enforces the size limit on the plaintext size the
client declares, and on the uploaded length. The default is 25 MB.
Set `--retention-days` to delete stored blobs older than that. `0`
keeps them.

## Teams and Slack

Those names can appear in `thread_sync.backends` so an admin file can
name them. Selecting one does not share a thread in this version. The
rail will say the backend is not available. An adapter registers
against the same transport methods the self-hosted server uses
(connect, push, fetch, attachments, membership, directory, presence,
health) without a change to the thread log or the share panel.
