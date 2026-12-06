# energy-node-ha-ports

This repository turns selected Home Assistant integrations into services for [energy-node](https://github.com/Developer-Simon/energy-node). It holds no Home Assistant code itself. It pins a Home Assistant release, describes the changes a port needs as data and builds one installable wheel per port.

## How a port is built

1. `ha.json` pins a Home Assistant version and the SHA-256 of its PyPI wheel.
2. The builder downloads that wheel, checks the checksum and extracts `homeassistant/components/<domain>/`.
3. `rules.json` rewrites the imports from `homeassistant.` to `energy_node_common.ha.`, the compatibility layer that lives in energy-node. Files a port does not need (config flow, diagnostics and similar) are dropped or replaced by small stubs.
4. The result becomes the wheel `energy-node-ha-<domain>` with the version `<ha_version>.post<revision>`.
5. A smoke test imports every module and, where the network allows it, runs the integration once against a recording MQTT client.
6. `catalog.json` lists every wheel with its checksum.

Each port is described by `ports/<domain>/port.json`. The layer version comes from `layer.json`.

```bash
python3 -m venv .venv
.venv/bin/pip install setuptools wheel pytest build
.venv/bin/python -m ha_ports_builder build --all
```

The wheels and `catalog.json` end up in `dist/`.

The smoke test needs the compatibility layer pinned in `layer.json`. Install it with `.venv/bin/pip install "$(.venv/bin/python -c 'from ha_ports_builder.config import load_layer; print(load_layer("layer.json").requirement)')"`, then install the wheels from `dist/` and run `.venv/bin/python -m ha_ports_builder.smoke <domain>`.

## Staying current

A scheduled workflow checks PyPI every day. When a new stable Home Assistant release appears, it opens a pull request that bumps `ha.json` and shows what changed in the ported components.

## License

Apache License 2.0, see `LICENSE`. Ported files are derived from Home Assistant core and carry a header that names their origin. See `NOTICE`. Home Assistant is named here only to describe where the code comes from.
