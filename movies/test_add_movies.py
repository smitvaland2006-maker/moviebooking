import tempfile
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings

from movies.models import Movie, PosterImage, Show


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class AddMoviesCommandTests(TestCase):
    def run_cmd(self, *args):
        out = StringIO()
        call_command("add_movies", *args, stdout=out)
        return out.getvalue()

    def test_adds_movies_with_posters_and_shows(self):
        self.run_cmd("--days", "2")
        self.assertEqual(Movie.objects.count(), 10)
        self.assertEqual(PosterImage.objects.count(), 10)
        self.assertGreater(Show.objects.count(), 0)
        # coming-soon movies have no shows
        self.assertEqual(Show.objects.filter(movie__title="Monsoon Melody").count(), 0)

    def test_running_twice_adds_nothing_new(self):
        self.run_cmd("--days", "1", "--no-posters")
        before = (Movie.objects.count(), Show.objects.count())
        out = self.run_cmd("--days", "1", "--no-posters")
        self.assertEqual((Movie.objects.count(), Show.objects.count()), before)
        self.assertIn("0 movie(s) added", out)