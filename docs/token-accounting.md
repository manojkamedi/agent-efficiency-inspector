# Token and cost accounting

## Convention

`input_tokens` is the **total** input. `cached_input_tokens` and `cache_write_input_tokens` are **subsets** of it. `reasoning_tokens` is a subset of `output_tokens`.

Providers disagree about what their input number means. Getting it wrong either double-counts cached tokens or drops them.

| Source | What its "input" means | Handling |
|---|---|---|
| OpenAI-style usage (`input_tokens` or `prompt_tokens`, with `*_details.cached_tokens`) | already includes cached tokens | used as is |
| Anthropic-style usage (`input_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`) | **excludes** cache reads and writes | the three are summed into the canonical total |
| OpenTelemetry `gen_ai.usage.input_tokens` | should include cached tokens | used as is |
| OpenInference `llm.token_count.prompt` | treated as including `prompt_details.cache_read` | used as is |

Checked against the OpenAI prompt-caching guide, the Anthropic prompt-caching page and the OpenTelemetry GenAI client-inference page on 2026-11-09 (see [research](research/README.md)). If an instrumentation reports `cached` larger than `input`, the data is kept and flagged as inconsistent rather than silently adjusted.

## Unknown is not zero

A missing usage field is stored as `None` and reported as unknown. A reported `0` is a real zero. Totals are computed over known values only, `usage_complete` is false when any LLM call lacks usage, and the report says the totals are lower bounds. Cost is not computed for calls with no usage.

## What gets counted

Usage is counted from the **leaf-most usage-bearing span**. If an agent span or a retry wrapper carries aggregate usage and a child span carries the real usage, only the child counts. The number of ignored aggregate spans is reported under data quality.

`llm_requests` is the number of LLM spans that have no LLM span beneath them.

## Pricing catalog

No price is built in. Supply a YAML or JSON catalog (`--pricing` or a `pricing:` section in the config):

```yaml
pricing_version: "2026-01-example"
pricing_source: "internal rate card"
pricing:
  example_provider:
    example-large:
      input_per_million: 2.00
      output_per_million: 8.00
      cached_input_per_million: 0.50   # optional, falls back to the input price (and the report says so)
      cache_write_per_million: 2.50    # optional, same fallback
      currency: USD
      effective_from: "2026-01-01"     # optional; a list of entries gives price history
      effective_to: "2026-06-30"
pricing_aliases: {nickname: example-large}
```

Lookup is exact, then alias, then longest prefix (`example-large-2026-01-01` finds `example-large`). If the provider is unknown, a model name that matches exactly one provider is used; an ambiguous one is reported as unpriced. History is resolved by the call's own timestamp. Currency comes from the catalog; mixed currencies in one trace are flagged instead of summed.

Money uses `Decimal`. Reports round to 8 decimal places.

## Cost of one call

```text
uncached = input - cached - cache_write          (never negative)
cost = uncached * input_rate + cached * cached_rate + cache_write * write_rate + output * output_rate    (per million)
```

Reasoning tokens are not billed again. If a price is missing, the call is reported as unpriced and no amount is invented. If only one side of usage is known the cost covers that side and is marked incomplete.

## Avoidable tokens and cost

Rules mark spans with an avoidable fraction and a scope (`all` or `input`). Per span, the report takes the **maximum** fraction any finding claims, so overlapping findings never double count. A fraction aimed at a container (an agent span) is applied to the usage-bearing spans beneath it. Cost applies the fraction to the span's own cost, input side and output side separately.

Each finding states its baseline in plain words. The report also states that no measured optimized run was supplied unless you use `compare`.

## Reading the four tiers

| Tier | Where | Meaning |
|---|---|---|
| Observed | `token_consumption.input_tokens` and friends | what the provider reported |
| Detected duplicate context | `repeated_context_estimate_tokens` | replayed segments, needs prompt segments |
| Suspected inefficient | `suspected_inefficient_tokens` | everything in implicated spans, an upper bound |
| Estimated avoidable | `estimated_avoidable_tokens`, `financial_impact.estimated_avoidable_cost` | a conservative saving against the stated baseline |
