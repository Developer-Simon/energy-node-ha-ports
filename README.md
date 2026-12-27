# energy-node-ha-ports

<img src="assets/logo.svg" alt="energy-node-ha-ports logo" width="100" align="right">

This repository turns selected Home Assistant integrations into services for [energy-node](https://github.com/Developer-Simon/energy-node). It holds no Home Assistant code itself. It pins a Home Assistant release, describes the changes a port needs as data and builds one installable wheel per port.

## How a port is built

1. `ha.json` pins a Home Assistant version and the SHA-256 of its PyPI wheel.
2. The builder downloads that wheel, checks the checksum and extracts `homeassistant/components/<domain>/`.
3. `rules.json` rewrites the imports from `homeassistant.` to `energy_node_common.ha.`, the compatibility layer that lives in energy-node. Files a port does not need (config flow, diagnostics and similar) are dropped or replaced by small stubs.
4. The result becomes the wheel `energy-node-ha-<domain>` with the version `<ha_version>.post<revision>`.
5. A smoke test imports every module and, where the network allows it, runs the integration once against a recording MQTT client.
6. `catalog.json` lists every wheel with its checksum.

Each port is described by `ports/<domain>/port.json`. The layer version comes from `layer.json`.

### Polling

`service.json` can map the rates of the node to the requests of the integration. The block ends up unchanged in the manifest of the port.

```json
"poll_floor_s": 60,
"polling": {
  "interval":   {"default_s": 300, "targets": ["coordinator:LiveCoordinator"]},
  "diagnostic": {"default_multiplier": 12, "targets": ["options:firmware_interval:min"]}
}
```

`interval` follows `services.ha_<domain>.poll_interval_s` in the `config.json` of the node. `diagnostic` is optional and follows that value times `diagnostic_poll_multiplier`. The defaults are the start values on the node.

| Target | Meaning |
|---|---|
| `coordinator:*` | every coordinator with an interval, not together with `diagnostic` |
| `coordinator:<class>` | the coordinators of this class |
| `options:<key>:<s\|min\|h>` | a key in the options of the config entry, in this unit |
| `data:<key>:<s\|min\|h>` | a key in the data of the config entry, in this unit |

The build fails when a default is below `poll_floor_s`, a target is unknown or used twice, or a class is not in the code. Without the block the integration keeps its own interval.

Forecast.Solar polls every 30 minutes on its own when an API key is set. With the mapping it starts at 60 minutes for everyone. Set `poll_interval_s` to 1800 to get the old rate back.

```bash
python3 -m venv .venv
.venv/bin/pip install setuptools wheel pytest build
.venv/bin/python -m ha_ports_builder build --all
```

The wheels and `catalog.json` end up in `dist/`.

The smoke test needs the compatibility layer pinned in `layer.json`. Install it with `.venv/bin/pip install "$(.venv/bin/python -c 'from ha_ports_builder.config import load_layer; print(load_layer("layer.json").requirement)')"`, then install the wheels from `dist/` and run `.venv/bin/python -m energy_node_common.ha.smoke <domain>`.

## Catalog

Every release carries `catalog.json` and `catalog.json.sig`. The catalog lists everything an installer or node needs for each port:

- the port wheel with its URL and SHA-256, pointing at the release tag, never at `latest`
- the dependency wheels per architecture (`arm64` and `amd64`) with URL and SHA-256
- the energy-node service manifest and the form schema of the device records
- an architecture is left out of a port when one of its dependencies has no finished wheel for it

The signature is a raw ed25519 signature of the exact bytes of `catalog.json`. The public key is `keys/ports_signing_key.pub.pem`. To check a download:

```
openssl pkeyutl -verify -pubin -inkey keys/ports_signing_key.pub.pem -rawin -in catalog.json -sigfile catalog.json.sig
```

The release job signs with the secret `PORTS_SIGNING_KEY` and verifies the result against the key in the repository before it publishes.

## Expert mode

`python -m ha_ports_builder components [--json]` lists every domain of the pinned Home Assistant wheel and marks the curated ones. `python -m ha_ports_builder expert <domain> --arch arm64|amd64 --out DIR --report FILE` builds one integration as an unsigned port into DIR and always writes the JSON report to FILE. Expert ports are never signed or published in the catalog. Exit code 0 means `ok`, 1 `failed`, 2 `rejected`. The form defaults of the integration's `config_flow.py` prefill the hint defaults of each entry key, read statically without running the code, and secret keys never get a value.

Report reason codes:

- `rejected`: `CURATED` (shipped by the release), `UNKNOWN_DOMAIN`, `HARDWARE_DISCOVERY` (bluetooth or usb keys), `UNSUPPORTED_TYPE` (integration type hardware or system), `DEPENDENCIES` (a hard dependency outside `http`, `network`, `zone`, entries in `after_dependencies` only give a warning), `NO_CODE` (the component has no Python files)
- `failed`: `FETCH` (component could not be read), `CONFIG`, `REWRITE`, `MISSING_NAMES`, `NO_WHEEL <package>`, `DOWNLOAD`, `BUILD`, `PRETEST`, `INTERNAL` (unexpected error).

Every `failed` and `rejected` report carries a prefilled `issue_url`, except `CURATED` and `UNKNOWN_DOMAIN`. The draft holds the reason and detail, never device data.

An `ok` report also carries `devices_hint`: the config entry keys the integration reads from its code (key, where, required, default, secret, label, description), plus warnings `dynamic_access` or `truncated`. The builder scans the unwritten component with `ast` only and never runs it. The same data is written as `devices_hint.json` next to `port.json`, for viewing only. The installer copies just `port.json` and the wheels. `devices_hint` is `null` for `failed` and `rejected` reports.

It also carries `polling_hint`, read from the code in the same way:

- `coordinators`: name and `interval_s` of each polling coordinator, `null` when the interval is not a fixed value in the code
- `keys`: config entry keys named `interval` or `*_interval`, with where and default
- `suggestion`: one target each for `interval` and `diagnostic`, or `null`. A key target has no unit and no `default_s`, because the code does not tell the unit. The user has to choose it.

The builder never writes the suggestion into `port.json`. `polling_hint` is `null` for `failed` and `rejected` reports and when the scan fails.

The static smoke test needs the compatibility layer `energy_node_common` with its `paho-mqtt` dependency importable in the builder environment.

## HACS custom integrations

`python -m ha_ports_builder hacs <owner/name or URL> --arch arm64|amd64 --out DIR --report FILE [--ref REF] [--domain D] [--cache DIR] [--listed|--not-listed]` builds one GitHub repository of a HACS custom integration as an unsigned, local port. It takes the latest release, or the default branch when there is none, and reads the token from `GITHUB_TOKEN` when it is set. The token is never written to the report or the port.

The repository is untrusted. Its code is never imported or run on the machine that builds it. The static smoke test does not run for HACS ports. The real check runs later, sandboxed, on the node. pip only downloads finished wheels, and requirements must be plain names with an optional version. URLs, paths and options are rejected with `REQUIREMENTS`.

Some integrations import a package that Home Assistant ships and therefore leave it out of `manifest.json`. For a fixed list of such import names (`ha_ports_builder/ha_packages.py`) the builder adds the package to the port, without a version pin. Unknown import names are never added.

The report has the same shape as the expert report, plus a `source` object with the repository, commit, release, archive hash and license. `pretest` is always `skipped`. Exit code 0 means `ok`, 1 `failed`, 2 `rejected`.

Report reason codes beyond the expert ones:

- `rejected`: `MULTIPLE_DOMAINS` (with a `domains` list, rerun with `--domain`), `REQUIREMENTS`
- `failed`: `GITHUB_RATE_LIMIT` (the detail names the reset time), `GITHUB_NOT_FOUND`, `ARCHIVE_UNSAFE`, `NO_COMPONENT`, `DOMAIN_MISMATCH`

Warnings: `HA_NEWER`, `SHADOWS_CURATED`, `NO_RELEASE`, `NO_LICENSE`, `NOT_LISTED`, and the push warning of the expert mode.

Only layer failures (`REWRITE`, `MISSING_NAMES`, `NO_WHEEL`, `BUILD`) get an `issue_url`. It points to this repository with the label `hacs`, never to the author of the integration.

## Staying current

A scheduled workflow checks PyPI every day. When a new stable Home Assistant release appears, it opens a pull request that bumps `ha.json` and shows what changed in the ported components. Translations other than English and German do not count and are left out of the diff. The workflow also runs the builder tests and reports them in the pull request. If the ported components are identical to the pinned release, it only checks, keeps the pin and opens no pull request, so there is no release either.

## License

Apache License 2.0, see `LICENSE`. Ported files are derived from Home Assistant core and carry a header that names their origin. See `NOTICE`. Home Assistant is named here only to describe where the code comes from.
