# host-kit

The mechanisms a host runs with nothing but bash, POSIX awk and a stdlib `python3`. A host has no
package manager, so these are not imported from an installed kit: they ship as files under
`host_kit/files/`, a consumer VENDORS them beside its scripts, and its CI holds every copy
byte-equal to the kit at the pinned version.

## Vendoring

A consumer's `host-kit.toml`:

```toml
pin = "0.1.0"

[[vendor]]
dest = "scripts"
files = ["lib_env.py", "lib-env.sh"]
tokens = { HOST_KIT_ENV_FILE = "APP_ENV_FILE" }
```

- `host-kit vendor --write` renders each file into `dest`, with every declared token replaced
  (whole word) by the consumer's value. Instance values stay in the consumer; the kit holds none.
- `host-kit vendor --check` (CI, at the pin) exits 1 on a missing or drifted copy, and 2 when it
  cannot look: an unreadable config, an unknown file or token, or a running kit that is not `pin`.

## Files

| file | what | tokens |
|---|---|---|
| `lib-env.sh` | `env_get KEY [FILE]` / `env_has`: read a .env the way docker compose does (rc 0 / 1 absent / 2 refused) | `HOST_KIT_ENV_FILE`: the variable naming the default file |
| `lib_env.py` | the same reader for a stdlib `python3`: `get`, `load`, `parse`, and a `get` / `digest` CLI | `HOST_KIT_ENV_FILE` |

The reference is compose-go v2.16.2's `dotenv` parser and template expander. The two readers are
tested over one fixture against answers docker compose itself produced, and CI re-asks compose on
every run. Where compose would answer and a reader does not port the rule, the reader refuses; it
never answers differently. Errors name a line, never a value.
