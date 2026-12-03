"""Shared fixtures for the hamsclientfork test suite.

All HTTP traffic is mocked with ``responses`` using real responses recorded
from the MeteoSwiss, geo.admin.ch and Nominatim services.  Tests marked
``live`` talk to the real services and only run with ``--live``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import responses

from hamsclientfork.client import (
    CURRENT_CONDITION_URL,
    CURRENT_PRECIPITATION_URL,
    STATION_URL,
)

FIXTURES = Path(__file__).parent / "fixtures"

# Test locations: name, postal code, latitude, longitude.
LOCATIONS = {
    "solothurn": (4500, 47.2088, 7.5323),
    "grenchen": (2540, 47.1921, 7.3958),
    "zuerich": (8001, 47.3769, 8.5417),
    "ulrichen": (3988, 46.5050, 8.3080),
    "lugano": (6900, 46.0037, 8.9511),
}

FORECAST_RE = re.compile(
    r"https://app-prod-ws\.meteoswiss-app\.ch/v2/forecast\?plz=(\d+)00.*"
)
NOMINATIM_RE = re.compile(r"https://nominatim\.openstreetmap\.org/reverse\?.*")


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help="run tests against the real MeteoSwiss services",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if config.getoption("--live"):
        return
    skip_live = pytest.mark.skip(reason="needs --live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


def _forecast_callback(
    request: responses.PreparedRequest,
) -> tuple[int, dict[str, str], bytes]:
    assert request.url is not None
    match = FORECAST_RE.match(request.url)
    assert match is not None
    path = FIXTURES / f"forecast_{match.group(1)}.json"
    if not path.exists():
        path = FIXTURES / "forecast_1000.json"  # unknown postal code
    return 200, {"Content-Type": "application/json"}, path.read_bytes()


def _nominatim_callback(
    request: responses.PreparedRequest,
) -> tuple[int, dict[str, str], bytes]:
    assert request.url is not None
    name = (
        "nominatim_2540.json" if "lat=47.19" in request.url else "nominatim_4500.json"
    )
    return 200, {"Content-Type": "application/json"}, fixture_bytes(name)


@pytest.fixture
def meteoswiss_api() -> Iterator[responses.RequestsMock]:
    """Mock all remote services with recorded data."""
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        rsps.add_callback(responses.GET, FORECAST_RE, callback=_forecast_callback)
        rsps.add_callback(responses.GET, NOMINATIM_RE, callback=_nominatim_callback)
        rsps.add(
            responses.GET,
            CURRENT_CONDITION_URL,
            body=fixture_bytes("VQHA80.csv"),
            content_type="binary/octet-stream",
        )
        rsps.add(
            responses.GET,
            CURRENT_PRECIPITATION_URL,
            body=fixture_bytes("VQHA98.csv"),
            content_type="binary/octet-stream",
        )
        rsps.add(
            responses.GET,
            STATION_URL,
            body=fixture_bytes("stations_fr.csv"),
            content_type="binary/octet-stream",
        )
        yield rsps
