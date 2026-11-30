"""content_data -- a domain-neutral content core: a content-source registry as data.

It owns no table, no schedule and no process: a DOMAIN composes it with its own `content.yaml`,
source model, lane spec, ports and report sink, at its composition root. It imports no consumer
(the workspace's import-linter contracts).
"""

__version__ = "0.16.0"
