# Use Cyber Controller from a phone

Run Cyber Controller in web mode on your computer and connect through your phone's browser. The desktop window's private server accepts only local connections. This distribution has no native phone app.

> A signed-in browser can control real attack hardware and expose private reports. Use a trusted, isolated network and HTTPS. Never expose the development server to the internet. Use only equipment and networks you own or have permission to test.

## Check which work needs the computer

| Task | Where it works |
|---|---|
| Read device status, view reports and use supported remote controls | A signed-in browser, including a phone |
| Make, check or restore board backups, including a pre-flash backup | At the computer with the server listening only on loopback |
| Write SD or OS images, list and select a UF2 drive, or bring in firmware files | At the computer with a loopback-only server. Use that computer for UF2 writes. Drive selection alone does not guarantee that every flash request must originate locally. |
| Change the access gate, clear the activity log or remove its oldest archive | At the computer with a loopback-only server. An existing gate requires fresh proof. |
| Set upload keys, check accounts, preview files or queue uploads | At the computer with a loopback-only server. A signed-in network client can still request retries or submit an existing WiGLE CSV through the older upload route. |
| Read recovered keys, back up or restore Flipper folders, enter custom Recon commands or download original Nmap XML | At the computer running the app |
| Change or reset the web password | At the computer running the app with the current web password |
| Install a checked update or go back to a kept program | In the Windows single-file app's own window |

A phone cannot become a local client by signing in. For local work, close the network server and start the desktop window or open the default loopback address on the computer. A configured trusted proxy disables requests reserved for this computer. Read the [local access limits](../SECURITY.md) before using a proxy or forwarding a port.

## Set the web login

1. At the computer, open Settings → Remote Access. Set a strong password. The app asks for the current one. The web login is separate from the startup gate.
2. A saved login takes precedence over `CC_WEB_USER` and `CC_WEB_PASS`. If there is no saved password or environment password, the app generates a password for the run. Check the startup console or Remote Access on a local-only server. Keep the password out of screenshots.
3. A password change signs out other sessions. Reset removes the saved password. The current login still works until restart, when the app uses the environment or generates a new password.

## Connect over HTTPS

By default, `cyber-controller --ui web` serves `127.0.0.1:5000`. For a lasting network setup, keep that bind and use a hardened TLS reverse proxy. Configure trusted proxy addresses deliberately. If the proxy terminates TLS, set `CC_WEB_COOKIE_SECURE=1`. List any additional allowed origins explicitly in `CC_WEB_ORIGINS`, separated by commas. Never use a wildcard.

For a direct test on an isolated LAN, the built-in development server requires two explicit opt-ins. First set a saved password and provide a certificate and key for the computer's LAN address. The phone must trust the certificate. If using a local CA such as [mkcert](https://github.com/FiloSottile/mkcert), protect its private key. Install only a CA certificate you trust. Do not proceed through a certificate warning.

With the certificate files in `certs`, the following shell example binds all IPv4 interfaces. Check which networks can reach the computer first.

```bash
export CC_WEB_ALLOW_LAN=1
export CC_WEB_ALLOW_DEV_SERVER=1
export CC_WEB_CERT="$PWD/certs/cc.pem"
export CC_WEB_KEY="$PWD/certs/cc-key.pem"
cyber-controller --ui web --no-browser --host 0.0.0.0 --port 8443
```

Open `https://<computer-LAN-IP>:8443` on the phone. Sign in when the browser asks. The server uses HTTP Basic authentication and a session cookie. Without TLS, credentials and serial output travel in cleartext. The development server remains unsuitable for hostile networks even with TLS.

## Open the touch remote

In Settings → Remote Access choose Open touch remote. The `/remote` page groups commands for connected devices by firmware. Device View at `/device/<port>` reconstructs part of a supported menu. It cannot mirror the screen or confirm the firmware actually implements a command.

The controls use `POST /api/command`. Commands that need values cannot run from a single tap. Read any lab-only or illegal-transmission warning. Confirmation does not authorize an illegal transmission. Check the board if the result is uncertain before trying again.

## Add a home-screen shortcut

Open the HTTPS workspace in a browser. Choose Add to Home Screen in Safari or Install app or Add to Home screen in Chrome if available. Installation depends on browser support and a secure context. A plain HTTP LAN address does not qualify.

The home-screen shortcut uses `/manifest.webmanifest` and icons at 192 and 512 pixels. The service worker at `/sw.js` caches selected public files, including the local Socket.IO client. It leaves out signed-in pages, API responses and the serial stream. The server must still be running to open the workspace and use devices.
