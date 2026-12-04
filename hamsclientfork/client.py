import csv
import datetime
import json
import logging
import re
from collections.abc import Iterable
from enum import Enum
from typing import Any, TypedDict
from xml.etree import ElementTree

import geopy  # type: ignore[import-untyped]
import geopy.distance  # type: ignore[import-untyped]
import requests
from bs4 import BeautifulSoup


def _is_json_response(response: requests.Response) -> bool:
    return "json" in response.headers.get("Content-Type", "")


class MeteoSwissFormatError(ValueError):
    """The MeteoSwiss services answered with data in an unexpected format.

    Usually means that MeteoSwiss changed a file or an API.
    """


class StationType(str, Enum):
    """Station type."""

    WEATHER = "weather"
    PRECIPITATION = "precipitation"


_LOGGER = logging.getLogger(__name__)

_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;"
    "q=0.9,image/webp,*/*;q=0.8",
    "Accept-Encoding": "gzip, deflate, sdch",
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML"
    ", like Gecko) Chrome/1337 Safari/537.36",
}

# Seconds to wait for a remote service before giving up.  Without a timeout
# a stalled connection blocks the calling thread forever.
REQUEST_TIMEOUT = 10

NOMINATIM_USER_AGENT = "hamsclientfork (+https://github.com/Rudd-O/hamsclientfork)"

MS_BASE_URL = "https://www.meteosuisse.admin.ch"
JSON_FORECAST_URL = "https://app-prod-ws.meteoswiss-app.ch/v2/forecast?plz={}00&graph_startLowResolution=true&warning=true"
MS_SEARCH_URL = "https://www.meteosuisse.admin.ch/home/actualite/infos.html?ort={}&pageIndex=0&tab=search_tab"
CURRENT_CONDITION_URL = (
    "https://data.geo.admin.ch/ch.meteoschweiz.messwerte-aktuell/VQHA80.csv"
)
CURRENT_PRECIPITATION_URL = (
    "https://data.geo.admin.ch/ch.meteoschweiz.messwerte-aktuell/VQHA98.csv"
)
STATION_URL = "https://data.geo.admin.ch/ch.meteoschweiz.messnetz-automatisch/ch.meteoschweiz.messnetz-automatisch_fr.csv"
STATION_TYPE_PRECIPITATION = "Précipitation"
STATION_TYPE_WEATHER = "Station météo"

MS_24FORECAST_URL = (
    "https://www.meteosuisse.admin.ch/product/output/forecast-chart/{}/fr/{}00.json"
)
MS_24FORECAST_REF = "https://www.meteosuisse.admin.ch//content/meteoswiss/fr/home.mobile.meteo-products--overview.html"


class CurrentWeather(TypedDict):
    time: int
    icon: int
    iconV2: int
    temperature: float


class DayForecast(TypedDict):
    dayDate: str
    iconDay: int
    iconDayV2: int
    temperatureMax: float
    temperatureMin: float
    precipitation: float


def DayForecast_from_meteoswiss_data(data: dict[str, Any]) -> DayForecast:
    return DayForecast(
        dayDate=data["dayDate"],
        iconDay=int(data["iconDay"]),
        iconDayV2=int(data["iconDayV2"]),
        temperatureMax=float(data["temperatureMax"]),
        temperatureMin=float(data["temperatureMin"]),
        precipitation=float(data["precipitation"]),
    )


class HourlyForecast(TypedDict):
    time: datetime.datetime
    temperatureMax: float
    temperatureMean: float
    temperatureMin: float
    precipitationMax: float
    precipitationMean: float
    precipitationMin: float


def HourlyForecast_from_meteoswiss_data(data: dict[str, Any]) -> list[HourlyForecast]:
    time = datetime.datetime.fromtimestamp(
        data["start"] / 1000, tz=datetime.timezone.utc
    )
    results: list[HourlyForecast] = []
    for idx in range(
        min(
            [
                len(data["temperatureMin1h"]),
                len(data["temperatureMax1h"]),
                len(data["temperatureMean1h"]),
                len(data["precipitationMin1h"]),
                len(data["precipitationMean1h"]),
                len(data["precipitationMax1h"]),
            ]
        )
    ):
        d = HourlyForecast(
            time=time,
            temperatureMax=data["temperatureMax1h"][idx],
            temperatureMean=data["temperatureMean1h"][idx],
            temperatureMin=data["temperatureMin1h"][idx],
            precipitationMin=data["precipitationMin1h"][idx],
            precipitationMean=data["precipitationMean1h"][idx],
            precipitationMax=data["precipitationMax1h"][idx],
        )
        results.append(d)
        time = time + datetime.timedelta(hours=1)
    return results


class Forecast(TypedDict):
    plz: str
    currentWeather: CurrentWeather
    regionForecast: list[DayForecast]
    regionHourlyForecast: list[HourlyForecast]


def Forecast_from_meteoswiss_data(data: dict[str, Any]) -> Forecast:
    return Forecast(
        plz=data["plz"],
        currentWeather=data["currentWeather"],
        regionForecast=[
            DayForecast_from_meteoswiss_data(x) for x in data["regionForecast"]
        ],
        regionHourlyForecast=HourlyForecast_from_meteoswiss_data(data["graph"]),
    )


class CurrentCondition(TypedDict):
    station: str
    date: int
    tre200s0: float | None
    rre150z0: float | None
    sre000z0: float | None
    gre000z0: float | None
    ure200s0: float | None
    tde200s0: float | None
    dkl010z0: float | None
    fu3010z0: float | None
    fu3010z1: float | None
    prestas0: float | None
    pp0qffs0: float | None
    pp0qnhs0: float | None
    ppz850s0: float | None
    ppz700s0: float | None
    dv1towz0: float | None
    fu3towz0: float | None
    fu3towz1: float | None
    ta1tows0: float | None
    uretows0: float | None
    tdetows0: float | None


def CurrentCondition_from_meteoswiss_data(data: dict[str, Any]) -> CurrentCondition:
    def floatornone(val: Any) -> float | None:
        if val == "" or val == "-" or val is None:
            return None
        return float(val)

    return CurrentCondition(
        station=data["Station/Location"],
        date=int(data["Date"]),
        tre200s0=floatornone(data.get("tre200s0")),
        rre150z0=floatornone(data.get("rre150z0")),
        sre000z0=floatornone(data.get("sre000z0")),
        gre000z0=floatornone(data.get("gre000z0")),
        ure200s0=floatornone(data.get("ure200s0")),
        tde200s0=floatornone(data.get("tde200s0")),
        dkl010z0=floatornone(data.get("dkl010z0")),
        fu3010z0=floatornone(data.get("fu3010z0")),
        fu3010z1=floatornone(data.get("fu3010z1")),
        prestas0=floatornone(data.get("prestas0")),
        pp0qffs0=floatornone(data.get("pp0qffs0")),
        pp0qnhs0=floatornone(data.get("pp0qnhs0")),
        ppz850s0=floatornone(data.get("ppz850s0")),
        ppz700s0=floatornone(data.get("ppz700s0")),
        dv1towz0=floatornone(data.get("dv1towz0")),
        fu3towz0=floatornone(data.get("fu3towz0")),
        fu3towz1=floatornone(data.get("fu3towz1")),
        ta1tows0=floatornone(data.get("ta1tows0")),
        uretows0=floatornone(data.get("uretows0")),
        tdetows0=floatornone(data.get("tdetows0")),
    )


class ClientResult(TypedDict):
    name: str
    forecast: Forecast | None
    # A list of current conditions for the first station passed.
    condition: list[CurrentCondition]
    # A dictionary of station -> list of the current precipitation
    # returned by the corresponding station.
    condition_by_station: dict[str, CurrentCondition]


def ClientResult_from_meteoswiss_data(data: dict[str, Any]) -> ClientResult:
    if not data["forecast"].get("plz"):  # PLZ came back as zero or None, no forecast
        forecast = None
    else:
        forecast = Forecast_from_meteoswiss_data(data["forecast"])
    return ClientResult(
        name=data["name"],
        forecast=forecast,
        condition=[CurrentCondition_from_meteoswiss_data(x) for x in data["condition"]],
        condition_by_station={
            station: CurrentCondition_from_meteoswiss_data(condition)
            for (station, condition) in data["condition_by_station"].items()
        },
    )


class Station(TypedDict):
    code: str
    name: str
    lat: str
    lon: str
    altitude: str
    type: StationType


# The detailed forecast the MeteoSwiss app shows for a postal code; unlike
# the forecast, it has a weather symbol for every three hours.
PLZ_DETAIL_URL = "https://app-prod-ws.meteoswiss-app.ch/v2/plzDetail?plz={}00"


class HourlyCondition(TypedDict):
    """The weather symbol of three hours, starting at time."""

    time: datetime.datetime
    icon: int
    iconV2: int
    # Probability of precipitation in %, if the API gives it.
    precipitationProbability: float | None


def HourlyConditions_from_plz_detail(data: dict[str, Any]) -> list[HourlyCondition]:
    """Return the three-hour weather symbols of a detailed forecast.

    The symbols start at graph.start (midnight, local time), like the hourly
    values: night symbols (1xx) fall on the night hours.
    """
    graph = data["graph"]
    start = datetime.datetime.fromtimestamp(
        graph["start"] / 1000, tz=datetime.timezone.utc
    )
    icons = graph["weatherIcon3h"]
    icons_v2 = graph.get("weatherIcon3hV2") or icons
    probabilities = graph.get("precipitationProbability3h") or []
    return [
        HourlyCondition(
            time=start + datetime.timedelta(hours=3 * index),
            icon=int(icon),
            iconV2=int(icons_v2[index]),
            precipitationProbability=(
                float(probabilities[index]) if index < len(probabilities) else None
            ),
        )
        for index, icon in enumerate(icons)
    ]


def plz_detail_url(postcode: int | str) -> str:
    """Return the detailed forecast API URL for a Swiss postal code."""
    return PLZ_DETAIL_URL.format(postcode)


def forecast_url(postcode: int | str | None) -> str:
    """Return the forecast API URL for a Swiss postal code."""
    return JSON_FORECAST_URL.format(postcode)


_XML_INT = re.compile(r"-?\d+$")
_XML_FLOAT = re.compile(r"-?\d+\.\d*(?:[eE][-+]?\d+)?$")
_XML_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z$")
# Lists that the XML answer leaves empty, like the JSON answer does.
_XML_LISTS = {"warningsOverview", "warnings"}


def _xml_value(element: ElementTree.Element) -> Any:
    children = list(element)
    if not children:
        if element.tag in _XML_LISTS:
            return []
        text = (element.text or "").strip()
        if _XML_INT.match(text):
            return int(text)
        if _XML_FLOAT.match(text):
            return float(text)
        if _XML_TIME.match(text):
            # The JSON answer gives times as milliseconds since the epoch.
            moment = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
            return int(moment.timestamp() * 1000)
        return text
    if all(child.tag == element.tag for child in children):
        # A list: <regionForecast><regionForecast>…</regionForecast>…
        return [_xml_value(child) for child in children]
    return {child.tag: _xml_value(child) for child in children}


def forecast_from_xml(text: str) -> dict[str, Any]:
    """Return the forecast of an XML answer of the API as the JSON answer.

    The forecast API answers some requests with XML (application/xhtml+xml)
    instead of JSON, whatever they ask for.  The XML holds the same data:
    lists repeat the tag of their element, times are ISO 8601 strings.
    Idea from jgate (Rudd-O/hamsclientfork#9).
    """
    value = _xml_value(ElementTree.fromstring(text))
    if not isinstance(value, dict):
        raise ValueError("The forecast is not an XML document of fields")
    return value


def nominatim_url(lat: float, lon: float) -> str:
    return (
        "https://nominatim.openstreetmap.org/reverse"
        f"?format=jsonv2&lat={lat}&lon={lon}&zoom=18"
    )


def parse_csv(text: str) -> list[dict[str, str]]:
    """Parse a semicolon separated MeteoSwiss CSV document."""
    csv_reader = csv.DictReader(text.split("\n"), delimiter=";")
    return [row for row in csv_reader if row]


def merge_current_conditions(
    data: list[dict[str, str]],
    rain_data: list[dict[str, str]],
    stations: Iterable[str],
) -> tuple[list[dict[str, str]], dict[str, dict[str, str]]]:
    """Combine weather and precipitation measurements of the given stations.

    Returns the list of all rows of the stations, and the first row of
    each station that reported data, keyed by station code.
    """
    conditions = {}
    condition_list = []
    for station in stations:
        _LOGGER.debug("Get current condition for : %s" % station)
        stationData = [d for d in data if d["Station/Location"] == station]
        _LOGGER.debug("stationData: %s", stationData)
        rainData = [d for d in rain_data if d["Station/Location"] == station]
        _LOGGER.debug("rainData: %s", rainData)
        if rainData and not stationData:
            stationData = rainData
        elif rainData and stationData:
            # Add all values from each rain data to each station data.
            for sd, rd in zip(stationData, rainData):
                for k, v in rd.items():
                    sd[k] = v
        condition_list.extend(stationData)
        if stationData:
            conditions[station] = stationData[0]
    return condition_list, conditions


def parse_stations(data: list[dict[str, str]]) -> dict[str, Station]:
    """Turn the rows of the station list into stations keyed by code."""
    stationList: dict[str, Station] = {}
    for line in data:
        if line["Type de station"] == STATION_TYPE_PRECIPITATION:
            station_type = StationType.PRECIPITATION
        elif line["Type de station"] == STATION_TYPE_WEATHER:
            station_type = StationType.WEATHER
        else:
            continue
        stationList[line["Abr."]] = Station(
            code=line["Abr."],
            name=line["Station"],
            lat=line["Latitude"],
            lon=line["Longitude"],
            altitude=line["Altitude station m s. mer"],
            type=station_type,
        )
    return stationList


def filter_stations(
    stations: dict[str, Station], station_type: StationType | None = None
) -> dict[str, Station]:
    """Return the stations of a type, or all stations if no type is given."""
    return {
        code: station
        for code, station in stations.items()
        if station_type is None or station["type"] == station_type
    }


def closest_station(
    stations: dict[str, Station], lat: float, lon: float
) -> str | None:
    """Return the code of the station closest to a position."""
    hPoint = geopy.Point(lat, lon)
    data = []
    for station_name, station in stations.items():
        sPoint = geopy.Point("%s/%s" % (station["lat"], station["lon"]))
        distance = geopy.distance.distance(hPoint, sPoint)
        data.append((distance.km, station_name))
    data.sort(key=lambda tup: tup[0])
    if not data:
        _LOGGER.warning(
            "Unable to get closest station for lat : %s lon : %s" % (lat, lon)
        )
        return None
    return data[0][1]


class meteoSwissClient:
    def __init__(
        self,
        displayName: str | None = None,
        postcode: int | str | None = None,
        *station: str,
    ) -> None:
        _LOGGER.debug("MS Client INIT")
        self._postCode = postcode
        self._stations = station
        self._name = displayName
        self._allStations: dict[str, Station] | None = None
        self._condition: list[dict[str, str]] | None = None
        self._conditions: dict[str, Any] = {}
        self._precipitation: Any = None
        self._precipitations: dict[str, Any] = {}
        self._forecast: dict[str, Any] | None = None
        _LOGGER.debug(
            "INIT meteoswiss client : name = %s stations = %s postcode = %s"
            % (self._name, self._stations, self._postCode)
        )

    def get_data(self) -> dict[str, Any]:
        self.get_forecast()
        self.get_current_condition()
        return {
            "name": self._name,
            "forecast": self._forecast,
            "condition": self._condition,
            "condition_by_station": self._conditions,
        }

    def get_typed_data(self) -> ClientResult:
        data = self.get_data()
        return ClientResult_from_meteoswiss_data(data)

    def get_24hforecast(self) -> None:
        _LOGGER.debug("Start update 24h forecast data")
        s = requests.Session()
        # Forcing headers to avoid 500 error when downloading file
        s.headers.update(_HEADERS)
        searchUrl = MS_SEARCH_URL.format(self._postCode)
        _LOGGER.debug("Main URL : %s" % searchUrl)
        tmpSearch = s.get(searchUrl, timeout=REQUEST_TIMEOUT)

        soup = BeautifulSoup(tmpSearch.text, features="html.parser")
        widgetHtml = soup.find_all("section", {"id": "weather-widget"})
        jsonUrl = widgetHtml[0].get("data-json-url")
        jsonUrl = str(jsonUrl)
        version = jsonUrl.split("/")[5]
        forecastUrl = MS_24FORECAST_URL.format(version, self._postCode)
        _LOGGER.debug("Data URL : %s" % forecastUrl)
        s.headers.update(
            {
                "referer": MS_24FORECAST_REF,
                "x-requested-with": "XMLHttpRequest",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "dnt": "1",
            }
        )
        jsonData = s.get(forecastUrl, timeout=REQUEST_TIMEOUT)
        jsonData.encoding = "utf8"
        jsonDataTxt = jsonData.text

        jsonObj = json.loads(jsonDataTxt)

        self._forecast24 = jsonObj
        _LOGGER.debug("End of 24 forecast udate")

    def get_forecast(self) -> None:
        s = requests.Session()
        # Forcing headers to avoid 500 error when downloading file
        s.headers.update(_HEADERS)
        # The forecast API answers with XML to clients that prefer XML, and
        # the cache in front of it stores that answer under the bare URL.
        # Ask explicitly for JSON so we never poison that cache ourselves.
        s.headers["Accept"] = "application/json"

        jsonUrl = forecast_url(self._postCode)
        _LOGGER.debug("Start update forecast data with URL %s", jsonUrl)
        jsonData = s.get(jsonUrl, timeout=REQUEST_TIMEOUT)
        jsonData.raise_for_status()
        if _is_json_response(jsonData):
            jsonObj = jsonData.json()
        else:
            # Some requests get XML whatever they ask for.
            _LOGGER.debug(
                "Forecast API answered with %s, reading XML",
                jsonData.headers.get("Content-Type"),
            )
            jsonObj = forecast_from_xml(jsonData.text)

        self._forecast = jsonObj
        _LOGGER.debug("End of forecast update")

    def get_current_condition(self) -> None:
        _LOGGER.debug("Update current condition")
        with requests.get(CURRENT_CONDITION_URL, timeout=REQUEST_TIMEOUT) as response:
            response.raise_for_status()
            response.encoding = "iso_8859_1"
            data = parse_csv(response.text)
        with requests.get(CURRENT_PRECIPITATION_URL, timeout=REQUEST_TIMEOUT) as response:
            response.raise_for_status()
            response.encoding = "iso_8859_1"
            rain_data = parse_csv(response.text)
        condition_list, conditions = merge_current_conditions(
            data, rain_data, self._stations
        )
        self._condition = condition_list
        self._conditions = conditions

    def update(self) -> None:
        self.get_forecast()
        self.get_current_condition()

    def __get_all_stations(self) -> dict[str, Station]:
        _LOGGER.debug("Getting all stations from : %s" % (STATION_URL))
        with requests.get(STATION_URL, timeout=REQUEST_TIMEOUT) as response:
            response.raise_for_status()
            response.encoding = "iso_8859_1"
            return parse_stations(parse_csv(response.text))

    def get_all_stations(
        self,
        station_type: StationType | None = None,
    ) -> dict[str, Station]:
        if self._allStations is None:
            self._allStations = self.__get_all_stations()
        return filter_stations(self._allStations, station_type)

    def get_closest_station(
        self,
        currentLat: float,
        currnetLon: float,
        station_type: StationType | None = None,
    ) -> str | None:
        return closest_station(
            self.get_all_stations(station_type), currentLat, currnetLon
        )

    def get_station_name(self, stationId: str) -> str | None:
        if self._allStations is None:
            self._allStations = self.__get_all_stations()

        try:
            return self._allStations[stationId]["name"]
        except Exception:
            _LOGGER.warning("Unable to find station name for : %s" % (stationId))
            return None

    def getGeoData(
        self, lat: float, lon: float, user_agent: str | None = None
    ) -> dict[str, Any]:
        s = requests.Session()
        s.headers.update(_HEADERS)
        # The Nominatim usage policy forbids faking a browser user agent:
        # identify this library unless the caller identifies itself.
        s.headers.update({"User-Agent": user_agent or NOMINATIM_USER_AGENT})

        uri = nominatim_url(lat, lon)
        _LOGGER.debug("Requesting Nominatim OSM data at URL %s", uri)
        geoData_req = s.get(uri, timeout=REQUEST_TIMEOUT)
        try:
            geoData_req.raise_for_status()
            geoData: dict[str, Any] = geoData_req.json()
            _LOGGER.debug("Got data from OpenStreetMap: %s" % (geoData))
            return geoData
        except Exception:
            _LOGGER.exception("Cannot get Nominatim OSM data: %s", geoData_req.text)
            raise

    def getPostCode(self, lat: float, lon: float) -> str | None:
        geoData = self.getGeoData(lat, lon)
        try:
            postcode: str = geoData["address"]["postcode"]
            return postcode
        except Exception:
            _LOGGER.warning(
                "Unable to get post code for location lat : %s lon : %s" % (lat, lon)
            )
            return None

    def get_wind_bearing(self, val: float | str) -> str:
        lis = {
            "N": [0, 11.25],
            "NNE": [11.25, 33.75],
            "NE": [33.75, 56.25],
            "ENE": [56.25, 78.75],
            "E": [78.75, 101.25],
            "ESE": [101.25, 123.75],
            "SE": [123.75, 146.25],
            "SSE": [146.25, 168.75],
            "S": [168.75, 191.25],
            "SSW": [191.25, 213.75],
            "SW": [213.75, 236.25],
            "WSW": [236.25, 258.75],
            "W": [258.75, 281.25],
            "WNW": [281.25, 303.75],
            "NW": [303.75, 326.25],
            "NNW": [326.25, 348.75],
        }

        for it in lis:
            if lis[it][0] <= float(val) <= lis[it][1]:
                return it
        return "N"
