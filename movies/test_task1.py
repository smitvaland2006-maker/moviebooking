from datetime import date, time, timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .models import (
    Booking, City, Genre, Language, Movie, RecentlyViewed, Review, Show, Theater,
)
from .views import _recommended_movies


class DiscoveryTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.action, self.drama = Genre.objects.create(name="Action"), Genre.objects.create(name="Drama")
        self.hindi, self.english = Language.objects.create(name="Hindi"), Language.objects.create(name="English")
        self.ahd, self.mum = City.objects.create(name="Ahmedabad"), City.objects.create(name="Mumbai")
        self.t_ahd = Theater.objects.create(name="Mango", city=self.ahd)
        self.t_mum = Theater.objects.create(name="Sea Cinema", city=self.mum)
        self.user = User.objects.create_user("u", password="x")
        self.other = User.objects.create_user("o", password="x")

    def movie(self, title, genres=(), langs=(), price=200, release=None):
        m = Movie.objects.create(
            title=title, ticket_price=price,
            release_date=release or (self.today - timedelta(days=10)),
        )
        m.genres.set(genres); m.languages.set(langs)
        return m

    def show(self, movie, theater, t=time(12, 0), days=2):
        return Show.objects.create(
            movie=movie, theater=theater, show_date=self.today + timedelta(days=days), show_time=t
        )

    def titles(self, **params):
        r = self.client.get(reverse("movie_list"), params)
        self.assertEqual(r.status_code, 200)
        return [m.title for m in r.context["page_obj"]]

    # ---- filters ----
    def test_search_genre_language(self):
        self.movie("Alpha Fight", [self.action], [self.hindi])
        self.movie("Beta Tears", [self.drama], [self.english])
        self.assertEqual(self.titles(q="alpha"), ["Alpha Fight"])
        self.assertEqual(self.titles(genre=self.drama.pk), ["Beta Tears"])
        self.assertEqual(self.titles(language=self.hindi.pk), ["Alpha Fight"])

    def test_city_theater_and_timing_must_match_same_show(self):
        m = self.movie("Split")
        self.show(m, self.t_ahd, time(10, 0))     # Ahmedabad: morning
        self.show(m, self.t_mum, time(19, 0))     # Mumbai: evening
        self.assertEqual(self.titles(city=self.ahd.pk), ["Split"])
        self.assertEqual(self.titles(theater=self.t_mum.pk), ["Split"])
        self.assertEqual(self.titles(city=self.ahd.pk, timing="morning"), ["Split"])
        self.assertEqual(self.titles(city=self.ahd.pk, timing="evening"), [])  # evening show is in Mumbai
        self.assertEqual(self.titles(city=self.mum.pk, timing="evening"), ["Split"])

    def test_timing_buckets_and_past_shows_ignored(self):
        m = self.movie("Late")
        self.show(m, self.t_ahd, time(23, 30))
        old = self.movie("Old")
        Show.objects.create(movie=old, theater=self.t_ahd, show_date=self.today - timedelta(days=1), show_time=time(10, 0))
        self.assertEqual(self.titles(timing="night"), ["Late"])
        self.assertEqual(self.titles(timing="morning"), [])

    def test_min_rating_and_release_range(self):
        good, bad = self.movie("Good", release=date(2026, 1, 10)), self.movie("Bad", release=date(2026, 6, 10))
        Review.objects.create(movie=good, user=self.user, rating=5)
        Review.objects.create(movie=bad, user=self.user, rating=2)
        self.assertEqual(self.titles(min_rating=4), ["Good"])
        self.assertEqual(self.titles(release_from="2026-05-01"), ["Bad"])
        self.assertEqual(self.titles(release_to="2026-05-01"), ["Good"])

    def test_bad_parameters_do_not_crash(self):
        self.movie("X")
        self.assertEqual(self.titles(genre="abc", city="--", release_from="notadate", show_date="2026-99-99", sort="hack", page="zzz"), ["X"])

    # ---- sorting ----
    def test_sorting(self):
        cheap = self.movie("Cheap", price=100, release=date(2026, 1, 1))
        dear = self.movie("Dear", price=500, release=date(2026, 3, 1))
        mid = self.movie("Mid", price=300, release=date(2026, 2, 1))
        s = self.show(mid, self.t_ahd)
        for _ in range(2): Booking.objects.create(user=self.user, show=s, status="confirmed")
        Booking.objects.create(user=self.user, show=s, status="pending")      # not counted
        Review.objects.create(movie=dear, user=self.user, rating=5)
        Review.objects.create(movie=cheap, user=self.user, rating=3)
        self.assertEqual(self.titles(sort="popular")[0], "Mid")
        self.assertEqual(self.titles(sort="newest"), ["Dear", "Mid", "Cheap"])
        self.assertEqual(self.titles(sort="rating")[:2], ["Dear", "Cheap"])
        self.assertEqual(self.titles(sort="price_low"), ["Cheap", "Mid", "Dear"])
        self.assertEqual(self.titles(sort="price_high"), ["Dear", "Mid", "Cheap"])

    # ---- count and pagination ----
    def test_count_pagination_keeps_filters(self):
        for i in range(30):
            self.movie(f"Action {i:02d}", [self.action], [self.hindi])
        self.movie("Other", [self.drama], [self.english])
        r = self.client.get(reverse("movie_list"), {"genre": self.action.pk, "sort": "title", "page": 2})
        self.assertEqual(r.context["total_count"], 30)
        self.assertEqual(len(r.context["page_obj"]), 12)
        self.assertEqual(r.context["page_obj"].number, 2)
        self.assertNotIn("page=", r.context["qs"])
        self.assertContains(r, f"genre={self.action.pk}&amp;sort=title&amp;page=3")
        self.assertContains(r, "30 movies found")

    def test_home_rows_only_on_plain_home(self):
        self.movie("Recent")
        self.assertTrue(self.client.get(reverse("movie_list")).context["recent"])
        self.assertEqual(self.client.get(reverse("movie_list"), {"q": "R"}).context["recent"], [])

    # ---- recommendations ----
    def test_recommended_uses_booking_history_and_views(self):
        seen = self.movie("Seen", [self.action], [self.hindi])
        same = self.movie("SameTaste", [self.action], [self.hindi])
        lang = self.movie("OnlyLang", [self.drama], [self.hindi])
        none = self.movie("Unrelated", [self.drama], [self.english])
        Booking.objects.create(user=self.user, show=self.show(seen, self.t_ahd), status="confirmed")
        titles = [m.title for m in _recommended_movies(self.user)]
        self.assertEqual(titles[0], "SameTaste")
        self.assertIn("OnlyLang", titles)
        self.assertNotIn("Seen", titles); self.assertNotIn("Unrelated", titles)
        # a brand-new user has no history -> no recommendations
        self.assertEqual(_recommended_movies(self.other), [])
        # recently viewed alone is also a (weaker) signal; the viewed movie itself is not suggested
        RecentlyViewed.objects.create(user=self.other, movie=none)
        self.assertEqual([m.title for m in _recommended_movies(self.other)], ["OnlyLang"])

    def test_recommended_row_on_home_page(self):
        seen = self.movie("Seen", [self.action], [self.hindi]); self.movie("SameTaste", [self.action], [self.hindi])
        Booking.objects.create(user=self.user, show=self.show(seen, self.t_ahd), status="confirmed")
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("movie_list")), "Recommended for you")

    # ---- optimisation ----
    def test_query_count_does_not_grow_with_movies(self):
        def count():
            with CaptureQueriesContext(connection) as ctx:
                self.client.get(reverse("movie_list"), {"sort": "rating"})
            return len(ctx)
        for i in range(3):
            m = self.movie(f"A{i}", [self.action], [self.hindi]); self.show(m, self.t_ahd)
        few = count()
        for i in range(40):
            m = self.movie(f"B{i}", [self.action, self.drama], [self.hindi, self.english]); self.show(m, self.t_ahd)
        many = count()
        self.assertEqual(few, many)
        self.assertLessEqual(many, 12)