# serve-profiles

Known-good llama.cpp serving profiles. A profile is the set of upstream builds that run together
on one hardware class, the models and the flags each one runs with, the versions refused and
why, and the measurements behind each choice. The package validates a profile, renders it into
the two formats a llama.cpp server reads, holds its pins to what upstream actually published, and
boots the pinned build on a CPU runner.

The scarce thing it records is not the config. It is the reason behind each line: which newer
pin was refused and the upstream issue that says why, and which flag value was measured best
and the table that shows it.

## A profile

One TOML file per hardware class (`src/serve_profiles/profiles/<name>.toml`), validated by
`serve_profiles.schema.Profile`:

| table | holds |
|---|---|
| `[hardware]` | VRAM, architecture, and the release asset family it runs (`win-x64`, `ubuntu-x64`) |
| `[pins]` | llama.cpp stable tag, the b-build it ships, CUDA minor, an optional tag skipped on purpose, llama-swap, driver |
| `[[models]]` | id, role (`chat`/`embed`/`rerank`), quantization, `resident` or `on-demand`, ttl, aliases, the GGUF (repository, file, revision, sha256) and its vision projector, and one flag per string |
| `[[known_bad]]` | what is refused, why, the upstream report, and the versions or flag it covers |
| `[[evidence]]` | a claim, the method, the date, the tuple it was measured on, and the table of numbers |
| `[swap]` | llama-swap only: health-check timeout, log level, the concurrency matrix |
| `[smoke]` | the profile model whose flags the CPU smoke boots, and the small public model it boots them on |

**Unknown is left out, never zero.** An evidence row that did not record its CUDA version omits
it, and a row with any of the three tuple fields missing cannot prove a tuple. A render states
`UNPROVEN` until some evidence row was measured on exactly the pinned llama.cpp build, CUDA minor
and llama-swap version.

Host values are never in a profile: the binary path, the model and log directories and the port
are render inputs. The flags a renderer owns (`--port`, `--host`, `--model`, `--mmproj`,
`--alias`, `--log-file`) are refused in a profile, and so is a flag value holding whitespace, `#`
or `;` (a preset INI ends a value at either comment character; in a YAML folded scalar a `#`
line is data, so a comment there becomes server arguments).

## Commands

```text
serve-profiles list
serve-profiles validate      [--profile NAME|FILE]
serve-profiles check         [--profile NAME|FILE]
serve-profiles render        [--profile NAME|FILE] --target llama-swap|presets --models-dir DIR
                             [--server PATH] [--logs-dir DIR] [--port N] [--out FILE]
                             [--alias MODEL=NAME[,NAME...]]...
serve-profiles smoke         [--profile NAME|FILE] --cache DIR
serve-profiles swap-validate [--profile NAME|FILE] --cache DIR --config FILE
serve-profiles presets-validate [--profile NAME|FILE] --cache DIR --presets FILE
```

Exit 0 is clean, 1 is findings, 2 is "could not look" (an unreadable file, an unreachable
upstream, a download that did not verify, a binary that cannot start, bad arguments).
Could-not-look is never a pass.

- **validate** (offline): the schema, then the profile against its own `known_bad` rows (a pinned
  CUDA or llama.cpp version it refuses, a refused flag on a model, a skip with no reason) and the
  skip rule.
- **check** (network): `validate`, then the pins against GitHub; each finding is reported once. The stable tag must not be a
  prerelease, its `nightly-tag.txt` must name exactly the pinned b-build, and that build must
  publish both the CUDA archive and its runtime for the pinned CUDA minor (the finding names the
  CUDA versions on offer). A skip at or below the release is stale; a release that IS the skip
  gets one finding, "close this change", and nothing else. The llama-swap tag must be a release.
- **render**: a llama-swap `config.yaml` or a llama.cpp router presets INI
  (`llama-server --models-preset FILE`). Both are written as text, held to golden files, and
  start with the tuple and its proof status. In the INI, keys are option names without dashes, a
  bare switch is `= true`, `[*]` holds what every model sets alike, `alias` carries the aliases
  and a resident model gets `load-on-startup = true`. A path is joined with `\` when the directory
  given holds one, else `/`. The profile carries only public aliases; the names one host's clients
  call a model by are a host input, `--alias MODEL=NAME[,NAME...]` (repeatable), appended after
  the profile's own and refused if they name no model or clash with an id or alias. Free text
  (claims, names) is written one physical line per comment line, so a line break in a claim
  cannot leave a bare YAML key or INI line behind.
- **smoke** (network): fetch the pinned b-build's CPU release for this machine and the profile's
  smoke model, each verified by sha256 (release assets by the digest GitHub reports; an asset
  with no digest is refused), boot `llama-server` with the smoke target's flags minus
  `GPU_ONLY_FLAGS`, and require one chat completion. With `--spec-type` among the flags it also
  requires drafted tokens: a draft type the model cannot serve is a startup error on some builds
  and a silent slowdown on others. Downloads are cached in `--cache` and re-verified on reuse.
- **swap-validate** (network): `llama-swap -validate` at the pinned version against a rendered
  config. A config that is not a file is could-not-look (llama-swap itself would report it as a
  rejection).
- **presets-validate** (network): the pinned CPU build started as a router on a rendered presets
  INI. An option the build does not know stops the router at startup (a finding); a router that
  starts must list every profile model under its id with the profile's aliases. The model files
  need not exist.

## The first profile: `16gb-blackwell`

One 16 GB Blackwell GPU serving a resident 9B vision chat model with multi-token-prediction
drafting, CPU-only embedding and reranking models beside it, and an on-demand 27B A/B candidate.
Its receipts include the `--spec-draft-n-max` A/B (3 beats 5: prose -11.3%, long -7.0%, structured
flat), the 64K shared KV pool at 3 slots (12.0 GB vs 14.2 GB at 96K), and the rejected
GPU-resident aux models (driver paging cut chat decode from 154 to 10 tok/s). Its known-bad list
includes CUDA 13.2, llama.cpp v1.1.0 (upstream ggml-org/llama.cpp#33126), `--cache-reuse`
alongside a vision projector, and the `#`-in-a-folded-`cmd` trap.

## Dependencies

The standard library and pydantic. The YAML and INI are written as text and held to golden
files (a YAML library would add a dependency to write a dozen fixed shapes; `configparser`
cannot write the bare `version = 1` line the preset format puts before the first section);
TOML is read with `tomllib`, GitHub and Hugging Face with `urllib`.

The preset INI format was read from upstream at the pinned build: `common/preset.cpp` (the
parser: `[;#]` comments, `key = value`, unknown keys refused, a negated switch reversed) and
`tools/server/README.md` ("Model presets"). `llama-swap -validate` is in `llama-swap.go` at v277.
