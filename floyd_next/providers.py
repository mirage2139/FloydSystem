"""Explicit operator adapters; coverage is evidence, not a discovery scan."""
from __future__ import annotations

# Only code-reviewed, documented, permitted live sources belong here.
# Provider choice never falls back to another region or simulated records.
def fetch_configured(config: dict, now: int) -> dict:
    if isinstance(config, dict) and config.get("provider") == "foli":
        from .provider import fetch_snapshot
        return fetch_snapshot(config, now)
    if isinstance(config, dict) and isinstance(config.get("provider"), str) and config["provider"].startswith("gtfsrt:"):
        from .operator_gtfs import fetch_snapshot
        return fetch_snapshot(config, now)
    if isinstance(config, dict) and isinstance(config.get("provider"), str) and config["provider"].startswith("gtfsschedule:"):
        from .gtfs_schedule import fetch_snapshot
        return fetch_snapshot(config, now)
    raise ValueError("provider not enabled; see verified coverage")

def coverage(country: str | None = None) -> list[dict]:
    rows = [
        {"country":"FI","region":"Turku region","provider":"foli",
         "status":"verified_live","scope":"Föli service area",
         "documentation":"https://data.foli.fi/doc/siri/v0/sm-en"},
        {"country":"RU","region":"Россия","provider":None,
         "status":"not_verified","scope":"nationwide real-time coverage not verified",
         "documentation":"https://mintrans.gov.ru/press-center/news/11142"},
        {"country":"RU","region":"Санкт-Петербург","provider":None,
         "status":"not_verified","scope":"API catalog lead; ETA access and display terms not confirmed",
         "documentation":"https://api.petersburg.ru/"},
        {"country":"RU","region":"Москва","provider":None,
         "status":"not_verified","scope":"official data portal; public ETA feed not established",
         "documentation":"https://data.mos.ru/"},
        {"country":"RU","region":"Казань","provider":None,
         "status":"not_verified","scope":"open transport datasets; live ETA feed not established",
         "documentation":"https://data.kzn.ru/catalog/3"},
        {"country":"RU","region":"Самара","provider":None,
         "status":"not_verified","scope":"historical API reference; current access not established",
         "documentation":"https://tosamara.ru/api/"},
        {"country":"RU","region":"Великий Новгород / Новгородская область","provider":None,
         "status":"not_verified","scope":"regional platform; independent passenger ETA access not established",
         "documentation":"https://mintrans.gov.ru/press-center/news/11142"},
    ]
    return [dict(row) for row in rows if country is None or row["country"] == country.upper()]
