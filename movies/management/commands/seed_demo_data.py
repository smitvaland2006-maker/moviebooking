"""
Fill the database with realistic demo data so the dashboard (and the 100,000-booking
requirement) can be shown and measured.

    python manage.py seed_demo_data                  # 100,000 bookings
    python manage.py seed_demo_data --bookings 5000  # smaller
    python manage.py seed_demo_data --clear-only     # remove the demo data again

Everything it creates is prefixed (demo_user_, "Demo: " movies, "Demo Cinema " theaters),
so it never touches your real data, and running it twice starts from a clean slate.
"""
import random
import time as clock
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone

from movies.models import BookedSeat, Booking, City, Movie, Payment, Show, Theater

USER_PREFIX = "demo_user_"
MOVIE_PREFIX = "Demo: "
THEATER_PREFIX = "Demo Cinema "
CITY_NAME = "Demo City"
SEATS = [f"{r}{c}" for r in "ABCDEFGH" for c in range(1, 11)]
SHOW_TIMES = [time(10, 0), time(13, 30), time(16, 45), time(19, 30), time(22, 15)]
SHOW_TIME_WEIGHTS = [1, 2, 3, 5, 4]
# local hour a customer clicks "book": quiet at night, busy in the evening
BOOK_HOURS = list(range(24))
BOOK_HOUR_WEIGHTS = [1, 1, 0.5, 0.5, 0.5, 1, 2, 3, 4, 5, 5, 6, 7, 6, 6, 6, 7, 8, 10, 12, 12, 9, 5, 2]
TITLES = ["Midnight Express", "The Last Monsoon", "Code Red", "Laugh Riot", "Sunrise Boulevard",
          "Iron Harbour", "Paper Kites", "The Long Goodbye", "Neon Nights", "Desert Rose",
          "Skyline", "Silent Rivers", "Thunder Road", "Golden Hour"]


@contextmanager
def real_timestamps(*model_fields):
    """Let us write our own booked_at / created_at instead of 'now'."""
    saved = []
    for field in model_fields:
        saved.append((field, field.auto_now, field.auto_now_add))
        field.auto_now = field.auto_now_add = False
    try:
        yield
    finally:
        for field, a, b in saved:
            field.auto_now, field.auto_now_add = a, b


def clear_demo_data():
    """Delete only demo rows. _raw_delete skips per-row Python work, so 100k rows go fast."""
    users = User.objects.filter(username__startswith=USER_PREFIX)
    bookings = Booking.objects.filter(user__in=users.values("id"))
    BookedSeat.objects.filter(booking__in=bookings.values("id"))._raw_delete("default")
    Payment.objects.filter(booking__in=bookings.values("id"))._raw_delete("default")
    bookings._raw_delete("default")
    users._raw_delete("default")
    demo_movies = Movie.objects.filter(title__startswith=MOVIE_PREFIX)
    Show.objects.filter(movie__in=demo_movies.values("id"))._raw_delete("default")
    demo_movies.delete()
    Theater.objects.filter(name__startswith=THEATER_PREFIX).delete()
    City.objects.filter(name=CITY_NAME).delete()


class Command(BaseCommand):
    help = "Create (or remove) demo users, shows, bookings and payments for the dashboard."

    def add_arguments(self, parser):
        parser.add_argument("--bookings", type=int, default=100_000)
        parser.add_argument("--users", type=int, default=0, help="default: 1 per 12 bookings")
        parser.add_argument("--seed", type=int, default=2026, help="same seed = same data")
        parser.add_argument("--clear-only", action="store_true")

    def handle(self, *args, **o):
        t0 = clock.time()
        if o["clear_only"]:
            with transaction.atomic():
                clear_demo_data()
            self.stdout.write(self.style.SUCCESS("Demo data removed."))
            return

        n = max(o["bookings"], 10)
        rng = random.Random(o["seed"])
        with transaction.atomic():
            self.stdout.write("Clearing old demo data...")
            clear_demo_data()
            now = timezone.now()
            today = timezone.localdate()

            n_users = o["users"] or max(n // 12, 5)
            users = self._users(n_users, now, rng)
            theaters = self._theaters()
            movies = self._movies(today)
            shows = self._shows(n, theaters, movies, today, rng)
            self._bookings(n, users, shows, now, rng)

        if connection.vendor in ("sqlite", "postgresql"):  # fresh statistics -> good query plans
            with connection.cursor() as cur:
                cur.execute("ANALYZE")

        self.stdout.write(self.style.SUCCESS(
            f"Done in {clock.time() - t0:.1f}s: {n} bookings, {len(users)} users, "
            f"{len(shows)} shows, {len(theaters)} theaters, {len(movies)} movies."
        ))
        self.stdout.write("Open /movies/dashboard/ as a staff user. Remove with: "
                          "python manage.py seed_demo_data --clear-only")

    # ----------------------------------------------------------------- helpers
    def _users(self, count, now, rng):
        self.stdout.write(f"Creating {count} users...")
        rows = []
        for i in range(count):
            joined = now - timedelta(days=int(365 * rng.random() ** 1.6), minutes=rng.randint(0, 1439))
            rows.append(User(username=f"{USER_PREFIX}{i}", password="!", date_joined=joined,
                             email=f"{USER_PREFIX}{i}@example.com"))
        User.objects.bulk_create(rows, batch_size=5000)
        return list(User.objects.filter(username__startswith=USER_PREFIX).values_list("id", flat=True))

    def _theaters(self):
        city = City.objects.create(name=CITY_NAME)
        names = ["Galaxy", "Royal", "Plaza", "Metro", "Star", "Orbit", "Regal", "Grand", "Apex", "Palace", "Lumen", "Zenith"]
        return Theater.objects.bulk_create([Theater(name=f"{THEATER_PREFIX}{x}", city=city) for x in names])

    def _movies(self, today):
        movies = []
        for i, title in enumerate(TITLES):
            movies.append(Movie(title=f"{MOVIE_PREFIX}{title}", description="Demo movie for the dashboard.",
                                release_date=today - timedelta(days=400 - i * 25), duration_minutes=100 + i * 5,
                                ticket_price=Decimal(str(150 + (i % 5) * 50))))
        return Movie.objects.bulk_create(movies)

    def _shows(self, n, theaters, movies, today, rng):
        count = max(int(n * 0.055), 20)
        self.stdout.write(f"Creating {count} shows...")
        rows = []
        for _ in range(count):
            day = today + timedelta(days=rng.randint(-365, 14))
            rows.append(Show(movie=rng.choice(movies), theater=rng.choice(theaters),
                             screen=f"Screen {rng.randint(1, 3)}", show_date=day,
                             show_time=rng.choices(SHOW_TIMES, SHOW_TIME_WEIGHTS)[0]))
        Show.objects.bulk_create(rows, batch_size=5000)
        return list(Show.objects.filter(movie__title__startswith=MOVIE_PREFIX).select_related("movie"))

    def _bookings(self, n, users, shows, now, rng):
        self.stdout.write(f"Creating {n} bookings, seats and payments...")
        free = {}  # show id -> seats not yet sold (shuffled once)
        for s in shows:
            seats = SEATS[:]
            rng.shuffle(seats)
            free[s.pk] = seats

        bookings, plans = [], []  # plans[i] = (kind, seats, amount, show)
        for _ in range(n):
            r = rng.random()
            kind = "confirmed" if r < 0.86 else "cancelled" if r < 0.92 else "abandoned"
            k = rng.choices([1, 2, 3, 4, 5, 6], [18, 38, 20, 14, 6, 4])[0]
            show = rng.choice(shows)
            if kind == "confirmed":
                for _try in range(6):  # a full show is skipped, like in real life
                    if len(free[show.pk]) >= k:
                        break
                    show = rng.choice(shows)
                else:
                    kind = "abandoned"
            seats = [free[show.pk].pop() for _ in range(k)] if kind == "confirmed" else []

            show_dt = timezone.make_aware(datetime.combine(show.show_date, show.show_time))
            day_offset = rng.choices([0, 1, 2, 3, 5], [30, 28, 20, 14, 8])[0]
            booked_day = show.show_date - timedelta(days=day_offset)
            hour = rng.choices(BOOK_HOURS, BOOK_HOUR_WEIGHTS)[0]
            booked = timezone.make_aware(datetime.combine(booked_day, time(hour, rng.randint(0, 59), rng.randint(0, 59))))
            if booked > now:  # nothing is booked in the future
                booked = now - timedelta(minutes=rng.randint(60, 14 * 1440))
            amount = (show.movie.ticket_price * k).quantize(Decimal("0.01"))
            status = "confirmed" if kind == "confirmed" else "cancelled"
            bookings.append(Booking(user_id=rng.choice(users), show=show, status=status, total_amount=amount,
                                    is_watched=kind == "confirmed" and show_dt < now, booked_at=booked))
            plans.append((kind, seats, amount, show, booked, rng))

        seat_rows, pay_rows = [], []
        fields = (Booking._meta.get_field("booked_at"), Payment._meta.get_field("created_at"),
                  Payment._meta.get_field("updated_at"))
        with real_timestamps(*fields):
            Booking.objects.bulk_create(bookings, batch_size=5000)
            assert all(b.pk for b in bookings), "database did not return booking ids"
            for i, (b, (kind, seats, amount, show, booked, _r)) in enumerate(zip(bookings, plans)):
                for label in seats:
                    seat_rows.append(BookedSeat(booking=b, show=show, seat_label=label))
                if kind == "confirmed":
                    status = "paid"
                elif kind == "cancelled":
                    status = "refunded"
                else:
                    status = rng.choice(["failed", "cancelled", "created"])
                if kind == "abandoned" and status == "created":
                    continue  # never reached the payment screen
                paid_time = booked + timedelta(seconds=rng.randint(20, 150))
                pay_rows.append(Payment(booking=b, razorpay_order_id=f"order_demo_{b.pk}",
                                        razorpay_payment_id=f"pay_demo_{b.pk}" if status in ("paid", "refunded") else "",
                                        amount=amount, status=status, created_at=booked, updated_at=paid_time))
            BookedSeat.objects.bulk_create(seat_rows, batch_size=5000)
            Payment.objects.bulk_create(pay_rows, batch_size=5000)