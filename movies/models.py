import re
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from django.contrib.auth.models import User
from django.db import models
from django.db.models import Avg


class Genre(models.Model):
    name = models.CharField(max_length=100)

    def __str__(self):
        return self.name


class Language(models.Model):
    name = models.CharField(max_length=100)

    def __str__(self):
        return self.name


class City(models.Model):
    name = models.CharField(max_length=100)

    class Meta:
        verbose_name_plural = "Cities"

    def __str__(self):
        return self.name


class Theater(models.Model):
    name = models.CharField(max_length=150)
    city = models.ForeignKey(
        City,
        on_delete=models.CASCADE,
        related_name="theaters"
    )

    def __str__(self):
        return f"{self.name} ({self.city.name})"


class Movie(models.Model):
    id = models.BigAutoField(primary_key=True)  # Resolves Pylance "id is unknown"
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    genres = models.ManyToManyField(Genre, related_name="movies")
    languages = models.ManyToManyField(Language, related_name="movies")
    cities = models.ManyToManyField(City, related_name="movies")
    release_date = models.DateField()
    duration_minutes = models.PositiveIntegerField(default=120)
    trailer_url = models.URLField(blank=True)
    age_certification = models.CharField(max_length=10, blank=True)
    ticket_price = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("200.00")
    )

    def average_rating(self):
        result = Review.objects.filter(movie=self).aggregate(avg=Avg("rating"))
        return round(result["avg"], 1) if result["avg"] is not None else 0

    def duration_display(self):
        """120 -> '2h 0m', 45 -> '45m'."""
        if not self.duration_minutes:
            return ""
        h, m = divmod(self.duration_minutes, 60)
        return f"{h}h {m}m" if h else f"{m}m"

    def trailer_embed_url(self):
        """Return a safe YouTube embed URL, or '' if the link is not a YouTube video."""
        if not self.trailer_url:
            return ""
        parsed = urlparse(self.trailer_url)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        video_id = ""
        if host == "youtu.be":
            video_id = parsed.path.lstrip("/")
        elif host in ("youtube.com", "m.youtube.com", "youtube-nocookie.com"):
            if parsed.path == "/watch":
                video_id = parse_qs(parsed.query).get("v", [""])[0]
            elif parsed.path.startswith(("/embed/", "/shorts/")):
                video_id = parsed.path.split("/")[2]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            return f"https://www.youtube.com/embed/{video_id}"
        return ""

    def __str__(self):
        return self.title
    shows = None
    posters = None


class CastMember(models.Model):
    ROLE_CHOICES = [
        ("actor", "Actor"),
        ("director", "Director"),
        ("producer", "Producer"),
        ("writer", "Writer"),
        ("music", "Music"),
    ]
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="cast")
    name = models.CharField(max_length=100)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="actor")
    character_name = models.CharField(max_length=100, blank=True)
    photo = models.ImageField(upload_to="cast/", blank=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return f"{self.name} ({self.get_role_display()})"

    def get_role_display(self):
        ...


class Show(models.Model):
    id = models.BigAutoField(primary_key=True)
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="shows")
    theater = models.ForeignKey(
        Theater,
        on_delete=models.CASCADE,
        related_name="shows",
        null=True,
        blank=True
    )
    screen = models.CharField(max_length=30, default="Screen 1")
    show_date = models.DateField(db_index=True, default="2026-01-01")  # type: ignore
    show_time = models.TimeField()

    class Meta:
        ordering = ["show_date", "show_time"]
        indexes = [
            models.Index(fields=["movie", "show_date"], name="show_movie_date_idx"),
            models.Index(fields=["theater", "show_date", "show_time"], name="show_theater_date_time_idx"),
        ]

    def __str__(self):
        return f"{self.movie.title} - {self.show_date} {self.show_time:%H:%M}"


class PosterImage(models.Model):
    id = models.BigAutoField(primary_key=True)
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="posters")
    image = models.ImageField(upload_to="posters/")

    def __str__(self):
        return f"Poster for {self.movie.title}"


class Booking(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("confirmed", "Confirmed"),
        ("cancelled", "Cancelled"),
    ]
    id = models.BigAutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bookings")
    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name="bookings")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    is_watched = models.BooleanField(default=False)
    booked_at = models.DateTimeField(auto_now_add=True)
    ticket_emailed_at = models.DateTimeField(null=True, blank=True)  # set once the PDF ticket email is sent

    # Type hints only (they make VS Code happy, they do not create columns)
    show_id: int
    seat_labels: list
    can_cancel: bool

    class Meta:
        indexes = [
            models.Index(fields=["user", "status", "booked_at"], name="booking_user_status_idx"),
            models.Index(fields=["show", "status", "booked_at"], name="booking_show_status_idx"),
            # dashboard: "bookings with this status in this date range"
            models.Index(fields=["status", "booked_at"], name="booking_status_booked_idx"),
            # dashboard: "all bookings in this date range" (peak hours, trends)
            models.Index(fields=["booked_at"], name="booking_booked_at_idx"),
        ]

    def __str__(self):
        return f"{self.user.username} - {self.show.movie.title}"


class BookedSeat(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="seats")
    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name="booked_seats")
    seat_label = models.CharField(max_length=5)  # e.g. "A1"

    class Meta:
        unique_together = ("show", "seat_label")   # a seat can't be booked twice

    def __str__(self):
        return f"{self.show} - {self.seat_label}"


class Review(models.Model):
    id = models.BigAutoField(primary_key=True)
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="reviews")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField()
    text = models.TextField(blank=True)
    verified_viewer = models.BooleanField(default=False)
    reported = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Type hints only
    user_id: int
    movie_id: int

    class Meta:
        unique_together = ("movie", "user")

    def __str__(self):
        return f"{self.movie.title} - {self.user.username} ({self.rating}/5)"


class RecentlyViewed(models.Model):
    id = models.BigAutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="recently_viewed")
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE)
    viewed_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "movie")
        ordering = ["-viewed_at"]

    def __str__(self):
        return f"{self.user.username} viewed {self.movie.title}"


class Payment(models.Model):
    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name="payment")
    razorpay_order_id = models.CharField(max_length=100, unique=True)
    razorpay_payment_id = models.CharField(max_length=100, blank=True)
    razorpay_signature = models.CharField(max_length=255, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    # created / paid / failed / cancelled / refunded / refund_pending / paid_after_expiry
    status = models.CharField(max_length=30, default="created")

    # Refund tracking
    razorpay_refund_id = models.CharField(max_length=100, blank=True)
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    refund_status = models.CharField(max_length=30, blank=True)
    refund_requested_at = models.DateTimeField(null=True, blank=True)
    refund_processed_at = models.DateTimeField(null=True, blank=True)
    refund_error = models.TextField(blank=True)
    refund_attempts = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            # dashboard: revenue / refunds by status and date
            models.Index(fields=["status", "created_at"], name="payment_status_date_idx"),
        ]

    def __str__(self):
        return f"{self.razorpay_order_id} ({self.status})"


class StoredFile(models.Model):
    """A file kept inside the database (used for posters on the live site, where the disk is temporary)."""
    name = models.CharField(max_length=255, unique=True)
    content = models.BinaryField()
    size = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name