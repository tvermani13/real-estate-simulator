import tempfile
import unittest
from datetime import date
from pathlib import Path
from zipfile import ZipFile

from app.services.rail_schedule import scheduled_service


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rail.zip"
        self.day = date(2026, 12, 15)

    def feed(self, station="Stamford"):
        with ZipFile(self.path, "w") as z:
            z.writestr("calendar.txt", "service_id,start_date,end_date,tuesday\nbase,20261201,20261231,1\n")
            z.writestr("calendar_dates.txt", "service_id,date,exception_type\nbase,20261215,2\nextra,20261215,1\n")
            z.writestr("stops.txt", f"stop_id,stop_name,location_type\n1,Example,0\n124,{station},0\n"
                       "131,South Norwalk,0\n138,Fairfield,0\n145,Milford,0\n")
            z.writestr("routes.txt", "route_id,route_type\nrail,2\nbus,3\n")
            z.writestr("trips.txt", "trip_id,route_id,service_id\nregular,rail,base\nadded,rail,extra\n"
                       "noexit,rail,extra\nreverse,rail,extra\ncoach,bus,extra\n")
            z.writestr("stop_times.txt", "trip_id,stop_id,stop_sequence,pickup_type,drop_off_type\n"
                       "regular,131,1,0,0\nregular,1,2,0,0\nadded,1,3,0,0\nadded,124,2,0,0\n"
                       "added,138,1,1,0\nreverse,1,1,0,0\nreverse,145,2,0,0\n"
                       "noexit,145,1,0,0\nnoexit,1,2,0,1\ncoach,145,1,0,0\ncoach,1,2,0,0\n")

    def test_service_exceptions_train_direction_and_boarding_limits(self):
        self.feed()
        rows = scheduled_service(self.path, self.day)
        self.assertEqual([r.scheduled_direct_trips for r in rows], [1, 0, 0, 0])
        self.assertIn(rows[0].feed_sha256, rows[0].station.service_evidence)
        self.assertTrue(all(r.station.service_evidence is None for r in rows[1:]))
        self.assertTrue(all(r.station.entrance is None for r in rows))
        ordinary = scheduled_service(self.path, date(2026, 12, 22))
        self.assertEqual([r.scheduled_direct_trips for r in ordinary], [0, 1, 0, 0])

    def test_no_silent_fallback_for_stale_calendar_or_reassigned_stop(self):
        self.feed()
        with self.assertRaises(ValueError):
            scheduled_service(self.path, date(2030, 1, 1))
        self.feed("Different station")
        with self.assertRaises(ValueError):
            scheduled_service(self.path, self.day)
