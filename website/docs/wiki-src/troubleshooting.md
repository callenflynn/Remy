# Troubleshooting

## Missing credentials

`remy doctor` names the expected variable. Set it and retry — no restart
needed beyond a new chat:

```sh
export OPENAI_API_KEY="..."
remy doctor
```

A saved configuration without a key reports authentication as
unconfigured; that is by design, not an error.

## Invalid model IDs

The provider rejected the ID (`unknown model` / 404). Model IDs retire —
re-run `remy setup` model discovery, or paste a current ID from the
provider's docs as a manual entry. Remy never substitutes another model.

## Provider and network errors

- **401 / invalid key:** the key is wrong or revoked. Regenerate at the
  provider, update the environment variable.
- **429:** rate limit — wait, or lower parallelism/budgets.
- **5xx / connection errors:** provider-side or network. Retry; check
  their status page.
- **Endpoint mismatch:** Anthropic key on an OpenAI URL (or reverse) fails
  at the protocol layer — re-check the setup compatibility choice.

## Installation problems

- `remy: command not found` — run the PATH line the installer printed, or
  restart the terminal.
- Checksum/version/health-check failure — the installer aborts with the
  previous install untouched. Re-run; if it persists, download the
  `remy-<target>` binary + `.sha256` from
  [releases](https://github.com/callenflynn/Remy/releases) and verify by hand.
- Unsupported platform message — names what was detected; no partial
  install to clean up.

## Startup failures

Run `remy doctor` first — it validates config, providers, store, and
updates in one pass. Corrupt TOML is the common cause: the error names
the file and line; restore from your backup copy.

## Config / data path confusion

Two layouts exist (see [Configuration](configuration.md)): installed
(`~/remy/...`) and source-checkout (`~/.config/remy`, ...). The binary
picks the installed layout only when running from inside one
(`manifest.json`, or `REMY_HOME` forced). `remy version` prints the
active install root — if your chats "disappeared", you are probably
looking at the other layout's database.

## Diagnostics

```sh
remy doctor       # full validation
remy version      # version, channel, commit, install root
remy update status
```

Still stuck? Open an issue with the `remy doctor` output (secrets are
redacted automatically):
[github.com/callenflynn/Remy/issues](https://github.com/callenflynn/Remy/issues).
