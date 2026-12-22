# Remote Live Preview

Remote Live Preview is off until `SWITCHBAY_TAILSCALE_SERVE=1` and a
MagicDNS host are set. Switch Bay then publishes two tailnet-only
Tailscale Serve ports. If Tailscale Funnel is enabled on any port,
Switch Bay refuses to publish either Serve port.

| Surface | Default port | Forwards to |
|---|---|---|
| Switch Bay UI | `8443` (`SWITCHBAY_TAILSCALE_UI_PORT`) | the daemon on `127.0.0.1:8765` |
| Live Preview | `8444` (`SWITCHBAY_TAILSCALE_PREVIEW_PORT`) | the preview listener on `127.0.0.1:8769` |

The two ports are different browser origins. The preview port never
forwards to the daemon.

## URLs

Local previews stay on `http://<workspace>.localhost:8769/`.

When the page is opened on the tailnet UI origin, the Live Preview tab
uses the remote preview origin:

- `https://<host>.<tailnet>.ts.net:8444/<workspace>/` — default server
- `https://<host>.<tailnet>.ts.net:8444/<workspace>/_sb/<id>/` — companion

`<workspace>` is the same DNS label as the local `<workspace>.localhost`
name.

## Shared preview origin

Every workspace on the remote preview port shares one origin. That
origin is separate from the UI origin, so a preview page cannot call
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
loopback, the Host matches the tailnet name and Serve port, and
`Tailscale-User-Login` is present. That loopback check matches local
daemon access: Tailscale Serve connects to the listener from this
machine. Any local process can also connect to loopback and send the
tailnet Host and a login. That process can already reach the daemon and
the preview listener directly.

Set `SWITCHBAY_TAILSCALE_USERS` to a comma-separated allowlist to
restrict which logins are accepted. When that variable is empty, any
non-empty tailnet login is accepted. `Tailscale-*` headers are removed
before the request is forwarded to the preview app.

A remote preview also needs the preview session cookie. The UI mints a
short-lived token for the shared preview origin and this workspace,
then opens `/_sb/_auth` on the preview port. The listener checks the
tailnet identity, sets the cookie, and redirects under `/<workspace>/`.
A request with a tailnet login and no preview session is refused.
Local `<workspace>.localhost` previews do not use that cookie.

The preview listener port must be fixed. Port `0` cannot be published.
