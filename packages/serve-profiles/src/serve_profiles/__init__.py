"""Known-good llama.cpp serving profiles: pins, flags and receipts, rendered and re-proved.

A profile (`schema.Profile`, one TOML file per hardware class) holds the upstream builds that run
together, the models and the flags each runs with, the versions refused and why, and the
measurements behind the choices. `render` writes it as a llama-swap config or a llama.cpp router
presets INI; `rules` holds it to itself and to what upstream published; `smoke` boots the pinned
CPU build with its flags. The CLI is `serve-profiles` (`serve_profiles.cli`).
"""
