# Changelog

## Unreleased

### Added
- `AsyncMeteoSwissClient.get_plz_detail()` and `parse_hourly_conditions()`:
  the weather symbol and the probability of precipitation of every three
  hours, from the detailed forecast of the MeteoSwiss app (`v2/plzDetail`).
  The symbols start at midnight, local time, like the hourly values.
  Based on #6 by swissmanu.

## 0.3.0

### Fixed
- The forecast failed with `JSONDecodeError`: the API answers some
  requests with XML (`application/xhtml+xml`) instead of JSON, and caches
  that answer for its URL.  The client now asks for JSON and, when it gets
  XML all the same, reads the XML, which holds the same data (idea from
  jgate, #9).
- `get_all_stations()` and `get_closest_station()` returned nothing when
  called without a station type; they now return all stations.
- An HTTP error while downloading the station list is raised instead of
  caching an empty list.
- Every HTTP request has a timeout (ten seconds).
- The library identifies itself to Nominatim instead of sending a fake
  browser user agent, which Nominatim blocks.

### Added
- `AsyncMeteoSwissClient`, an asyncio client built on aiohttp that
  accepts the caller's `aiohttp.ClientSession`.  `aiohttp` is now a
  dependency.  The synchronous `meteoSwissClient` is unchanged.
- `MeteoSwissFormatError`, a `ValueError` the asyncio client raises when
  MeteoSwiss answers with data in an unexpected format.
- `get_measurement_rows()`, `parse_conditions()` and `parse_forecast()` to
  fetch and parse forecast and measurements separately, and to share the
  measurement rows between callers.
- The `Station` TypedDict and reusable parsing functions.
- The package is typed (`py.typed`) and checked with `mypy --strict`.
- A test suite with recorded MeteoSwiss data, CI, and a workflow that
  publishes releases to PyPI.

### Changed
- Requires Python 3.10 or newer, which the code already needed.
