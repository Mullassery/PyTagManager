# Vendor detection

Every scanner asks one registry, `pytagmanager.providers.registry`, what a
script, a snippet or a request belongs to: `scan-tags`, `diagnose`,
`site-audit`, the GTM container audit, the performance inventory and the
consent checks. Adding a vendor there adds it everywhere.

## What a match says

| Field | Meaning |
| --- | --- |
| `provider`, `name`, `category` | The technology |
| `role` | `script`: its code was loaded. `beacon`: it was sent data |
| `account_ids` | Pixel, property, site or container IDs, when present |
| `events`, `kind` | Event names, and `page_view`, `interaction`, `identity` or `unknown` |
| `confidence` | `high`: a domain the vendor owns. `medium`: a file name or path that a site can serve from its own domain, such as `matomo.php` |
| `evidence` | Host and path. Query strings are left out because they can hold personal data |
| `failed` | The request was blocked, failed or answered with an error |
| `rule_version` | The version of the provider's rules |

Loading a vendor's script never counts as proof that its tracking works, and
a failed request never counts as data sent. One request can match several
providers.

## Add your own

Put the definitions in a JSON file and pass it before the command:

```bash
pytagmanager --providers providers.json scan-tags https://example.com
```

```json
{
  "providers": [
    {
      "id": "acme",
      "name": "Acme Analytics",
      "category": "analytics",
      "purpose": "analytics",
      "hosts": ["acme.example"],
      "scripts": ["cdn\\.acme\\.example/a\\.js\\?site=(?P<id>\\w+)"],
      "endpoints": [{"host": "acme.example", "path": "/hit"}],
      "id_fields": ["site"],
      "event_fields": ["events.name"]
    }
  ]
}
```

| Field | Use |
| --- | --- |
| `id`, `name`, `category` | Required |
| `scripts` | Patterns for script URLs. A group named `id` captures the account |
| `inline` | Patterns for inline script text |
| `endpoints` | Where data is sent: `host` (with its subdomains), an optional `path` pattern and `confidence` |
| `id_fields`, `event_fields` | Query or form parameters, or dotted paths into a JSON body |
| `purpose`, `vendor`, `hosts` | For consent checks. `purpose` is `analytics`, `advertising` or `personalization` |
| `version` | Shown with each match |

At least one of `scripts`, `inline` or `endpoints` is needed.

From Python, register a provider directly. Subclass `MartechProvider` and
override `match`, `parse`, `identify` or `classify` for an unusual format:

```python
from pytagmanager.providers import MartechProvider, endpoint, registry

registry.register(
    MartechProvider(
        id="acme",
        name="Acme Analytics",
        category="analytics",
        purpose="analytics",
        beacons=(endpoint("acme.example", "/hit"),),
        id_fields=("site",),
    )
)
```

## What is tested

`tests/python/test_providers.py` covers each detectable provider installed
directly, loaded through GTM in real Chromium, and seen only on the network,
plus requests that only look like tracking and a page with no vendors.
Precision and recall are 1.00 for each provider **on those fixtures**. They
are written from the vendors' documented formats, not captured from live
sites, so treat the score as a regression check and not as a field accuracy.

## Limits

- Six ad exchanges are known by domain only, for consent checks.
- A container served from the site's own domain is found when its `GTM-` ID is
  in the script URL. A proxy that hides or encodes the ID is not recognised.
- Adobe XDM payloads are identified by data stream and event type; their other
  fields are not interpreted.
