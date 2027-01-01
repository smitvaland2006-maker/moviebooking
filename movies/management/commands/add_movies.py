"""
Add a batch of ready-to-show Bollywood, South Indian and Avengers movies (with posters and upcoming shows).

    python manage.py add_movies                       # adds the movies, skips ones you already have
    python manage.py add_movies --remove-old          # also deletes the old English/fake movies (if they have no bookings)
    python manage.py add_movies --days 14             # shows for the next 14 days (default 10)
    python manage.py add_movies --no-posters          # skip poster images
    python manage.py add_movies --posters-dir posters_src   # use your own posters, named after the movies

Posters are simple generated placeholders (title on a coloured background).
Replace any of them with a real poster in /admin/ -> Poster images.
Safe to run again: a movie whose title already exists is left alone.
"""
import os
import random
from datetime import date, time, timedelta
from decimal import Decimal
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction

from movies.models import City, Genre, Language, Movie, PosterImage, Show, Theater

# title, genres, languages, minutes, certificate, price, days since release, YouTube trailer, description
MOVIES = [
    ("Jawan", ["Action", "Thriller"], ["Hindi", "Tamil"], 169, "UA", 260, 20,
     "https://www.youtube.com/watch?v=COv52Qyctws",
     "A man with a mysterious past sets out to right the wrongs of a broken system."),
    ("Pathaan", ["Action", "Thriller"], ["Hindi"], 146, "UA", 250, 28,
     "https://www.youtube.com/watch?v=XOIj69L7F2I",
     "An exiled Indian spy returns to stop a deadly attack on the country."),
    ("Dangal", ["Drama"], ["Hindi"], 161, "U", 200, 55,
     "https://www.youtube.com/watch?v=BM-gr6PQO5w",
     "A former wrestler trains his daughters to become world-class champions."),
    ("Stree 2", ["Comedy", "Horror"], ["Hindi"], 149, "UA", 240, 12,
     "https://www.youtube.com/watch?v=VlvOgk5BHS4",
     "The town of Chanderi faces a new, scarier threat and the gang has to save it again."),
    ("RRR", ["Action", "Drama"], ["Telugu", "Hindi"], 182, "UA", 280, 10,
     "https://www.youtube.com/watch?v=ye_fxprZpaU",
     "Two revolutionaries and an epic friendship in pre-independence India."),
    ("Pushpa 2: The Rule", ["Action", "Drama"], ["Telugu", "Hindi"], 200, "UA", 300, 5,
     "https://www.youtube.com/watch?v=MSNL6OIr9kU",
     "Pushpa Raj rules the red sandalwood trade, but powerful enemies are closing in."),
    ("Baahubali 2: The Conclusion", ["Action", "Drama"], ["Telugu", "Hindi"], 167, "UA", 260, 45,
     "https://www.youtube.com/watch?v=CRxo-O2il4s",
     "Shiva learns who he really is and why Baahubali was betrayed."),
    ("KGF Chapter 2", ["Action", "Drama"], ["Kannada", "Hindi"], 168, "UA", 260, 35,
     "https://www.youtube.com/watch?v=jQsE85cI384",
     "Rocky's rise to power in the Kolar Gold Fields meets its most dangerous enemies yet."),
    ("Kantara", ["Thriller", "Drama"], ["Kannada", "Hindi"], 148, "UA", 240, 15,
     "https://www.youtube.com/watch?v=MTECjlKUgEE",
     "A village, its guardian spirit and a land dispute collide in a gripping folk thriller."),
    ("The Avengers", ["Action", "Sci-Fi"], ["English", "Hindi"], 143, "UA", 260, 60,
     "https://www.youtube.com/watch?v=eOrNdBpGMv8",
     "Earth's mightiest heroes must learn to fight as a team to stop Loki and his army."),
    ("Avengers: Age of Ultron", ["Action", "Sci-Fi"], ["English", "Hindi"], 141, "UA", 270, 50,
     "https://www.youtube.com/watch?v=tmeOjFno6Do",
     "The Avengers face Ultron, an AI that believes the only way to save Earth is to end humanity."),
    ("Avengers: Infinity War", ["Action", "Sci-Fi"], ["English", "Hindi"], 149, "UA", 290, 40,
     "https://www.youtube.com/watch?v=6ZfuNTqbHE8",
     "The Avengers and their allies fight Thanos as he hunts the Infinity Stones."),
    ("Avengers: Endgame", ["Action", "Sci-Fi"], ["English", "Hindi"], 181, "UA", 320, 30,
     "https://www.youtube.com/watch?v=TcMBFSGVi1c",
     "After the devastating snap, the Avengers assemble once more to undo it."),
]
# titles from the first version of this command that are not Indian or Avengers movies
OLD_TITLES = ["Interstellar", "Inception", "Oppenheimer", "The Last Horizon", "Monsoon Melody", "3 Idiots"]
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


def slug(text):
    return "".join(ch for ch in text.lower() if ch.isalnum())


def find_poster_file(folder, title):
    """Return the path of a user-supplied poster whose file name matches the title, else None."""
    if not folder or not os.path.isdir(folder):
        return None
    wanted = slug(title)
    for name in os.listdir(folder):
        stem, ext = os.path.splitext(name)
        if ext.lower() in (".jpg", ".jpeg", ".png", ".webp") and slug(stem) == wanted:
            return os.path.join(folder, name)
    return None


class Command(BaseCommand):
    help = "Add Bollywood, South Indian and Avengers movies with trailers, posters and shows."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=10, help="Create shows for this many days ahead (default 10)")
        parser.add_argument("--no-posters", action="store_true", help="Do not add poster images")
        parser.add_argument("--posters-dir", default="", help="Folder with your own poster images named after the movies")
        parser.add_argument("--remove-old", action="store_true",
                            help="Delete the English/fake movies added by the first version (only if they have no bookings)")

    def handle(self, *args, **opts):
        with transaction.atomic():
            self.run(**opts)

    def run(self, days, no_posters, posters_dir, remove_old, **_):
        today = date.today()
        days = max(1, days)

        if remove_old:
            for title in OLD_TITLES:
                for m in Movie.objects.filter(title__iexact=title):
                    if m.shows.filter(bookings__isnull=False).exists(): # type: ignore
                        self.stdout.write(f"  kept (has bookings): {m.title}")
                    else:
                        m.delete()
                        self.stdout.write(f"  removed: {title}")

        cities = list(City.objects.exclude(name__startswith="Demo"))
        if not cities:
            cities = [City.objects.create(name=n) for n in CITIES]
        theaters = list(Theater.objects.exclude(name__startswith="Demo").filter(city__in=cities))
        if not theaters:
            theaters = [Theater.objects.create(name=n, city=cities[i % len(cities)]) for i, n in enumerate(THEATERS)]

        added = updated = shows_made = 0
        for idx, (title, genres, langs, mins, cert, price, age, trailer, desc) in enumerate(MOVIES):
            movie = Movie.objects.filter(title__iexact=title).first()
            if movie is None:
                movie = Movie.objects.create(
                    title=title, description=desc, release_date=today - timedelta(days=age),
                    duration_minutes=mins, age_certification=cert, ticket_price=Decimal(price), trailer_url=trailer,
                )
                for name in genres:
                    movie.genres.add(Genre.objects.get_or_create(name=name)[0])
                for name in langs:
                    movie.languages.add(Language.objects.get_or_create(name=name)[0])
                movie.cities.add(*cities)
                added += 1
                self.stdout.write(f"  added: {title}")
            else:
                changed = False
                if not movie.trailer_url:
                    movie.trailer_url = trailer
                    movie.save(update_fields=["trailer_url"])
                    changed = True
                if not movie.cities.exists():
                    movie.cities.add(*cities)
                if changed:
                    updated += 1
                    self.stdout.write(f"  trailer added to existing: {title}")

            # poster: your own file wins; otherwise a generated one when the movie has none
            if not no_posters:
                own = find_poster_file(posters_dir, title)
                if own:
                    movie.posters.all().delete() # type: ignore
                    with open(own, "rb") as fh:
                        PosterImage(movie=movie).image.save(os.path.basename(own), ContentFile(fh.read()), save=True)
                    self.stdout.write(f"    poster: {os.path.basename(own)}")
                elif not movie.posters.exists(): # type: ignore
                    png = make_poster(title, genres[0], PALETTES[idx % len(PALETTES)], seed=idx)
                    PosterImage(movie=movie).image.save(f"{slug(title)}.png", ContentFile(png), save=True)

            # shows: only if the movie has none coming up
            if movie.release_date <= today and not movie.shows.filter(show_date__gte=today).exists(): # type: ignore
                rnd = random.Random(idx)
                for d in range(days):
                    for theater in rnd.sample(theaters, k=min(2, len(theaters))):
                        for t in rnd.sample(SHOW_TIMES, k=2):
                            _, made = Show.objects.get_or_create(
                                movie=movie, theater=theater, show_date=today + timedelta(days=d), show_time=t,
                                defaults={"screen": f"Screen {rnd.randint(1, 3)}"},
                            )
                            shows_made += made

        self.stdout.write(self.style.SUCCESS(
            f"Done. {added} movie(s) added, {updated} updated, {shows_made} shows created."))