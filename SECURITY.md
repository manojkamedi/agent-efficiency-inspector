# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's private vulnerability reporting: on the repository page, open Security, then Report a vulnerability.

Include the version, what you did, what happened, and a minimal trace or input that shows it. Expect an acknowledgement within a few days. Fixes for confirmed issues are released as patch versions with a note in the changelog.

## Supported versions

Only the latest 0.1.x release.

## Threat model

The tool is a local analyzer. It reads trace files and, in monitor mode, accepts OTLP/JSON over HTTP.

In scope:

- **Malicious or malformed trace files.** Input is parsed with the standard `json` module and validated. Deeply nested or enormous files can use a lot of memory; analyze untrusted files in a resource-limited environment. Parent cycles are tolerated and cannot loop forever.
- **The OTLP receiver.** It binds to loopback by default and refuses other addresses without `--allow-remote`. It has **no authentication**, so do not expose it to a network you do not trust. Bodies over 64 MiB, before or after decompression, are rejected, as are gzip bodies with more than 1,000 members. Requests from web pages (any `Origin` header) are refused, and so are `Host` names other than loopback unless `--allow-remote` is set, which blocks DNS rebinding. Only JSON is accepted. Concurrent requests are serialized by a lock.
- **Output injection.** Report HTML embeds data as JSON with `<` escaped and builds the page with `textContent`, so trace values cannot execute script. A test covers a span name that tries to close the script tag. The dashboard makes no network requests. Control characters in names and ids become spaces, and text that a GitHub Actions runner would read as a workflow command is broken up (in JSON, with an equivalent escape that leaves the data unchanged), in reports, live alerts, logs and `validate` output, so a trace cannot drive your terminal or your CI log. Markdown reports do not escape HTML in names; GitHub sanitizes it, other viewers may not.
- **Secret leakage.** Reports never contain raw prompts, tool arguments or tool results. Strings that are retained are redacted for common secret formats. Fingerprints are one-way but guessable for low-entropy inputs; set a salt if traces leave your machine.
- **Path handling.** The tool writes only to paths you pass (`-o`, `--output-dir`, `--report-dir`, `--alerts-jsonl`).

Out of scope: the confidentiality of trace files at rest (protect them like logs), and the security of the systems that produce the traces.

## Dependencies

Runtime: `jsonschema` and `PyYAML` (loaded with `yaml.safe_load` only). Keep them updated. The JavaScript emitter has no dependencies beyond Node's standard library.
