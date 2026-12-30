import csv
import io
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .models import BookedSeat, Booking, City, Movie, Payment, Show, Theater


def make_world():
    city = City.objects.create(name="Pune")
    t1 = Theater.objects.create(name="Alpha", city=city)
    t2 = Theater.objects.create(name="Beta", city=city)
    m1 = Movie.objects.create(title="Film One", release_date=timezone.localdate(), ticket_price=Decimal("100"))
    m2 = Movie.objects.create(title="=EVIL()", release_date=timezone.localdate(), ticket_price=Decimal("200"))
    return t1, t2, m1, m2


def add_booking(user, show, seats, status="confirmed", pay="paid", when=None):
    amount = show.movie.ticket_price * len(seats)
    b = Booking.objects.create(user=user, show=show, status=status, total_amount=amount)
    if when:
        Booking.objects.filter(pk=b.pk).update(booked_at=when)
    if status == "confirmed":
        for s in seats:
            BookedSeat.objects.create(booking=b, show=show, seat_label=s)
    if pay:
        p = Payment.objects.create(booking=b, razorpay_order_id=f"o{b.pk}", razorpay_payment_id=f"p{b.pk}",
                                   amount=amount, status=pay)
        if when:
            Payment.objects.filter(pk=p.pk).update(created_at=when)
    return b


class DashboardAccess(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("cust", password="x")
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)

    def test_anonymous_goes_to_login(self):
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])

    def test_normal_user_gets_403_everywhere(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 403)
        self.assertEqual(self.client.get(reverse("dashboard_export")).status_code, 403)

    def test_staff_sees_dashboard_even_when_empty(self):
        self.client.force_login(self.staff)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Admin dashboard")

    def test_bad_parameters_do_not_crash(self):
        self.client.force_login(self.staff)
        r = self.client.get(reverse("dashboard"), {"start": "nonsense", "end": "2026-99-99", "group": "hack"})
        self.assertEqual(r.status_code, 200)
        r = self.client.get(reverse("dashboard"), {"start": "2030-01-01", "end": "2020-01-01"})  # reversed
        self.assertEqual(r.status_code, 200)


class DashboardNumbers(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        self.u1 = User.objects.create_user("u1", password="x")
        self.u2 = User.objects.create_user("u2", password="x")
        t1, t2, m1, m2 = make_world()
        today = timezone.localdate()
        yesterday = today - timedelta(days=1)
        self.s1 = Show.objects.create(movie=m1, theater=t1, show_date=yesterday, show_time=time(19, 0))
        self.s2 = Show.objects.create(movie=m2, theater=t2, show_date=yesterday, show_time=time(10, 0))
        noon = timezone.make_aware(datetime.combine(yesterday, time(20, 15)))
        add_booking(self.u1, self.s1, ["A1", "A2"], when=noon)                       # paid 200
        add_booking(self.u2, self.s1, ["A3"], when=noon)                             # paid 100
        add_booking(self.u1, self.s2, ["B1", "B2"], when=noon)                       # paid 400
        add_booking(self.u2, self.s2, [], status="cancelled", pay="refunded", when=noon)  # refunded 0 seats
        add_booking(self.u2, self.s2, [], status="cancelled", pay="failed", when=noon)
        self.p = dashboard_params(yesterday, today)

    def test_numbers(self):
        from . import dashboard as d
        bc = d.booking_counts(self.p)
        self.assertEqual((bc["total"], bc["confirmed"], bc["cancelled"]), (5, 3, 2))
        ps = d.payment_stats(self.p)
        self.assertEqual(ps["revenue"], Decimal("700"))
        self.assertEqual(ps["paid"], 3)
        self.assertEqual(ps["refunded"], 1)
        self.assertEqual(ps["failed"], 1)

    def test_occupancy_is_seats_sold_over_seats_available(self):
        from . import dashboard as d
        occ = d.occupancy(self.p)
        rows = {r["theater"]: r for r in occ["rows"]}
        self.assertEqual(rows["Alpha"]["seats"], 3)
        self.assertEqual(rows["Alpha"]["occupancy"], round(100 * 3 / 80, 1))
        self.assertEqual(rows["Beta"]["occupancy"], round(100 * 2 / 80, 1))
        self.assertEqual(occ["overall"], round(100 * 5 / 160, 1))

    def test_top_movies_and_theaters(self):
        from . import dashboard as d
        movies = d.top_movies(self.p)
        self.assertEqual(movies[0]["show__movie__title"], "Film One")
        self.assertEqual(movies[0]["bookings"], 2)
        self.assertEqual(d.top_theaters(self.p)[0]["show__theater__name"], "Beta")  # 400 > 300

    def test_peak_hour_and_series_fill_empty_days(self):
        from . import dashboard as d
        hours = d.peak_hours(self.p)
        self.assertEqual(hours["booked"][20], 3)
        self.assertEqual(hours["peak_label"], "8 PM - 9 PM")
        series = d.revenue_series(dashboard_params(timezone.localdate() - timedelta(days=6), timezone.localdate()))
        self.assertEqual(len(series["labels"]), 7)
        self.assertEqual(sum(float(x) for x in series["revenue"]), 700.0)

    def test_user_growth_is_cumulative(self):
        from . import dashboard as d
        g = d.user_growth(self.p)
        self.assertEqual(g["total"][-1], User.objects.count())

    def test_grouping_auto_and_forced(self):
        today = timezone.localdate()
        self.assertEqual(dashboard_params(today - timedelta(days=29), today).group, "day")
        self.assertEqual(dashboard_params(today - timedelta(days=120), today).group, "week")
        self.assertEqual(dashboard_params(today - timedelta(days=600), today).group, "month")
        for g in ("day", "week", "month", "year"):
            self.client.force_login(self.staff)
            self.assertEqual(self.client.get(reverse("dashboard"), {"group": g}).status_code, 200)

    def test_page_shows_revenue_in_indian_format(self):
        self.client.force_login(self.staff)
        r = self.client.get(reverse("dashboard"), {"start": str(timezone.localdate() - timedelta(days=3)),
                                                   "end": str(timezone.localdate())})
        self.assertContains(r, "₹700")

    def test_inr_grouping(self):
        from .dashboard import inr
        self.assertEqual(inr(12345678.4), "₹1,23,45,678")
        self.assertEqual(inr(999), "₹999")
        self.assertEqual(inr(0), "₹0")

    def test_query_count_is_small_and_constant(self):
        self.client.force_login(self.staff)
        with self.assertNumQueries(self._count()):
            self.client.get(reverse("dashboard"))

    def _count(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            self.client.get(reverse("dashboard"))
        n = len(ctx)
        self.assertLessEqual(n, 30)  # no per-booking queries
        return n

    def test_csv_exports(self):
        self.client.force_login(self.staff)
        q = {"start": str(timezone.localdate() - timedelta(days=3)), "end": str(timezone.localdate())}
        for report in ("bookings", "revenue", "trends", "movies", "theaters", "users"):
            r = self.client.get(reverse("dashboard_export"), {"report": report, **q})
            self.assertEqual(r.status_code, 200, report)
            self.assertIn("text/csv", r["Content-Type"])
            self.assertIn("attachment", r["Content-Disposition"])
        r = self.client.get(reverse("dashboard_export"), {"report": "bookings", **q})
        rows = list(csv.reader(io.StringIO(csv_text(r))))
        self.assertEqual(rows[0][0], "booking_id")
        self.assertEqual(len(rows), 1 + 5)
        self.assertEqual(self.client.get(reverse("dashboard_export"), {"report": "nope"}).status_code, 404)

    def test_csv_blocks_formula_injection(self):
        self.client.force_login(self.staff)
        q = {"start": str(timezone.localdate() - timedelta(days=3)), "end": str(timezone.localdate())}
        r = self.client.get(reverse("dashboard_export"), {"report": "movies", **q})
        text = csv_text(r)
        self.assertIn("'=EVIL()", text)
        self.assertNotIn(",=EVIL()", text)
        self.assertNotIn("\n=EVIL()", text)


def csv_text(response):
    """Read a streamed CSV response as text."""
    chunks = getattr(response, "streaming_content")
    return b"".join(chunks).decode("utf-8-sig")


def dashboard_params(start, end):
    from .dashboard import Params
    return Params({"start": str(start), "end": str(end)})


class CancelConfirmedBooking(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("cust", password="x")
        self.other = User.objects.create_user("other", password="x")
        t1, _t2, m1, _m2 = make_world()
        self.far = Show.objects.create(movie=m1, theater=t1, show_date=timezone.localdate() + timedelta(days=3), show_time=time(18, 0))
        self.booking = add_booking(self.user, self.far, ["C1", "C2"])
        self.client.force_login(self.user)
        self.url = reverse("cancel_booking", args=[self.booking.pk])

    def test_cancel_refunds_and_frees_seats(self):
        with mock.patch("movies.views._razorpay_client") as client:
            client.return_value.payment.refund.return_value = {"id": "rfnd_9", "status": "processed"}
            r = self.client.post(self.url)
        self.assertEqual(r.status_code, 302)
        client.return_value.payment.refund.assert_called_once()
        self.booking.refresh_from_db()  # type: ignore
        payment = Payment.objects.get(booking_id=self.booking.pk)
        self.assertEqual(self.booking.status, "cancelled")
        self.assertEqual(payment.status, "refunded")
        self.assertEqual(payment.razorpay_refund_id, "rfnd_9")
        self.assertEqual(BookedSeat.objects.filter(show=self.far).count(), 0)

    def test_gateway_down_marks_refund_pending_but_still_cancels(self):
        with mock.patch("movies.views._razorpay_client") as client:
            client.return_value.payment.refund.side_effect = RuntimeError("gateway down")
            self.client.post(self.url)
        self.booking.refresh_from_db()  # type: ignore
        payment = Payment.objects.get(booking_id=self.booking.pk)
        self.assertEqual(self.booking.status, "cancelled")
        self.assertEqual(payment.status, "refund_pending")
        self.assertIn("gateway down", payment.refund_error)

    def test_double_click_refunds_once(self):
        with mock.patch("movies.views._razorpay_client") as client:
            client.return_value.payment.refund.return_value = {"id": "rfnd_1", "status": "processed"}
            self.client.post(self.url)
            self.client.post(self.url)
        self.assertEqual(client.return_value.payment.refund.call_count, 1)

    def test_too_late_to_cancel(self):
        soon = Show.objects.create(movie=self.far.movie, theater=self.far.theater,
                                   show_date=timezone.localdate(), show_time=(timezone.localtime() + timedelta(minutes=30)).time())
        late = add_booking(self.user, soon, ["D1"])
        with mock.patch("movies.views._razorpay_client") as client:
            self.client.post(reverse("cancel_booking", args=[late.pk]))
        client.return_value.payment.refund.assert_not_called()
        late.refresh_from_db()  # type: ignore
        self.assertEqual(late.status, "confirmed")

    def test_cannot_cancel_someone_elses_booking(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(self.url).status_code, 404)

    def test_my_bookings_shows_cancel_button(self):
        r = self.client.get(reverse("my_bookings"))
        self.assertContains(r, "Cancel &amp; refund")


class SeedAndBenchmark(TransactionTestCase):
    def test_seed_is_valid_idempotent_and_removable(self):
        out = io.StringIO()
        call_command("seed_demo_data", bookings=400, seed=1, stdout=out)
        n = Booking.objects.count()
        self.assertEqual(n, 400)
        # a seat is never sold twice
        seats = BookedSeat.objects.values_list("show_id", "seat_label")
        self.assertEqual(len(set(seats)), len(list(seats)))
        # every seat row belongs to a confirmed booking
        self.assertFalse(BookedSeat.objects.exclude(booking__status="confirmed").exists())
        self.assertTrue(Payment.objects.filter(status="paid").exists())
        call_command("seed_demo_data", bookings=400, seed=1, stdout=out)  # twice -> same, not doubled
        self.assertEqual(Booking.objects.count(), 400)
        call_command("seed_demo_data", clear_only=True, stdout=out)
        self.assertEqual(Booking.objects.count(), 0)
        self.assertEqual(User.objects.filter(username__startswith="demo_user_").count(), 0)

    def test_dashboard_works_on_seeded_data(self):
        call_command("seed_demo_data", bookings=600, seed=2, stdout=io.StringIO())
        staff = User.objects.create_user("boss", password="x", is_staff=True)
        self.client.force_login(staff)
        r = self.client.get(reverse("dashboard"), {"start": str(timezone.localdate() - timedelta(days=364)),
                                                   "end": str(timezone.localdate())})
        self.assertEqual(r.status_code, 200)

    def test_benchmark_restores_indexes(self):
        from django.db import connection
        call_command("seed_demo_data", bookings=200, seed=3, stdout=io.StringIO())
        call_command("dashboard_benchmark", repeat=1, stdout=io.StringIO())
        with connection.cursor() as cur:
            names = set(connection.introspection.get_constraints(cur, "movies_booking")) # type: ignore
        self.assertIn("booking_booked_at_idx", names)
        self.assertIn("booking_status_booked_idx", names)