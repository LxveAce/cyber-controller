# Vendored third-party assets

These files are served from the app's own origin (`/static/vendor/…`) instead of a CDN, so the web
remote has **no external script dependency**: it works fully offline (a field security tool can't assume
internet), and there's no supply-chain surface from a compromised CDN — which is exactly what
`docs/WEBSITE-SECURITY.md` warns about.

## socket.io.min.js
- **Upstream:** https://cdnjs.cloudflare.com/ajax/libs/socket.io/4.7.4/socket.io.min.js
- **Version:** Socket.IO v4.7.4 (client)
- **License:** [MIT](socket.io-LICENSE.txt) ([upstream text](https://github.com/socketio/socket.io-client/blob/4.7.4/LICENSE))
- **Bundled code:** [Dependency licenses and helper notices](socket.io-NOTICES.txt)
- **Size:** 49732 bytes
- **sha256:** `ad52fc540680945fe7549c0f1b1126b54029dd7eb25f8ce2b079a6242c807011`
- **sha384 (SRI):** `sha384-Gr6Lu2Ajx28mzwyVR8CFkULdCU7kMlZ9UthllibdOSo6qAiN+yXNHqtgdTvFXMT4`

The minified file matches `dist/socket.io.min.js` in the npm package `socket.io-client@4.7.4`.
The six client files and the files from these dependencies match the source map's
`sourcesContent` byte for byte.

| npm package | Version | Files |
| --- | --- | ---: |
| engine.io-client | 6.5.2 | 15 |
| engine.io-parser | 5.2.1 | 5 |
| socket.io-parser | 4.2.4 | 3 |
| @socket.io/component-emitter | 3.1.0 | 1 |

The source map omits the Babel helpers that the build inserts. The readable bundle
(`dist/socket.io.js`) contains functions from `@babel/helpers` 7.22.5.

Keep the client and `python-socketio` server major versions compatible. On upgrade, check the
source map for dependencies and `contrib/` files. Inspect the readable bundle for added helpers.
Update the licenses and notices here and in `CREDITS.md`, then refresh the hashes here and in
`tests/test_web_vendored_socketio.py`. Verify the web terminal and flash progress stream.
