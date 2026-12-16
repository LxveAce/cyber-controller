# Security review

Check what happens when a change fails as well as when it succeeds. Record the source revision, steps to reproduce the problem, impact and checks you ran. Verify each finding independently. A passing suite can't tell you whether every device or packaged build works.

When a web route, device command or download path changes, review the following areas.

- Authentication, session handling and authorization for the selected device.
- CSRF protection on state-changing requests and socket events.
- Input types, length limits, control characters and command boundaries.
- Destination restrictions, redirects, response sizes and timeouts for network requests.
- Archive paths, checksums, rollback and selection of the installed version.
- Escaping of device names, scan results and other untrusted text in pages and exports.
- Credential storage, failure recovery and concurrent readers during password changes.
- Error responses, logs and accidental disclosure of sensitive data.

Check the difference between a local request and a server listening only on loopback. Cover a signed-in network user and a trusted proxy. Check what a retry can send, what a full log leaves out and what happens if the app loses contact with a board after a write.

Use isolated fixtures for malformed replies and failure tests. For each hardware check, record the board, firmware and operation separately. Check the interface in the current app. A backend test can't show whether a panel is visible.

This checklist describes the checks to run. It doesn't record which paths passed. See [SECURITY.md](../SECURITY.md) for the security policy and [website checks](WEBSITE-SECURITY.md) for static pages.
