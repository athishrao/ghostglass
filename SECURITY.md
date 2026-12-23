# Security Policy

## Reporting a problem
Please report vulnerabilities privately: on the GitHub repository, open the **Security** tab and choose **Report a vulnerability**. Don't open a public issue.

This includes:
- a secret or personal detail that reached the model when it should have been redacted
- a way to pause or bypass protection without the control token
- raw secrets appearing in logs or the audit database

Include the steps to reproduce it, using made-up values. Never send real secrets or screenshots that contain them.

## What to expect
GhostGlass redaction is best-effort. The documented [limitations](README.md#known-limitations) are known, but examples of missed secret formats are still useful.
