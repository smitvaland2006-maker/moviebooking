"""
Add a batch of ready-to-show movies (with posters and upcoming shows) in one command.

    python manage.py add_movies              # adds 10 movies, skips ones you already have
    python manage.py add_movies --days 14    # shows for the next 14 days (default 10)
    python manage.py add_movies --no-posters # skip poster images

Posters are simple generated placeholders (title on a coloured background).
Replace any of them with a real poster in /admin/ -> Poster images.
Safe to run again: a movie whose title already exists is left alone.
"""
import random
from datetime import date, time, timedelta
from decimal import Decimal
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction

from movies.models import City, Genre, Language, Movie, PosterImage, Show, Theater

# title, genre, language, duration (min), certificate, price, days since release (negative = coming soon), description
MOVIES = [
    ("Jawan", "Action", "Hindi", 169, "UA", 260, 20, "A man with a mysterious past sets out to right the wrongs of a broken system."),
    ("Kantara", "Thriller", "Hindi", 148, "UA", 240, 15, "A village, its guardian spirit and a land dispute collide in a gripping folk thriller."),
    ("Interstellar", "Sci-Fi", "English", 169, "UA", 300, 30, "Explorers travel through a wormhole in search of a new home for humanity."),
    ("Inception", "Sci-Fi", "English", 148, "UA", 280, 40, "A thief who steals secrets from dreams is offered one last impossible job."),
    ("Dangal", "Drama", "Hindi", 161, "U", 200, 55, "A former wrestler trains his daughters to become world-class champions."),
    ("3 Idiots", "Comedy", "Hindi", 170, "U", 180, 70, "Three engineering students, one unforgettable friendship and a lot of life lessons."),
    ("RRR", "Action", "Telugu", 182, "UA", 280, 10, "Two revolutionaries and an epic friendship in pre-independence India."),
    ("Oppenheimer", "Drama", "English", 180, "UA", 320, 25, "The story of the scientist who led the creation of the first atomic bomb."),
    ("The Last Horizon", "Adventure", "English", 130, "UA", 250, -12, "A crew sails past the edge of the map in search of a lost city."),
    ("Monsoon Melody", "Romance", "Hindi", 125, "U", 220, -25, "Two musicians meet during one rainy season and find out what they really want."),
]
CITIES = ["Ahmedabad", "Vadodara"]
THEATERS = ["PVR Cinemas", "Mango Cinema", "City Pride"]
SHOW_TIMES = [time(10, 0), time(13, 30), time(16, 45), time(19, 30), time(22, 15)]
PALETTES = [("#7f1d1d", "#f97316"), ("#1e3a8a", "#06b6d4"), ("#14532d", "#84cc16"), ("#4c1d95", "#ec4899"),
            ("#7c2d12", "#facc15"), ("#134e4a", "#38bdf8"), ("#831843", "#fb7185"), ("#1f2937", "#a78bfa")]


def make_poster(title, genre, colors, seed):
    """Return PNG bytes for a 600x900 poster: gradient + big title + genre."""
    from PIL import Image, ImageDraw, ImageFont

    w, h = 600, 900
    top, bottom = colors
    img = Image.new("RGB", (w, h), top)
    draw = ImageDraw.Draw(img)

    def hex_rgb(c):
        return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))

    a, b = hex_rgb(top), hex_rgb(bottom)
    for y in range(h):
        t = y / (h - 1)
        draw.line([(0, y), (w, y)], fill=tuple(int(a[i] + (b[i] - a[i]) * t * 0.85) for i in range(3)))
    rnd = random.Random(seed)
    for _ in range(14):  # soft circles for a little texture
        r = rnd.randint(40, 150)
        x, y = rnd.randint(-40, w), rnd.randint(-40, h)
        draw.ellipse([x, y, x + r, y + r], outline=(255, 255, 255), width=2)

    def font(size):
        for name in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(name, size)
            except OSError:
                continue
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()

    # wrap the title to the poster width
    f = font(64)
    lines, line = [], ""
    for word in title.upper().split():
        test = f"{line} {word}".strip()
        if draw.textlength(test, font=f) <= w - 80:
            line = test
        else:
            lines.append(line)
            line = word
    lines.append(line)
    y = h // 2 - len(lines) * 40
    for ln in lines:
        x = (w - draw.textlength(ln, font=f)) / 2
        draw.text((x + 3, y + 3), ln, font=f, fill=(0, 0, 0))
        draw.text((x, y), ln, font=f, fill=(255, 255, 255))
        y += 80
    g = font(30)
    label = genre.upper()
    draw.text(((w - draw.textlength(label, font=g)) / 2, h - 110), label, font=g, fill=(255, 255, 255))

    buf = BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


class Command(BaseCommand):
    help = "Add 10 ready-to-show movies with posters and shows for the next few days."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=10, help="Create shows for this many days ahead (default 10)")
        parser.add_argument("--no-posters", action="store_true", help="Do not generate poster images")

    @transaction.atomic
    def handle(self, *args, **opts):
        today = date.today()
        days = max(1, opts["days"])

        # cities / theaters: reuse real ones you already have, else create a few
        cities = list(City.objects.exclude(name__startswith="Demo"))
        if not cities:
            cities = [City.objects.create(name=n) for n in CITIES]
        theaters = list(Theater.objects.exclude(name__startswith="Demo").filter(city__in=cities))
        if not theaters:
            theaters = [Theater.objects.create(name=n, city=cities[i % len(cities)]) for i, n in enumerate(THEATERS)]

        added = skipped = shows_made = 0
        for idx, (title, genre, lang, mins, cert, price, age, desc) in enumerate(MOVIES):
            if Movie.objects.filter(title__iexact=title).exists():
                skipped += 1
                continue
            movie = Movie.objects.create(
                title=title, description=desc, release_date=today - timedelta(days=age),
                duration_minutes=mins, age_certification=cert, ticket_price=Decimal(price),
            )
            g, _ = Genre.objects.get_or_create(name=genre)
            l, _ = Language.objects.get_or_create(name=lang)
            movie.genres.add(g)
            movie.languages.add(l)
            movie.cities.add(*cities)

            if not opts["no_posters"]:
                png = make_poster(title, genre, PALETTES[idx % len(PALETTES)], seed=idx)
                poster = PosterImage(movie=movie)
                poster.image.save(f"{title.lower().replace(' ', '_').replace(':', '')}.png", ContentFile(png), save=True)

            if age >= 0:  # released -> has shows; "coming soon" movies have none
                rnd = random.Random(idx)
                for d in range(days):
                    for theater in rnd.sample(theaters, k=min(2, len(theaters))):
                        for t in rnd.sample(SHOW_TIMES, k=2):
                            Show.objects.get_or_create(
                                movie=movie, theater=theater, show_date=today + timedelta(days=d), show_time=t,
                                defaults={"screen": f"Screen {rnd.randint(1, 3)}"},
                            )
                            shows_made += 1
            added += 1
            self.stdout.write(f"  added: {title}")

        self.stdout.write(self.style.SUCCESS(
            f"Done. {added} movie(s) added, {skipped} already existed, {shows_made} shows created."))