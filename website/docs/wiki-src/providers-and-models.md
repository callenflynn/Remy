# Providers and models

## Supported adapters

- **OpenAI-compatible** — OpenAI, Gemini, Groq, OpenRouter, and any custom
  endpoint speaking the OpenAI chat format.
- **Anthropic native** — Anthropic's Messages API over its own protocol
  (never the OpenAI protocol against Anthropic URLs).

The compatibility choice you make in setup picks the actual adapter
and authentication behind the scenes — it isn’t just a label.

## Model IDs

Models are addressed by exact provider ID. Setup discovers them live when
a key is available; otherwise it offers a fallback catalog stamped with
its last-verified date. You can always type an ID manually — new,
preview, or custom models work without waiting for a catalog update.

The model you select is the model that gets called. If it errors,
Remy doesn’t quietly try a different one, and it never guesses what
a model can do from its display name.

## API keys

Keys live in the environment, named per provider (`OPENAI_API_KEY`,
`ANTHROPIC_API_KEY`, ...). Setup stores only the variable *name*;
`config.toml` never contains a secret. The setup connection test holds the
pasted key in process memory for the test calls, redacts it from every
diagnostic, and never persists it.

You may save a configuration without a key — Remy records provider and
model and reports authentication as unconfigured until the variable is set.

## Custom endpoints

Choose the `custom` provider, the correct compatibility
(`openai`|`anthropic`), and your base URL. Setup shows the destination
host before any credential is sent. Manual model ID entry is required
(discovery runs only where the endpoint supports it).

## Troubleshooting

- **Invalid credentials vs rate limit vs outage:** each surfaces
  distinctly — read the message; a 401 is your key, a 429 is the
  provider's limit, a 5xx/connection error is their side or network.
- **Unknown model:** the provider rejected the ID. Re-run discovery or
  check the provider's current model list — IDs retire.
- **Endpoint mismatch:** Anthropic key against an OpenAI URL (or vice
  versa) fails at the protocol layer; re-check the compatibility choice
  in setup.
- **Discovery empty:** without a key, or where the endpoint has no list
  API, Remy falls back to the catalog and says so.
