# Remote Live Preview

Remote Live Preview lets a collaborator on the owner's tailnet open a
running preview in their own browser. The Switch Bay UI stays on the
owner's machine and is never published.

Remote preview is off until `SWITCHBAY_TAILSCALE_SERVE=1` and a
MagicDNS host are set. Switch Bay then publishes one tailnet-only
Tailscale Serve port for Live Preview. If Tailscale Funnel is enabled
on any port, Switch Bay refuses to publish.

## Ports

Three local ports stay distinct. Only the sync server and Live Preview
are shared, and only when sharing is configured.

| Surface | Local port | Tailnet Serve | Shared with collaborators |
|---|---|---|---|
| Switch Bay UI | `8765` | none | no |
| Sync server | `8788` (`SWITCHBAY_SYNC_PORT`) | `8443` | yes, for thread sharing |
| Live Preview | `8769` | `8444` (`SWITCHBAY_TAILSCALE_PREVIEW_PORT`) | yes, when remote preview is on |

The owner publishes the sync server separately, for example:

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:8788
```

Switch Bay never creates, replaces, or turns off that `8443` mapping.
Enabling remote preview adds only `8444` → `127.0.0.1:8769`. Stopping
the daemon turns off `8444` and leaves `8443` in place.

The preview port never forwards to the daemon.

## URLs

Local previews stay on `http://<workspace>.localhost:8769/`.

A collaborator opens the tailnet preview origin:

- `https://<host>.<tailnet>.ts.net:8444/<workspace>/` — default server
- `https://<host>.<tailnet>.ts.net:8444/<workspace>/_sb/<id>/` — companion

`<workspace>` is the same DNS label as the local `<workspace>.localhost`
name. When remote preview is on, the owner's Live Preview tab can copy
that tailnet link.

The owner's own Live Preview tab keeps using the local
`<workspace>.localhost` URL. The UI is not opened on the tailnet.

## Shared preview origin

Every workspace on the remote preview port shares one origin. That
origin is separate from the local UI, so a preview page cannot call
the daemon as same-origin. It is not separate per workspace: a page
under `/alpha/` can request `/beta/`.

`{base_path}` and `SWITCHBAY_PREVIEW_BASE_PATH` are `/` for the default
server and `/_sb/<id>/` for a companion. They do not include
`/<workspace>/`. On the remote preview origin the public prefix is
`/<workspace>` plus that base path.

Example: workspace label `demo-abcd1234`, companion `docs`. The local
base path is `/_sb/docs/`. The remote public prefix is
`/demo-abcd1234/_sb/docs/`. An app that emits `/app.js` from
`{base_path}` alone still requests `/app.js` on the remote origin, and
that request misses the workspace. Root-absolute asset URLs are not
rewritten. Switch Bay does rewrite a root-absolute upstream `Location`
header, so `/login` becomes `/<workspace>/login` or
`/<workspace>/_sb/<id>/login`. A redirect to another host, or a
protocol-relative URL, is left unchanged.

## Who may open a remote preview

A remote request is accepted only when Serve is active, the TCP peer is
loopback, the Host matches the tailnet name and preview Serve port, and
`Tailscale-User-Login` is present. That loopback check matches local
daemon access: Tailscale Serve connects to the listener from this
machine. Any local process can also connect to loopback and send the
tailnet Host and a login. That process can already reach the preview
listener directly.

Set `SWITCHBAY_TAILSCALE_USERS` to a comma-separated allowlist to
restrict which logins are accepted. When that variable is empty, any
non-empty tailnet login is accepted. `Tailscale-*` headers are removed
before the request is forwarded to the preview app.

A collaborator does not need the owner's Switch Bay UI. The first
accepted tailnet request sets a short-lived preview session cookie for
that login and workspace. Later requests on the same origin send that
cookie. A request with no usable tailnet login is refused. Local
`<workspace>.localhost` previews do not use that cookie.

The Tailscale policy still decides who can reach the machine. Shared
users need the preview port (`8444` by default) in addition to the
sync port (`8443`) if they should open Live Preview.

The preview listener port must be fixed. Port `0` cannot be published.

Funnel must stay off.
