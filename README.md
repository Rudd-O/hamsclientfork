# hamsclientfork

Python client for the public data of MeteoSwiss, the Swiss federal office
of meteorology: forecasts by postal code, the latest measurements of the
automatic weather and precipitation stations, and the station list.  It
powers the [MeteoSwiss integration for Home Assistant](https://github.com/Rudd-O/homeassistant-meteoswiss).

This is a fork of https://github.com/websylv/hamsclient, whose author
stopped maintaining it.  It is released on PyPI as `hamsclientfork`.

## Installation

```bash
pip install hamsclientfork
```

Python 3.10 or newer.

## Usage

`AsyncMeteoSwissClient` uses asyncio and aiohttp.  Pass your own
`aiohttp.ClientSession`, or let the client create one and close it:

```python
import asyncio

from hamsclientfork import AsyncMeteoSwissClient, StationType


async def main() -> None:
    async with AsyncMeteoSwissClient() as client:
        # Forecast for a postal code and measurements of stations.
        data = await client.get_data(4500, "GRE", "WHF", name="Solothurn")
        print(data["forecast"]["regionForecast"][0])
        print(data["condition_by_station"]["GRE"]["tre200s0"])  # °C

        # Stations, and the one closest to a position.
        code = await client.get_closest_station(47.21, 7.53, StationType.WEATHER)
        print(code, await client.get_station_name(code))


asyncio.run(main())
```

To share downloads between callers, fetch the parts separately:
`get_forecast()` with `parse_forecast()`, and `get_measurement_rows()`,
the same for all stations, with `parse_conditions()`.

The measurement columns (`tre200s0`, `rre150z0`, …) are described by
MeteoSwiss at
https://data.geo.admin.ch/ch.meteoschweiz.messwerte-aktuell/info/VQHA80_en.txt.

### Errors

- Network and HTTP errors are raised as `aiohttp.ClientError`, timeouts as
  `TimeoutError`.  Every request has a timeout (`request_timeout`, ten
  seconds by default).
- `MeteoSwissFormatError`, a `ValueError`, means MeteoSwiss answered with
  data in an unexpected format, usually because it changed a file or API.
- A postal code without forecast gives `forecast` `None`.
- The forecast API answers some requests with XML instead of JSON; both
  clients read either and return the same data.

The synchronous `meteoSwissClient` of earlier versions, based on
`requests`, is still available and unchanged.

## Development

```bash
pip install -e . pytest pytest-asyncio responses ruff mypy types-requests types-beautifulsoup4
pytest                 # tests with recorded MeteoSwiss answers
pytest -m live --live  # tests against the real services
ruff check . && mypy
```

## Releasing

1. Set `__version__` in `hamsclientfork/__init__.py` and add the changes
   to `CHANGELOG.md`.
2. Publish a GitHub release with a tag such as `v0.3.0`.  The *Publish to
   PyPI* workflow tests, builds and uploads the package.

The workflow uses PyPI trusted publishing, so no token is stored in the
repository.  Once, the maintainer registers it on pypi.org: project
`hamsclientfork` → *Publishing* → add a GitHub publisher with this
repository, workflow `publish.yaml` and environment `pypi`.  Then create
the environment `pypi` in the repository settings.
