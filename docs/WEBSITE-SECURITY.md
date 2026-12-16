# Website security checks

Static pages can still expose secrets, render unsafe remote data or load compromised dependencies. Check both the source and the response from the deployed site. An HTML tag alone can't tell you which security headers the server sends.

- Render release names and other remote text safely. Validate download links before placing them in the page.
- Keep credentials out of browser code, generated files and source maps. Public release lists should not need a personal access token.
- Restrict script and connection sources to what the page uses. Pin dependencies and verify externally hosted assets where supported.
- Check the deployed Content-Security-Policy, content-type handling, framing restrictions and HTTPS configuration. Document hosting limitations instead of claiming headers are active from source inspection alone.
- Check publishing workflows and generated output for backup files, private notes and other unintended content.
- Repeat these checks after changes to release rendering, third-party scripts, hosting or deployment.

For each live check, save the URL, deployment revision, date and evidence. A source review can't tell you what the site serves today. See [the application security review checklist](RED-TEAM.md).
