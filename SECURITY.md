# Security

`wfwatch` runs entirely on your machine, opens every file read-only, and makes no
network connections. The interesting surface is that it *renders* the contents of
Claude Code logs, which contain whatever the tools a subagent ran happened to print.

Terminal escape sequences and other control characters are therefore stripped from
everything before it is displayed, in both the full-screen view and `--print`. If you
find content that reaches your terminal unescaped, that is a bug worth reporting
privately.

## Reporting

Use [GitHub's private vulnerability reporting](https://github.com/nubbthedestroyer/wfwatch/security/advisories/new)
for anything you would rather not open as a public issue. Otherwise, a normal issue is
fine.

Only the latest release is supported.
