"""
Measure the dashboard queries with and without the database indexes.

    python manage.py dashboard_benchmark              # last 30 days, best of 3 runs
    python manage.py dashboard_benchmark --days 90 --repeat 5 --explain

It temporarily drops the indexes added in models.py, times every dashboard metric,
puts the indexes back (even if something fails), times again and prints a comparison.
"""
import statistics
import time as clock
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import connection
from django.utils import timezone

from movies import dashboard
from movies.models import Booking, Payment, Show

MODELS = (Booking, Show, Payment)


def _indexes():
    return [(m, i) for m in MODELS for i in m._meta.indexes]


def _drop():
    with connection.schema_editor() as editor:
        for model, index in _indexes():
            editor.remove_index(model, index)


def _create():
    with connection.schema_editor() as editor:
        for model, index in _indexes():
            editor.add_index(model, index)
    analyze()


def analyze():
    """Refresh the statistics the database uses to choose a query plan (SQLite/PostgreSQL)."""
    if connection.vendor in ("sqlite", "postgresql"):
        with connection.cursor() as cur:
            cur.execute("ANALYZE")


def _time(fn, params, repeat):
    runs = []
    for _ in range(repeat):
        t = clock.perf_counter()
        fn(params)
        runs.append((clock.perf_counter() - t) * 1000)
    return min(runs), statistics.median(runs)


class Command(BaseCommand):
    help = "Time the dashboard with and without indexes."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)
        parser.add_argument("--repeat", type=int, default=3)
        parser.add_argument("--explain", action="store_true", help="print the query plan of the busiest query")

    def handle(self, *args, **o):
        end = timezone.localdate()
        start = end - timedelta(days=o["days"] - 1)
        params = dashboard.Params({"start": f"{start:%Y-%m-%d}", "end": f"{end:%Y-%m-%d}"})
        names = list(dashboard.METRICS)
        total = Booking.objects.count()
        self.stdout.write(f"{total:,} bookings in the database. Range: {start} to {end} ({o['days']} days).\n")

        results = {}
        try:
            _drop()
            self.stdout.write("Measuring WITHOUT indexes...")
            results["without"] = {n: _time(dashboard.METRICS[n], params, o["repeat"]) for n in names}
            if o["explain"]:
                self._explain(params, "without indexes")
        finally:
            _create()  # always put the indexes back
        self.stdout.write("Measuring WITH indexes...")
        results["with"] = {n: _time(dashboard.METRICS[n], params, o["repeat"]) for n in names}
        if o["explain"]:
            self._explain(params, "with indexes")

        self.stdout.write(f"\n{'metric':<18}{'without (ms)':>14}{'with (ms)':>12}{'faster':>10}")
        tot_a = tot_b = 0
        for n in names:
            a, b = results["without"][n][0], results["with"][n][0]
            tot_a, tot_b = tot_a + a, tot_b + b
            self.stdout.write(f"{n:<18}{a:>14.1f}{b:>12.1f}{a / b if b else 0:>9.1f}x")
        self.stdout.write(f"{'WHOLE DASHBOARD':<18}{tot_a:>14.1f}{tot_b:>12.1f}{tot_a / tot_b if tot_b else 0:>9.1f}x")
        self.stdout.write("(best of %d runs each; indexes restored)" % o["repeat"])

    def _explain(self, params, title):
        qs = Booking.objects.filter(
            booked_at__gte=params.start_dt, booked_at__lt=params.end_dt, status="confirmed"
        ).values("show__movie__title")
        self.stdout.write(f"\nQuery plan, bookings in range ({title}):")
        self.stdout.write(qs.explain())