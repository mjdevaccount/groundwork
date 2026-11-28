"""content_data.registry -- content sources and packs as CONFIGURATION.

A domain's content.yaml declares its content sources; `loader` validates it against the kinds the
plugins registered (`hookspecs`, `plugins`, `kinds`) and builds the domain's lane specs; `packs`
fingerprints the prompt packs a source runs (`pack_sha`); `schema` renders content.schema.json.
"""
