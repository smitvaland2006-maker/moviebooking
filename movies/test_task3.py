import io
import tempfile
from datetime import date, time, timedelta
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from .models import *
from .views import _similar_movies, _trending_movies, _has_watched

def png():
    b = io.BytesIO(); Image.new("RGB", (4, 6), "red").save(b, "PNG")
    return SimpleUploadedFile("p.png", b.getvalue(), content_type="image/png")

@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class Task3Tests(TestCase):
    def setUp(self):
        self.action, self.drama = Genre.objects.create(name="Action"), Genre.objects.create(name="Drama")
        self.hindi, self.english = Language.objects.create(name="Hindi"), Language.objects.create(name="English")
        city = City.objects.create(name="Ahmedabad"); self.theater = Theater.objects.create(name="T", city=city)
        def mk(title, genres, langs, rel=date(2026, 12, 1)):
            m = Movie.objects.create(title=title, release_date=rel, duration_minutes=135)
            m.genres.set(genres); m.languages.set(langs); return m
        self.main = mk("Main", [self.action], [self.hindi])
        self.same = mk("SameBoth", [self.action, self.drama], [self.hindi])
        self.genre_only = mk("GenreOnly", [self.action], [self.english])
        self.lang_only = mk("LangOnly", [self.drama], [self.hindi])
        self.future = mk("Future", [self.action], [self.hindi], rel=date(2027, 5, 1))
        self.user = User.objects.create_user("u", password="x")
        self.other = User.objects.create_user("o", password="x")

    def show(self, movie, d, t=time(12, 0)):
        return Show.objects.create(movie=movie, theater=self.theater, show_date=d, show_time=t)

    def test_similar_requires_genre_and_language(self):
        titles = [m.title for m in _similar_movies(self.main)]
        self.assertIn("SameBoth", titles); self.assertIn("Future", titles)
        self.assertNotIn("GenreOnly", titles); self.assertNotIn("LangOnly", titles); self.assertNotIn("Main", titles)

    def test_similar_orders_by_shared_genres(self):
        self.main.genres.add(self.drama)
        self.assertEqual(_similar_movies(self.main)[0].title, "SameBoth")  # shares 2 genres

    def test_trending_orders_by_confirmed_bookings(self):
        s1, s2 = self.show(self.main, date(2027, 1, 5)), self.show(self.same, date(2027, 1, 5))
        for _ in range(2): Booking.objects.create(user=self.user, show=s2, status="confirmed")
        Booking.objects.create(user=self.user, show=s1, status="confirmed")
        Booking.objects.create(user=self.user, show=s1, status="pending")   # ignored
        self.assertEqual([m.title for m in _trending_movies()], ["SameBoth", "Main"])

    def test_review_rule_needs_confirmed_and_started_show(self):
        today = timezone.localdate()
        future = Booking.objects.create(user=self.user, show=self.show(self.main, today + timedelta(days=3)), status="confirmed")
        self.assertFalse(_has_watched(self.user, self.main))
        pending_past = Booking.objects.create(user=self.user, show=self.show(self.main, today - timedelta(days=2)), status="pending")
        self.assertFalse(_has_watched(self.user, self.main))
        pending_past.status = "confirmed"; pending_past.save()
        self.assertTrue(_has_watched(self.user, self.main))
        self.assertFalse(_has_watched(self.other, self.main))
        future.is_watched = True; future.save()

    def test_review_post_blocked_then_allowed_and_edit_keeps_one_row(self):
        today = timezone.localdate()
        url = reverse("movie_detail", args=[self.main.id])
        self.client.force_login(self.user)
        self.client.post(url, {"rating": 5, "text": "great"})
        self.assertEqual(Review.objects.count(), 0)
        Booking.objects.create(user=self.user, show=self.show(self.main, today - timedelta(days=1)), status="confirmed")
        self.client.post(url, {"rating": 5, "text": "great"})
        self.client.post(url, {"rating": 3, "text": "changed my mind"})
        self.client.post(url, {"rating": 9, "text": "bad rating"})
        r = Review.objects.get()
        self.assertEqual((r.rating, r.text, r.verified_viewer), (3, "changed my mind", True))
        page = self.client.get(url)
        self.assertContains(page, "Verified viewer"); self.assertContains(page, "Edit your review")
        self.assertContains(page, "3.0/5")

    def test_report_review(self):
        r = Review.objects.create(movie=self.main, user=self.other, rating=4)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("report_review", args=[r.id])).status_code, 405)
        self.client.post(reverse("report_review", args=[r.id]))
        self.assertTrue(Review.objects.get(pk=r.pk).reported)
        own = Review.objects.create(movie=self.same, user=self.user, rating=2)
        self.client.post(reverse("report_review", args=[own.id]))
        self.assertFalse(Review.objects.get(pk=own.pk).reported)

    def test_detail_renders_full_page(self):
        self.main.trailer_url = "https://youtu.be/dQw4w9WgXcQ"; self.main.age_certification = "UA"; self.main.save()
        PosterImage.objects.create(movie=self.main, image=png()); PosterImage.objects.create(movie=self.main, image=png())
        CastMember.objects.create(movie=self.main, name="Ranbir", role="actor", character_name="Hero")
        self.show(self.main, timezone.localdate() + timedelta(days=2))
        page = self.client.get(reverse("movie_detail", args=[self.main.id]))
        for text in ["youtube.com/embed/dQw4w9WgXcQ", "Cast &amp; crew", "Ranbir", "carousel-control-prev", "UA", "2h 15m", "Similar movies", "SameBoth", "Select seats"]:
            self.assertContains(page, text)
        self.assertNotContains(page, "GenreOnly")

    def test_list_context_home_vs_filtered(self):
        r = self.client.get(reverse("movie_list"))
        self.assertTrue(len(r.context["recent"]) > 0)
        r = self.client.get(reverse("movie_list") + "?q=Main")
        self.assertEqual(r.context["recent"], [])
        self.assertNotIn("Future", [m.title for m in self.client.get(reverse("movie_list")).context["recent"]])

    def test_admin_trailer_validation_and_inlines(self):
        admin_user = User.objects.create_superuser("admin", "a@a.com", "x"); self.client.force_login(admin_user)
        self.assertEqual(self.client.get("/admin/movies/movie/add/").status_code, 200)
        self.assertContains(self.client.get(f"/admin/movies/movie/{self.main.id}/change/"), "cast-0-name")
        from .admin import MovieAdminForm
        bad = MovieAdminForm({"title": "x", "trailer_url": "https://evil.com/watch?v=dQw4w9WgXcQ", "ticket_price": 200, "duration_minutes": 1})
        self.assertFalse(bad.is_valid()); self.assertIn("trailer_url", bad.errors)
        good = MovieAdminForm({"title": "x", "trailer_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "ticket_price": 200, "duration_minutes": 1})
        self.assertNotIn("trailer_url", good.errors)
        for name in ("review", "show", "theater", "payment", "booking"):
            self.assertEqual(self.client.get(f"/admin/movies/{name}/").status_code, 200, name)