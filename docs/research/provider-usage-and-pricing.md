# Provider usage and pricing

Researched 2026-11-09. No price from these pages is used in the code or shipped as a default.

## OpenAI-style usage

**Verified** (https://developers.openai.com/api/docs/guides/prompt-caching): usage carries `usage.input_tokens` and `usage.input_tokens_details`, which holds `cached_tokens` and `cache_write_tokens`. The page computes ordinary input as total minus cached minus written ("12000 - 4000 - 7000"), so cached and written tokens are **subsets** of `input_tokens`. `cached_tokens` counts billed reads and excludes tokens charged as writes.

**Not verified:** the output-side `reasoning_tokens` field (the page did not mention it) and the `prompt_tokens` naming. The normalizer reads both from prior knowledge.

## Anthropic usage

**Verified** (https://platform.claude.com/docs/en/build-with-claude/prompt-caching): `input_tokens` is input after the last cache breakpoint that was neither read from nor written to the cache. `cache_creation_input_tokens` is what this request wrote, and `cache_read_input_tokens` what it read. The page states that `input_tokens` is **exclusive** of cached tokens and gives `total_input = cache_read + cache_creation + input_tokens` with a worked example (100,000 read plus 50 fresh gives 100,050).

The page also lists cache-write and cache-read price multipliers relative to base input price, and model-specific exceptions for cache reads. Those figures change; the project reads rates from a user-supplied catalog instead.

## OpenTelemetry usage

**Verified:** `gen_ai.usage.input_tokens` should include cached tokens. See [opentelemetry](opentelemetry.md).

## Consequence

Three conventions are in use. If they were treated alike, Anthropic-style cache tokens would be dropped (undercounting input) or OpenAI-style cache tokens double-counted. The canonical rule is: **`input_tokens` is the total; cached and cache-write tokens are subsets.** `normalization/usage.py` converts accordingly and tests pin each case, including the Anthropic worked example. Cost uses the uncached remainder at the input rate, cached tokens at the cache-read rate and written tokens at the cache-write rate, so nothing is billed twice. Details in [token accounting](../token-accounting.md).

## Pricing catalog design

Prices differ by provider, model and date, change often, and may be negotiated, so the engine has none built in. The catalog supports multiple providers and models, input, output, cached-input and cache-write rates, currency, `effective_from` and `effective_to` for history, aliases, and a version and source label that are echoed in every report. A missing price yields tokens without a currency amount.

## Not covered

Other providers' usage shapes, batch discounts, long-context surcharges and regional pricing modifiers. They can be expressed only by adding catalog entries with the effective rate.
