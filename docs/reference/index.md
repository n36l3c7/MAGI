# Reference

## API

The HTTP API lives under `/api/v1`. Its conventions, every route with the permission it
needs, and what stays stable are in [the API reference](../api.md). Interactive documentation
is served by the API at `/docs`, on the API port (8000 unless changed), not through the web
application. The OpenAPI schema at `/api/v1/openapi.json` is served to signed-in callers only
(a browser session or any API key).

## More

- [Permissions](permissions.md)
- [Repository layout](layout.md)
- [Development](development.md) and [releasing](../admin/releasing.md)
