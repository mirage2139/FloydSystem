"""Offline-only redacted capture format exercises original visible labels."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from floyd_next.legacy_capture import import_capture

T=1_800_000_000


def item(mode, route):
    return '<div class="masstransit-transport-list-view__type-transport _highlighted _type_'+mode+'">'+route+'</div>'


def saved(*parts):
    return ('<!doctype html><html><head><title>Fixture</title></head><body>'
            '<h1 class="card-title-view__title">Тест · 2</h1>' + "".join(parts) + '</body></html>')


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"capture.html"
        self.meta={"authorized": True, "source":"Synthetic authorized layout",
                   "attribution":"Fixture", "stop_name":"Тест · 2", "stop_id":"exact-2","captured_at":T-10}

    def parse(self, html, **kwargs):
        raw=html.encode()
        self.path.write_bytes(raw)
        meta={**self.meta, "sha256":hashlib.sha256(raw).hexdigest(), **kwargs}
        return import_capture(self.path,meta,T)

    def test_preserves_grouping_alphanumeric_and_old_nearest_without_inventing_eta(self):
        html=saved(item("bus","40"),item("minibus","40А"),item("trolleybus","40"),item("tramway","5"),
                   item("bus","40"),'<span class="masstransit-vehicle-snippet-view__main-text">40А</span>'
                   '<span class="masstransit-prognoses-view__title-text">12 мин</span>')
        with patch("urllib.request.urlopen",side_effect=AssertionError("network")):
            got=self.parse(html)
        self.assertEqual(got["route_groups"], {"bus":["40","40А"],"trolleybus":["40"],"tram":["5"]})
        self.assertEqual(got["nearest_archived_label"], {"route_label":"40А","time_label":"12 мин","mode":"bus"})
        self.assertEqual((got["status"],got["arrivals"],got["announcements"]), ("archive_only",[],[]))
        self.assertEqual(got["captured_at"],T-10)

    def test_route_numbers_can_repeat_across_transport_types(self):
        got=self.parse(saved(item("bus","5"),item("tramway","5"),
             '<span class="masstransit-vehicle-snippet-view__main-text">5</span>'
             '<span class="masstransit-prognoses-view__title-text">прибывает</span>'))
        self.assertEqual(got["nearest_archived_label"]["mode"],"unknown")

    def test_unrelated_or_hidden_content_does_not_create_service(self):
        html=saved(item("tramway","5"),
                   '<script>'+item("bus","666")+'</script>',
                   '<div hidden>'+item("bus","999")+'</div>',
                   '<div aria-hidden="true">'+item("bus","888")+'</div>')
        self.assertEqual(self.parse(html)["route_groups"],{"tram":["5"]})

    def test_wrong_bytes_wrong_station_or_unapproved_capture_rejected(self):
        s=saved(item("bus","5"))
        with self.assertRaises(ValueError):
            self.parse(s,sha256="0"*64)
        self.meta["stop_name"]="Wrong"
        with self.assertRaises(ValueError):
            self.parse(s)
        self.meta["stop_name"]="Тест · 2"
        self.meta["authorized"]=False
        with self.assertRaises(ValueError):
            self.parse(s)

    def test_missing_forecast_or_multiple_nearest_records_never_inferred(self):
        single='<span class="masstransit-vehicle-snippet-view__main-text">5</span>'
        self.assertIsNone(self.parse(saved(item("bus","5"),single))["nearest_archived_label"])
        times='<span class="masstransit-prognoses-view__title-text">5 мин</span>'
        self.assertIsNone(self.parse(saved(item("bus","5"),single,single,times))["nearest_archived_label"])

    def test_truncated_or_empty_catalog_not_loaded_as_active_observations(self):
        with self.assertRaises(ValueError):
            self.parse(saved(item("bus","1"))[:-8])
        with self.assertRaises(ValueError):
            self.parse(saved())
        self.assertEqual(self.parse(saved(),empty_catalog_confirmed=True)["route_groups"],{})
