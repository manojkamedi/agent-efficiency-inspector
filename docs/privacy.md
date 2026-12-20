# Privacy and data handling

## Principles

- **Local first.** Analysis runs on your machine. There is no cloud component, no telemetry, and no network call in the analysis path. The live receiver binds to loopback by default and refuses other addresses unless you pass `--allow-remote`.
- **No LLM calls.** Traces are never sent to a model to be analyzed.
- **Hashes, not content.** Rules compare fingerprints. A trace needs no prompt text, tool arguments or tool results.

## What is in a trace file and a report

Span ids, agent and tool names, model names, timestamps, token counts, status, error types, content fingerprints and error signatures. Reports never contain prompts, tool arguments or tool results. The JSON report states `"raw_content_included": false`, and the schema requires it.

## Claude Code sessions

Claude Code's logs hold your prompts, code and command output in plain text. `claude-code` prints numbers, dates, rule names, tool names and the first eight characters of session ids. It never prints prompts, tool arguments, results or file names, at any log level. It does not print project folder names either, because Claude Code makes them from the full path: they can reveal your user name, a client or a product. The name of a custom MCP tool can appear, and may reveal something too.

`analyze` is different: its JSON report records the path of each file in `source.path`, and its messages name files that it skips. Check for those before you share its output.

## When raw content is involved

The Python SDK and the JavaScript emitter fingerprint values at the source and never write the original. The normalizer also accepts raw input-only fields (`tool_arguments`, `tool_result`, `prompt_text`, `prompt_messages`, `output_text`, `task_text`, `documents`, `error_message`) for exporters that cannot hash. It hashes them and discards them. Error messages are reduced to a signature after volatile detail and secrets are removed. A test confirms that a secret placed in every raw field appears in no report format.

Error **types** are kept and shown in reports. For OpenAI Agents SDK exports the type is the SDK's `error.message` when it is at most 80 characters, such as `Tool not found`; a longer message is only signed. Secrets are redacted from it, but other text is not, so do not put personal data in the error message of a custom span. `error.data` is never shown.

If you export OpenTelemetry content attributes (`gen_ai.input.messages`, `gen_ai.tool.call.arguments`, `input.value`), the OTLP adapter fingerprints them on ingestion. The OTLP **file you saved** still contains that content, so treat such files as sensitive or disable content capture in your instrumentation. Content capture is opt-in in the GenAI conventions.

Claude Code session files always hold the full conversation, including prompts, file contents and command output. The adapter fingerprints that content and keeps none of it, but treat the files themselves as sensitive.

## Secret redaction

`normalization/redaction.py` removes common API key formats, bearer and basic credentials, JWTs, cloud keys, private keys, passwords in connection strings, and assignments such as `password=...`, `OPENAI_API_KEY: ...` or `"client_secret": "..."` from any string that might be retained (error messages before hashing, error types, attribute values). Add patterns under `normalization.redact_patterns`. Redaction is a second line of defense, not a license to put secrets in traces.

## Fingerprints are not encryption

A fingerprint is one-way, but a short or guessable input (a search query, an enum value) can be recovered by hashing candidates. If traces leave your machine, set `normalization.fingerprint_salt`. A salted fingerprint cannot be matched without the salt, and the same salt must be used everywhere you want results to compare. The JavaScript emitter and SDK accept the same salt.

Cross-language note: Python and JavaScript produce identical fingerprints for ASCII input. Non-ASCII text can differ, because Python escapes it in its canonical JSON form. Within one language, fingerprints are always consistent.

`show_fingerprints: false` in the config masks fingerprints in report text and metrics.

## Retention

The CLI keeps nothing between runs. The live monitor holds traces in memory only: `monitor.retention_seconds` (default one hour after finalization), `monitor.max_traces` and `monitor.max_events_per_trace` bound it, and idle traces are finalized after `monitor.idle_timeout_seconds`. If you pass `--alerts-jsonl` or `--report-dir`, those files are yours to protect and delete.

## Handling trace files

Trace files can still describe sensitive workflows by their shape. Store them with the care you give application logs. The tool writes only where you tell it to (`-o`, `--output-dir`, `--report-dir`, `--alerts-jsonl`) and reads only the paths you pass. The exception is `claude-code`, which takes no path: it reads the session logs in `~/.claude/projects`, `~/.config/claude/projects` or the folder that `CLAUDE_CONFIG_DIR` names, and nothing else. The dashboard and HTML report are single files with no external requests, so they open offline and send nothing anywhere.

## Not implemented

Content-aware analysis (semantic similarity, reading prompt text) is out of scope for this version. If it is added it will be opt-in and local.
