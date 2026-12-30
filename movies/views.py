import hashlib
import hmac
import json
import logging
from collections import Counter
from datetime import date, datetime, time, timedelta

import razorpay
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import (
    Avg, Count, Exists, FloatField, IntegerField, OuterRef, Q, Subquery, Sum, Value,
)
from django.db.models.functions import Coalesce
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .tasks import send_ticket_email, ticket_recipient
from .tickets import build_ticket_pdf, seat_sort_key, ticket_qr_text
from .models import (
    BookedSeat,
    Booking,
    City,
    Genre,
    Language,
    Movie,
    Payment,
    RecentlyViewed,
    Review,
    Show,
    Theater,
)


logger = logging.getLogger(__name__)


def _to_int(value):
    """Return int(value) or None if it is empty or not a number."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# =====================================
# MOVIES
# =====================================

TRENDING_DAYS = 14

# Movies created by "seed_demo_data" only exist to fill the dashboard with numbers.
# They have no posters or real shows, so they are hidden from every public page.
DEMO_MOVIE_PREFIX = "Demo: "


def _public_movies():
    return Movie.objects.exclude(title__startswith=DEMO_MOVIE_PREFIX)


def _rating_expr():
    """Average review rating computed in the database (0 when there are no reviews)."""
    sq = (
        Review.objects.filter(movie=OuterRef("pk"))
        .order_by().values("movie").annotate(a=Avg("rating")).values("a")
    )
    return Coalesce(Subquery(sq, output_field=FloatField()), Value(0.0))


def _cards(qs):
    """Everything a movie card shows (rating, genres, poster) in a fixed number of queries."""
    return qs.annotate(avg_rating=_rating_expr()).prefetch_related("genres", "posters")


def _trending_movies(limit=8):
    """Movies with the most confirmed bookings in the last TRENDING_DAYS days."""
    since = timezone.now() - timedelta(days=TRENDING_DAYS)
    rows = list(
        Booking.objects.filter(status="confirmed", booked_at__gte=since)
        .exclude(show__movie__title__startswith=DEMO_MOVIE_PREFIX)
        .values("show__movie")
        .annotate(n=Count("id"))
        .order_by("-n")[:limit]
    )
    order = [r["show__movie"] for r in rows]
    movies = _cards(_public_movies()).in_bulk(order)
    return [movies[i] for i in order if i in movies]


def _recent_movies(limit=8):
    """Newest movies that have already been released."""
    return list(
        _cards(
            _public_movies().filter(release_date__lte=timezone.localdate())
            .order_by("-release_date")
        )[:limit]
    )


def _upcoming_movies(limit=8):
    """Movies that release in the future ("Coming soon")."""
    return list(
        _cards(
            _public_movies().filter(release_date__gt=timezone.localdate())
            .order_by("release_date")
        )[:limit]
    )


def _similar_movies(movie, limit=6):
    """Movies that share at least one genre AND at least one language."""
    genre_ids = list(movie.genres.values_list("id", flat=True))
    language_ids = list(movie.languages.values_list("id", flat=True))
    if not genre_ids or not language_ids:
        return []
    return list(
        _public_movies().filter(genres__in=genre_ids, languages__in=language_ids)
        .exclude(pk=movie.pk)
        .annotate(shared=Count("genres", distinct=True))  # number of shared genres
        .order_by("-shared", "-release_date")
        .annotate(avg_rating=_rating_expr())
        .prefetch_related("genres", "posters")[:limit]
    )


def _has_watched(user, movie):
    """True if the user has a confirmed booking for a show that has already started
    (or an admin marked the booking as watched)."""
    now = timezone.localtime()
    return (
        Booking.objects.filter(user=user, show__movie=movie, status="confirmed")
        .filter(
            Q(is_watched=True)
            | Q(show__show_date__lt=now.date())
            | Q(show__show_date=now.date(), show__show_time__lte=now.time())
        )
        .exists()
    )


# ---- Discovery (search, filters, sorting, recommendations) ----

FILTER_KEYS = (
    "q", "genre", "language", "city", "theater", "min_rating",
    "timing", "release_from", "release_to", "show_date",
)

TIMING_RANGES = {
    "morning": Q(show_time__gte=time(5, 0), show_time__lt=time(12, 0)),
    "afternoon": Q(show_time__gte=time(12, 0), show_time__lt=time(17, 0)),
    "evening": Q(show_time__gte=time(17, 0), show_time__lt=time(21, 0)),
    "night": Q(show_time__gte=time(21, 0)) | Q(show_time__lt=time(5, 0)),
}

SORT_OPTIONS = {
    "popular": ("-popularity", "title"),
    "newest": ("-release_date", "title"),
    "rating": ("-avg_rating", "-popularity", "title"),
    "price_low": ("ticket_price", "title"),
    "price_high": ("-ticket_price", "title"),
    "title": ("title",),
}


def _to_date(value):
    """Return a date from 'YYYY-MM-DD' or None if empty/invalid."""
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _recommended_movies(user, limit=6):
    """
    'Recommended for You': score unseen movies by the genres and languages of
    movies the user booked (strong signal) and recently viewed (weak signal).
    Uses a fixed number of queries no matter how many movies exist.
    """
    if not user.is_authenticated:
        return []

    booked_ids = set(
        Booking.objects.filter(user=user, status="confirmed")
        .values_list("show__movie", flat=True)
    )
    viewed_ids = list(
        RecentlyViewed.objects.filter(user=user).values_list("movie_id", flat=True)[:20]
    )
    if not booked_ids and not viewed_ids:
        return []

    genre_w, lang_w = Counter(), Counter()
    for ids, g_weight, l_weight in ((booked_ids, 3, 2), (viewed_ids, 1, 1)):
        if not ids:
            continue
        for gid in Movie.genres.through.objects.filter(movie_id__in=ids).values_list("genre_id", flat=True):
            genre_w[gid] += g_weight
        for lid in Movie.languages.through.objects.filter(movie_id__in=ids).values_list("language_id", flat=True):
            lang_w[lid] += l_weight

    candidates = (
        _public_movies().filter(Q(genres__in=list(genre_w)) | Q(languages__in=list(lang_w)))
        .exclude(pk__in=booked_ids | set(viewed_ids))  # only suggest new movies
        .distinct()
        .order_by("-release_date")
        .annotate(avg_rating=_rating_expr())
        .prefetch_related("genres", "languages", "posters")[:60]
    )

    scored = []
    for m in candidates:
        score = sum(genre_w[g.id] for g in m.genres.all()) + sum(
            lang_w[l.id] for l in m.languages.all()
        )
        if score:
            scored.append((score, m.release_date, m))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [m for _, _, m in scored[:limit]]


def movie_list(request):
    today = timezone.localdate()
    get = request.GET

    # --- read filters safely ---
    q = get.get("q", "").strip()
    genre_id = _to_int(get.get("genre"))
    language_id = _to_int(get.get("language"))
    city_id = _to_int(get.get("city"))
    theater_id = _to_int(get.get("theater"))
    min_rating = _to_int(get.get("min_rating"))
    timing = get.get("timing", "")
    release_from = _to_date(get.get("release_from"))
    release_to = _to_date(get.get("release_to"))
    show_date = _to_date(get.get("show_date"))
    sort = get.get("sort") if get.get("sort") in SORT_OPTIONS else "popular"

    # --- annotations computed in the database (no per-movie queries) ---
    rating_sq = (
        Review.objects.filter(movie=OuterRef("pk"))
        .order_by().values("movie").annotate(a=Avg("rating")).values("a")
    )
    popularity_sq = (
        Booking.objects.filter(show__movie=OuterRef("pk"), status="confirmed")
        .order_by().values("show__movie").annotate(c=Count("id")).values("c")
    )
    movies = _public_movies().annotate(
        avg_rating=Coalesce(Subquery(rating_sq, output_field=FloatField()), Value(0.0)),
        popularity=Coalesce(Subquery(popularity_sq, output_field=IntegerField()), Value(0)),
    ).prefetch_related("genres", "languages", "posters")

    # --- filters ---
    if q:
        movies = movies.filter(title__icontains=q)
    if genre_id:
        movies = movies.filter(genres__id=genre_id)
    if language_id:
        movies = movies.filter(languages__id=language_id)
    if release_from:
        movies = movies.filter(release_date__gte=release_from)
    if release_to:
        movies = movies.filter(release_date__lte=release_to)
    if min_rating:
        movies = movies.filter(avg_rating__gte=min_rating)

    # City, theater, show date and show timing must all match the SAME show,
    # so they go into one EXISTS subquery on upcoming shows.
    show_filters = Show.objects.filter(movie=OuterRef("pk"), show_date__gte=today)
    use_show_filters = False
    if city_id:
        show_filters = show_filters.filter(theater__city_id=city_id)
        use_show_filters = True
    if theater_id:
        show_filters = show_filters.filter(theater_id=theater_id)
        use_show_filters = True
    if show_date:
        show_filters = show_filters.filter(show_date=show_date)
        use_show_filters = True
    if timing in TIMING_RANGES:
        show_filters = show_filters.filter(TIMING_RANGES[timing])
        use_show_filters = True
    if use_show_filters:
        movies = movies.filter(Exists(show_filters))

    movies = movies.order_by(*SORT_OPTIONS[sort])

    # --- pagination ---
    paginator = Paginator(movies, 12)
    page_obj = paginator.get_page(get.get("page", 1))

    # Query string without 'page', so pagination links keep every filter
    params = get.copy()
    params.pop("page", None)

    is_home = not any(get.get(k) for k in FILTER_KEYS + ("sort", "page"))

    theaters = Theater.objects.select_related("city").order_by("name")
    if city_id:
        theaters = theaters.filter(city_id=city_id)

    context = {
        "page_obj": page_obj,
        "total_count": paginator.count,
        "genres": Genre.objects.all(),
        "languages": Language.objects.all(),
        "cities": City.objects.all(),
        "theaters": theaters,
        "f": {
            "q": q, "genre": genre_id, "language": language_id, "city": city_id,
            "theater": theater_id, "min_rating": min_rating, "timing": timing,
            "release_from": get.get("release_from", ""),
            "release_to": get.get("release_to", ""),
            "show_date": get.get("show_date", ""),
            "sort": sort,
        },
        "has_filters": any(get.get(k) for k in FILTER_KEYS),
        "qs": params.urlencode(),
        "trending": _trending_movies() if is_home else [],
        "recent": _recent_movies() if is_home else [],
        "upcoming": _upcoming_movies() if is_home else [],
        "recommended": _recommended_movies(request.user) if is_home else [],
    }

    return render(request, "movies/movie_list.html", context)


def movie_detail(request, movie_id):
    movie = get_object_or_404(
        Movie.objects.prefetch_related("genres", "languages", "posters", "cast"),
        id=movie_id,
    )
    user = request.user

    # Track recently viewed
    if user.is_authenticated:
        RecentlyViewed.objects.update_or_create(user=user, movie=movie)

    can_review = user.is_authenticated and _has_watched(user, movie)
    my_review = (
        Review.objects.filter(movie=movie, user=user).first()
        if user.is_authenticated
        else None
    )

    # Submit or edit a review
    if request.method == "POST":
        if not user.is_authenticated:
            return redirect(f"{reverse('login')}?next={request.path}")

        if not can_review:
            messages.error(
                request,
                "You can review a movie only after you have booked and watched it.",
            )
        else:
            rating = _to_int(request.POST.get("rating"))
            text = request.POST.get("text", "").strip()[:2000]
            if rating is None or not 1 <= rating <= 5:
                messages.error(request, "Please choose a rating from 1 to 5.")
            else:
                Review.objects.update_or_create(
                    movie=movie,
                    user=user,
                    defaults={"rating": rating, "text": text, "verified_viewer": True},
                )
                messages.success(
                    request,
                    "Your review was updated." if my_review else "Thanks for your review!",
                )
        return redirect("movie_detail", movie_id=movie.id)

    # Reviews and average rating
    reviews = (
        Review.objects.filter(movie=movie).select_related("user").order_by("-created_at")
    )
    stats = reviews.aggregate(avg=Avg("rating"), count=Count("id"))

    # Upcoming shows
    shows = (
        Show.objects.filter(movie=movie, show_date__gte=timezone.localdate())
        .select_related("theater__city")
        .order_by("show_date", "show_time")
    )

    context = {
        "movie": movie,
        "similar": _similar_movies(movie),
        "can_review": can_review,
        "my_review": my_review,
        "reviews": reviews,
        "avg_rating": round(stats["avg"], 1) if stats["avg"] else None,
        "review_count": stats["count"],
        "shows": shows,
    }

    return render(request, "movies/movie_detail.html", context)


@login_required
@require_POST
def report_review(request, review_id):
    review = get_object_or_404(Review, id=review_id)

    if review.user_id == request.user.id:
        messages.error(request, "You cannot report your own review.")
    else:
        review.reported = True
        review.save()
        messages.success(request, "Thanks, the review was reported to our moderators.")

    return redirect("movie_detail", movie_id=review.movie_id)


def signup(request):
    if request.method == "POST":
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            return redirect("movie_list")
    else:
        form = UserCreationForm()

    return render(request, "movies/signup.html", {"form": form})


# =====================================
# SEAT BOOKING SYSTEM
# =====================================

ROWS = "ABCDEFGH"
COLS = range(1, 11)
ALL_SEATS = {f"{r}{c}" for r in ROWS for c in COLS}

MAX_SEATS = 8
HOLD_MINUTES = 2


class SeatTaken(Exception):
    """Raised when a requested seat is already held or booked."""


def _cancel(booking):
    """Cancel a booking and free its seats."""
    booking.status = "cancelled"
    booking.save()
    BookedSeat.objects.filter(booking=booking).delete()


def _release_expired(show):
    """Free seats held by unpaid bookings older than HOLD_MINUTES."""
    cutoff = timezone.now() - timedelta(minutes=HOLD_MINUTES)

    expired_bookings = Booking.objects.filter(
        show=show,
        status="pending",
        booked_at__lt=cutoff,
    )
    for booking in expired_bookings:
        _cancel(booking)


def _seat_states(show, user):
    """Return {seat_label: 'booked' | 'reserved' | 'mine'}. Free seats are not listed."""
    states = {}
    rows = BookedSeat.objects.filter(show=show).values_list(
        "seat_label", "booking__status", "booking__user_id"
    )
    for label, status, owner_id in rows:
        if status == "confirmed":
            states[label] = "booked"
        elif owner_id == user.id:
            states[label] = "mine"      # your own unpaid hold
        else:
            states[label] = "reserved"  # someone else's unpaid hold
    return states


@login_required
def seat_select(request, show_id):
    show = get_object_or_404(
        Show.objects.select_related("movie", "theater__city"),
        id=show_id,
    )

    _release_expired(show)

    price = show.movie.ticket_price
    error = None

    if request.method == "POST":
        chosen = sorted(set(request.POST.getlist("seats")))

        if not chosen:
            error = "Please select at least one seat."
        elif len(chosen) > MAX_SEATS:
            error = f"You can book at most {MAX_SEATS} seats."
        elif not set(chosen) <= ALL_SEATS:
            error = "Invalid seat selected."
        else:
            try:
                with transaction.atomic():
                    # Lock the show row (no effect on SQLite, real lock on PostgreSQL)
                    Show.objects.select_for_update().get(pk=show.pk)

                    _release_expired(show)

                    # Changing seats: drop this user's earlier unpaid hold
                    for old in Booking.objects.filter(
                        user=request.user, show=show, status="pending"
                    ):
                        _cancel(old)

                    already = set(
                        BookedSeat.objects.filter(show=show).values_list(
                            "seat_label", flat=True
                        )
                    )
                    if already & set(chosen):
                        raise SeatTaken()

                    booking = Booking.objects.create(
                        user=request.user,
                        show=show,
                        total_amount=price * len(chosen),
                    )
                    BookedSeat.objects.bulk_create([
                        BookedSeat(booking=booking, show=show, seat_label=s)
                        for s in chosen
                    ])
            except (SeatTaken, IntegrityError):
                error = "Some of those seats were just taken. Please pick others."
            else:
                return redirect("checkout", booking_id=booking.id)

    states = _seat_states(show, request.user)
    grid = [
        {
            "row": r,
            "seats": [
                {
                    "label": f"{r}{c}",
                    "number": c,
                    "state": states.get(f"{r}{c}", "available"),
                }
                for c in COLS
            ],
        }
        for r in ROWS
    ]

    return render(request, "movies/seat_select.html", {
        "show": show,
        "grid": grid,
        "price": price,
        "max_seats": MAX_SEATS,
        "hold_minutes": HOLD_MINUTES,
        "error": error,
    })


@login_required
def seat_status(request, show_id):
    """Live seat availability for the seat page (polled with JavaScript)."""
    show = get_object_or_404(Show, id=show_id)
    _release_expired(show)
    return JsonResponse({"seats": _seat_states(show, request.user)})


# =====================================
# CHECKOUT + RAZORPAY PAYMENT
# =====================================

def _razorpay_client():
    key_id = settings.RAZORPAY_KEY_ID
    key_secret = settings.RAZORPAY_KEY_SECRET
    if not key_id or not key_secret:
        raise ValueError("Razorpay API keys are not configured.")
    return razorpay.Client(auth=(key_id, key_secret))


@login_required
def checkout(request, booking_id):
    booking = get_object_or_404(
        Booking.objects.select_related("show__movie", "show__theater__city"),
        id=booking_id,
        user=request.user,
    )

    expired = booking.booked_at < (timezone.now() - timedelta(minutes=HOLD_MINUTES))
    if booking.status == "pending" and expired:
        _cancel(booking)

    use_razorpay = bool(settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET)
    order_id = None
    payment_error = None

    if request.GET.get("failed") == "1":
        payment_error = "Payment failed or could not be verified. Please try again."

    if booking.status == "pending" and use_razorpay:
        payment = Payment.objects.filter(booking=booking).first()
        if payment is None:
            try:
                order = _razorpay_client().order.create({  # type: ignore
                    "amount": int(booking.total_amount * 100),  # paise
                    "currency": "INR",
                    "receipt": f"booking_{booking.id}",
                })
                payment = Payment.objects.create(
                    booking=booking,
                    razorpay_order_id=order["id"],
                    amount=booking.total_amount,
                )
            except Exception as exc:
                print("Razorpay order error:", exc)  # real reason shows in the terminal
                payment_error = "Could not start the payment. Please try again."
        if payment:
            order_id = payment.razorpay_order_id

    seats = sorted(
        BookedSeat.objects.filter(booking=booking).values_list("seat_label", flat=True)
    )

    seconds_left = max(
        0,
        HOLD_MINUTES * 60 - int((timezone.now() - booking.booked_at).total_seconds()),
    )

    return render(request, "movies/checkout.html", {
        "booking": booking,
        "seats": seats,
        "hold_minutes": HOLD_MINUTES,
        "seconds_left": seconds_left,
        "use_razorpay": use_razorpay,
        "order_id": order_id,
        "key_id": settings.RAZORPAY_KEY_ID,
        "amount_paise": int(booking.total_amount * 100),
        "payment_error": payment_error,
    })


def _queue_ticket_email(booking_id, force=False):
    """
    Hand the email job to Celery. This must never break or slow down the booking:
    if the broker (Redis) is down we only log it, and the user can still download
    the PDF or press 'Email me' later.
    """
    try:
        send_ticket_email.apply_async(args=[booking_id, force], retry=False) # type: ignore
        return True
    except Exception as exc:
        logger.warning("Could not queue ticket email for booking %s: %s", booking_id, exc)
        return False


def _refund(payment):
    """Refund a captured payment we cannot honour. Never raises; records what happened."""
    if payment.razorpay_refund_id:  # already refunded once, never create a second refund
        return
    payment.refund_attempts += 1
    payment.refund_requested_at = timezone.now()
    try:
        if not payment.razorpay_payment_id:
            raise ValueError("Missing Razorpay payment id")
        refund = _razorpay_client().payment.refund(  # type: ignore
            payment.razorpay_payment_id,
            {"amount": int(payment.amount * 100)},
        )
        payment.razorpay_refund_id = refund.get("id", "")
        payment.refund_status = refund.get("status", "pending")
        payment.refund_amount = payment.amount
        payment.refund_error = ""
        payment.refund_processed_at = timezone.now()
        payment.status = "refunded"
    except Exception as exc:
        logger.warning("Refund failed for payment %s: %s", payment.pk, exc)
        payment.refund_status = "failed"
        payment.refund_error = str(exc)[:500]
        payment.status = "refund_pending"  # an admin must refund it manually
    payment.save()


def _confirm_payment(payment, payment_id, signature=""):
    """
    Turn a verified payment into a confirmed booking.
    Safe to call any number of times (browser + webhook): it never creates a
    second booking, it only updates the one existing booking row.
    Returns "confirmed", "already" or "refunded".
    """
    with transaction.atomic():
        payment = (
            Payment.objects.select_for_update()
            .select_related("booking")
            .get(pk=payment.pk)
        )
        if payment.status in ("paid", "refunded", "refund_pending"):
            return "already"

        payment.razorpay_payment_id = payment_id
        if signature:
            payment.razorpay_signature = signature
        booking = payment.booking

        if booking.status == "confirmed":
            payment.status = "paid"
            payment.save()
            return "already"

        if booking.status == "pending":
            payment.status = "paid"
            booking.status = "confirmed"
            booking.save()
            payment.save()
            booking_id = booking.id
            # runs only after the database commit, and only for a new confirmation
            transaction.on_commit(lambda: _queue_ticket_email(booking_id))
            return "confirmed"

        # Booking was cancelled/expired before the money arrived.
        payment.status = "paid_after_expiry"
        payment.save()

    _refund(payment)
    return "refunded"


@login_required
@require_POST
def verify_payment(request, booking_id):
    """Called by the browser after the Razorpay popup succeeds."""
    booking = get_object_or_404(Booking, id=booking_id, user=request.user)
    payment = get_object_or_404(Payment, booking=booking)

    data = {
        "razorpay_order_id": request.POST.get("razorpay_order_id", ""),
        "razorpay_payment_id": request.POST.get("razorpay_payment_id", ""),
        "razorpay_signature": request.POST.get("razorpay_signature", ""),
    }

    try:
        if data["razorpay_order_id"] != payment.razorpay_order_id:
            raise ValueError("order mismatch")
        _razorpay_client().utility.verify_payment_signature(data)  # type: ignore
    except Exception:
        if payment.status != "paid":
            payment.status = "failed"
            payment.save()
            if booking.status == "pending":
                _cancel(booking)  # failed payment releases the seats
        messages.error(request, "Payment could not be verified. Your seats were released.")
        return redirect("seat_select", show_id=booking.show_id)

    result = _confirm_payment(
        payment, data["razorpay_payment_id"], data["razorpay_signature"]
    )

    if result == "refunded":
        messages.warning(
            request,
            "Your seat hold expired before the payment completed. "
            "The amount is being refunded. Please book again.",
        )
        return redirect("seat_select", show_id=booking.show_id)

    messages.success(request, "Payment successful. Your booking is confirmed!")
    return redirect("my_bookings")


@login_required
@require_POST
def payment_cancel(request, booking_id):
    """The user closed the payment popup (or it failed). Release the seats."""
    booking = get_object_or_404(Booking, id=booking_id, user=request.user)
    payment = Payment.objects.filter(booking=booking).first()

    already_paid = payment is not None and payment.status == "paid"
    if booking.status == "pending" and not already_paid:
        if payment:
            payment.status = (
                "failed" if request.POST.get("reason") == "failed" else "cancelled"
            )
            payment.save()
        _cancel(booking)
        messages.warning(request, "Payment was not completed. Your seats were released.")

    return redirect("seat_select", show_id=booking.show_id)


@csrf_exempt
@require_POST
def razorpay_webhook(request):
    """Server-to-server notification from Razorpay (verified by HMAC signature)."""
    secret = settings.RAZORPAY_WEBHOOK_SECRET
    if not secret:
        return HttpResponse("webhook secret not configured", status=500)

    signature = request.headers.get("X-Razorpay-Signature", "")
    expected = hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return HttpResponse("invalid signature", status=400)

    try:
        event = json.loads(request.body)
    except ValueError:
        return HttpResponse("bad json", status=400)

    name = event.get("event")
    entity = event.get("payload", {}).get("payment", {}).get("entity", {})
    order_id = entity.get("order_id")
    payment_id = entity.get("id", "")

    payment = (
        Payment.objects.filter(razorpay_order_id=order_id).first() if order_id else None
    )

    if payment:
        if name in ("payment.captured", "order.paid"):
            _confirm_payment(payment, payment_id)
        elif name == "payment.failed" and payment.status in ("created", "failed"):
            payment.status = "failed"
            payment.razorpay_payment_id = payment_id
            payment.save()

    return HttpResponse("ok")  # always 200 for a valid signature so Razorpay stops retrying


@login_required
def profile(request):
    payments = (
        Payment.objects.filter(booking__user=request.user)
        .select_related("booking__show__movie")
        .order_by("-created_at")
    )
    bookings = (
        Booking.objects.filter(user=request.user)
        .select_related("show__movie", "show__theater__city")
        .order_by("-booked_at")
    )
    stats = payments.filter(status="paid").aggregate(spent=Sum("amount"), paid=Count("id"))

    return render(request, "movies/profile.html", {
        "payments": payments,
        "bookings": bookings,
        "stats": stats,
    })


# =====================================
# MY BOOKINGS, CANCEL, TICKET
# =====================================

@login_required
def my_bookings(request):
    bookings = list(
        Booking.objects.filter(user=request.user)
        .select_related("show__movie", "show__theater__city")
        .order_by("-booked_at")
    )

    seat_map = {}
    for bid, label in BookedSeat.objects.filter(
        booking__in=bookings
    ).values_list("booking_id", "seat_label"):
        seat_map.setdefault(bid, []).append(label)

    for booking in bookings:
        booking.seat_labels = sorted(seat_map.get(booking.id, []))  # type: ignore
        booking.can_cancel = _can_cancel_confirmed(booking)

    return render(request, "movies/my_bookings.html", {"bookings": bookings})


CANCEL_BEFORE_HOURS = 2  # a confirmed booking can be cancelled until 2 hours before the show


def _show_start(show):
    return timezone.make_aware(datetime.combine(show.show_date, show.show_time))


def _can_cancel_confirmed(booking):
    return booking.status == "confirmed" and (
        _show_start(booking.show) - timedelta(hours=CANCEL_BEFORE_HOURS) > timezone.now()
    )


@login_required
@require_POST
def cancel_booking(request, booking_id):
    booking = get_object_or_404(
        Booking.objects.select_related("show"), id=booking_id, user=request.user
    )

    if booking.status == "cancelled":
        return redirect("my_bookings")

    if booking.status == "confirmed":
        if not _can_cancel_confirmed(booking):
            messages.error(
                request,
                f"Too late to cancel: bookings close {CANCEL_BEFORE_HOURS} hours before the show.",
            )
            return redirect("my_bookings")
        with transaction.atomic():
            booking = Booking.objects.select_for_update().get(pk=booking.pk)
            if booking.status != "confirmed":  # double click / second tab
                return redirect("my_bookings")
            _cancel(booking)  # frees the seats
        payment = Payment.objects.filter(booking_id=booking.pk, status="paid").first()
        if payment:
            _refund(payment)
            if payment.status == "refunded":
                messages.success(request, "Booking cancelled. Your refund has been started.")
            else:
                messages.warning(
                    request,
                    "Booking cancelled. The refund could not be sent right now; "
                    "it is marked pending and will be processed by our team.",
                )
        else:
            messages.success(request, "Booking cancelled.")
        return redirect("my_bookings")

    _cancel(booking)  # pending: just release the held seats
    return redirect("my_bookings")


@login_required
def ticket(request, booking_id):
    booking = get_object_or_404(
        Booking.objects.select_related("show__movie", "show__theater__city"),
        id=booking_id,
        user=request.user,
        status="confirmed",
    )
    seats = sorted(
        BookedSeat.objects.filter(booking=booking).values_list("seat_label", flat=True),
        key=seat_sort_key,
    )
    return render(request, "movies/ticket.html", {
        "booking": booking,
        "seats": seats,
        "qr_text": ticket_qr_text(booking, seats),
    })


@login_required
def ticket_pdf(request, booking_id):
    """Download the PDF ticket (owner only, confirmed bookings only)."""
    booking = get_object_or_404(
        Booking, id=booking_id, user=request.user, status="confirmed"
    )
    response = HttpResponse(build_ticket_pdf(booking.id), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="ticket-{booking.id}.pdf"'
    return response


@login_required
@require_POST
def email_ticket(request, booking_id):
    """Send the PDF ticket to the user's email again (runs in the background)."""
    booking = get_object_or_404(
        Booking, id=booking_id, user=request.user, status="confirmed"
    )
    to_email = ticket_recipient(request.user)
    if not to_email:
        messages.error(request, "No email address on your account. Download the PDF instead.")
    elif _queue_ticket_email(booking.id, force=True):
        messages.success(request, f"Your ticket is being emailed to {to_email}.")
    else:
        messages.error(request, "The email service is busy right now. You can still download the PDF.")
    return redirect("my_bookings")