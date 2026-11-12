# PWA app icons

The web app manifest lists no icons. An installable web app needs square PNG icons at 192x192 and
512x512, and the project has none at those sizes. The largest square icon in the repository is the
256x256 frame inside `assets/icon.ico`.

Without icons the manifest is still valid and the site works as a normal page. Android Chrome does
not offer "Install app", and iOS "Add to Home Screen" uses its own default picture.

To make the app installable:

1. Add `icon-192.png` and `icon-512.png` to this folder.
2. List them under `icons` in `../manifest.webmanifest`.
3. Link the 192 pixel one as the `apple-touch-icon` in `../../templates/base.html`.

`tests/test_web_pwa.py` fails if the manifest or that link names a file that is not here.
