# Remote Live Preview

Remote Live Preview is off until `SWITCHBAY_TAILSCALE_SERVE=1` and a
MagicDNS host are set. Switch Bay then publishes two tailnet-only
Tailscale Serve ports. Tailscale Funnel is refused.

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

A root-absolute asset URL such as `/app.js` resolves at the preview
origin root, outside `/<workspace>/`. Preview apps should build asset
URLs from their base path. Switch Bay rewrites a root-absolute upstream
`Location` header back under the workspace prefix, so `/login` becomes
`/<workspace>/login` or `/<workspace>/_sb/<id>/login`.

## Who may open a remote preview

A remote request is accepted only when Serve is active, the TCP peer is
loopback, the Host matches the tailnet name and Serve port, and
`Tailscale-User-Login` is present. Set `SWITCHBAY_TAILSCALE_USERS` to a
comma-separated allowlist to restrict which logins are accepted. When
that variable is empty, any non-empty tailnet login is accepted.
`Tailscale-*` headers are removed before the request is forwarded to
the preview app.

The preview listener port must be fixed. Port `0` cannot be published.
