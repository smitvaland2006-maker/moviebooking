"""
Staff-only analytics dashboard.

Every number is computed by the database with aggregations (COUNT / SUM / GROUP BY),
never by looping over bookings in Python, so it stays fast with 100,000+ bookings.
"""
import csv
import re
from typing import Any
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import wraps

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import (
    Coalesce,
    ExtractHour,
    TruncDate,
    TruncMonth,
    TruncWeek,
    TruncYear,
)
from django.http import Http404, StreamingHttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from .models import BookedSeat, Booking, Payment, Show
from .views import ALL_SEATS

SEATS_PER_SHOW = len(ALL_SEATS)  # 8 rows x 10 seats = 80
GROUPS = {"day": TruncDate, "week": TruncWeek, "month": TruncMonth, "year": TruncYear}
MAX_RANGE_DAYS = 366 * 5
ZERO = Value(Decimal("0"), output_field=DecimalField(max_digits=14, decimal_places=2))


# ------------------------------------------------------------------ access control

def staff_required(view):
    """Anonymous -> login page. Logged in but not staff -> 403."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('login')}?next={request.get_full_path()}")
        if not (request.user.is_active and request.user.is_staff):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapper


# ------------------------------------------------------------------ date range

class Params:
    """The selected date range and grouping, parsed safely from the query string."""

    def __init__(self, get):
        today = timezone.localdate()
        end = _parse_date(get.get("end")) or today
        start = _parse_date(get.get("start")) or end - timedelta(days=29)
        if start > end:
            start, end = end, start
        if (end - start).days > MAX_RANGE_DAYS:
            start = end - timedelta(days=MAX_RANGE_DAYS)

        self.today = today
        self.start, self.end = start, end
        self.days = (end - start).days + 1
        group = get.get("group")
        if group not in GROUPS:
            group = "day" if self.days <= 62 else "week" if self.days <= 270 else "month"
        self.group = group
        # [start_dt, end_dt) in the local timezone
        self.start_dt = timezone.make_aware(datetime.combine(start, time.min))
        self.end_dt = timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min))
        # occupancy is only meaningful for shows that have already happened
        self.occ_end = min(end, today)
        self.preset = self.days if end == today and self.days in (7, 30, 90, 365) else None

    @property
    def query(self):
        return f"start={self.start:%Y-%m-%d}&end={self.end:%Y-%m-%d}&group={self.group}"


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _as_date(value):
    return value.date() if isinstance(value, datetime) else value


def _periods(p):
    """Every period start between start and end, so quiet periods show as zero."""
    out, d = [], p.start
    if p.group == "day":
        while d <= p.end:
            out.append(d)
            d += timedelta(days=1)
    elif p.group == "week":
        d = p.start - timedelta(days=p.start.weekday())  # Monday
        while d <= p.end:
            out.append(d)
            d += timedelta(days=7)
    elif p.group == "month":
        d = p.start.replace(day=1)
        while d <= p.end:
            out.append(d)
            d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    else:
        for year in range(p.start.year, p.end.year + 1):
            out.append(date(year, 1, 1))
    return out


def _label(d, group):
    return {"day": f"{d:%d %b}", "week": f"{d:%d %b}", "month": f"{d:%b %Y}", "year": f"{d:%Y}"}[group]


def _series(rows, p, fields):
    """Turn grouped DB rows into aligned lists, filling empty periods with 0."""
    by_period = {_as_date(r["period"]): r for r in rows}
    periods = _periods(p)
    out: dict[str, Any] = {"labels": [_label(d, p.group) for d in periods]}
    for f in fields:
        out[f] = [float(by_period[d][f]) if d in by_period and by_period[d][f] is not None else 0
                  for d in periods]
    return out


def _sum(field, **kw):
    return Coalesce(Sum(field, **kw), ZERO)


def _pct(part, whole):
    return round(100 * part / whole, 1) if whole else 0.0


# ------------------------------------------------------------------ metrics (one function = a few queries)

def booking_counts(p):
    return Booking.objects.filter(booked_at__gte=p.start_dt, booked_at__lt=p.end_dt).aggregate(
        total=Count("id"),
        confirmed=Count("id", filter=Q(status="confirmed")),
        cancelled=Count("id", filter=Q(status="cancelled")),
        pending=Count("id", filter=Q(status="pending")),
    )


def payment_stats(p):
    return Payment.objects.filter(created_at__gte=p.start_dt, created_at__lt=p.end_dt).aggregate(
        revenue=_sum("amount", filter=Q(status="paid")),
        paid=Count("id", filter=Q(status="paid")),
        refunded_amount=_sum("amount", filter=Q(status="refunded")),
        refunded=Count("id", filter=Q(status="refunded")),
        refund_pending_amount=_sum("amount", filter=Q(status="refund_pending")),
        refund_pending=Count("id", filter=Q(status="refund_pending")),
        failed=Count("id", filter=Q(status__in=("failed", "cancelled"))),
        total=Count("id"),
    )


def revenue_series(p):
    rows = (
        Payment.objects.filter(status="paid", created_at__gte=p.start_dt, created_at__lt=p.end_dt)
        .annotate(period=GROUPS[p.group]("created_at"))
        .values("period")
        .annotate(revenue=Sum("amount"), orders=Count("id"))
        .order_by("period")
    )
    return _series(rows, p, ["revenue", "orders"])


def booking_trend(p):
    rows = (
        Booking.objects.filter(booked_at__gte=p.start_dt, booked_at__lt=p.end_dt)
        .annotate(period=GROUPS[p.group]("booked_at"))
        .values("period")
        .annotate(
            confirmed=Count("id", filter=Q(status="confirmed")),
            cancelled=Count("id", filter=Q(status="cancelled")),
        )
        .order_by("period")
    )
    return _series(rows, p, ["confirmed", "cancelled"])


def user_growth(p):
    rows = (
        User.objects.filter(date_joined__gte=p.start_dt, date_joined__lt=p.end_dt)
        .annotate(period=GROUPS[p.group]("date_joined"))
        .values("period")
        .annotate(new=Count("id"))
        .order_by("period")
    )
    data: dict[str, Any] = _series(rows, p, ["new"])
    total = User.objects.filter(date_joined__lt=p.start_dt).count()
    cumulative = []
    for n in data["new"]:
        total += int(n)
        cumulative.append(total)
    data["total"] = cumulative
    data["total_now"] = User.objects.count()
    return data


def top_movies(p, limit=10):
    return list(
        Booking.objects.filter(status="confirmed", booked_at__gte=p.start_dt, booked_at__lt=p.end_dt)
        .values("show__movie__title")
        .annotate(bookings=Count("id"), revenue=_sum("total_amount"))
        .order_by("-bookings", "show__movie__title")[:limit]
    )


def occupancy(p):
    """Seats sold / seats available, per theater, for shows that have already run."""
    if p.start > p.occ_end:
        return {"rows": [], "overall": 0.0, "shows": 0, "seats": 0}

    shows = {
        r["theater"]: r
        for r in Show.objects.filter(
            show_date__gte=p.start, show_date__lte=p.occ_end, theater__isnull=False
        )
        .values("theater", "theater__name", "theater__city__name")
        .annotate(shows=Count("id"))
    }
    seats = dict(
        BookedSeat.objects.filter(
            booking__status="confirmed",
            show__show_date__gte=p.start,
            show__show_date__lte=p.occ_end,
            show__theater__isnull=False,
        )
        .values_list("show__theater")
        .annotate(n=Count("id"))
    )

    rows, total_shows, total_seats = [], 0, 0
    for theater_id, r in shows.items():
        sold = seats.get(theater_id, 0)
        total_shows += r["shows"]
        total_seats += sold
        rows.append({
            "theater": r["theater__name"],
            "city": r["theater__city__name"],
            "shows": r["shows"],
            "seats": sold,
            "occupancy": _pct(sold, r["shows"] * SEATS_PER_SHOW),
        })
    rows.sort(key=lambda r: (-r["occupancy"], r["theater"]))
    return {
        "rows": rows,
        "overall": _pct(total_seats, total_shows * SEATS_PER_SHOW),
        "shows": total_shows,
        "seats": total_seats,
    }


def top_theaters(p, limit=10):
    return list(
        Booking.objects.filter(
            status="confirmed", booked_at__gte=p.start_dt, booked_at__lt=p.end_dt,
            show__theater__isnull=False,
        )
        .values("show__theater__name", "show__theater__city__name")
        .annotate(bookings=Count("id"), revenue=_sum("total_amount"))
        .order_by("-revenue", "show__theater__name")[:limit]
    )


def peak_hours(p):
    """Bookings by the hour customers booked, and seats sold by show start hour."""
    booked = [0] * 24
    for r in (
        Booking.objects.filter(status="confirmed", booked_at__gte=p.start_dt, booked_at__lt=p.end_dt)
        .annotate(h=ExtractHour("booked_at"))
        .values("h")
        .annotate(n=Count("id"))
    ):
        booked[r["h"]] = r["n"]

    shows = [0] * 24
    for r in (
        BookedSeat.objects.filter(
            booking__status="confirmed", show__show_date__gte=p.start, show__show_date__lte=p.end
        )
        .annotate(h=ExtractHour("show__show_time"))
        .values("h")
        .annotate(n=Count("id"))
    ):
        shows[r["h"]] = r["n"]

    labels = [f"{(h % 12) or 12} {'AM' if h < 12 else 'PM'}" for h in range(24)]
    peak = max(range(24), key=lambda h: booked[h]) if any(booked) else None
    return {
        "labels": labels, "booked": booked, "shows": shows,
        "peak_label": f"{labels[peak]} - {labels[(peak + 1) % 24]}" if peak is not None else "-",
    }


METRICS = {
    "booking_counts": booking_counts,
    "payment_stats": payment_stats,
    "revenue_series": revenue_series,
    "booking_trend": booking_trend,
    "user_growth": user_growth,
    "top_movies": top_movies,
    "top_theaters": top_theaters,
    "occupancy": occupancy,
    "peak_hours": peak_hours,
}


def build(p):
    return {name: fn(p) for name, fn in METRICS.items()}


# ------------------------------------------------------------------ formatting

def inr(value):
    """12345678.5 -> '₹1,23,45,679' (Indian digit grouping)."""
    n = int(round(float(value)))
    digits = str(abs(n))
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        digits = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head) + "," + tail
    return ("-" if n < 0 else "") + "₹" + digits


# ------------------------------------------------------------------ the page

@staff_required
def dashboard(request):
    p = Params(request.GET)
    d = build(p)
    bc, ps, occ = d["booking_counts"], d["payment_stats"], d["occupancy"]

    revenue = ps["revenue"]
    paid, refunded = ps["paid"], ps["refunded"]
    new_users = int(sum(d["user_growth"]["new"]))

    presets = []
    for days in (7, 30, 90, 365):
        s = p.today - timedelta(days=days - 1)
        presets.append((days, f"?start={s:%Y-%m-%d}&end={p.today:%Y-%m-%d}", p.preset == days))

    context = {
        "p": p,
        "presets": presets,
        "groups": list(GROUPS),
        "exports": EXPORT_LINKS,
        "tiles": [
            (f"{bc['total']:,}", "Bookings"),
            (f"{bc['confirmed']:,}", "Confirmed"),
            (f"{bc['cancelled']:,}", "Cancelled / expired"),
            (f"{occ['overall']}%", "Theater occupancy"),
        ],
        "kpi": {
            "revenue": inr(revenue),
            "paid_orders": paid,
            "avg_order": inr(revenue / paid) if paid else inr(0),
            "bookings": bc["total"],
            "confirmed": bc["confirmed"],
            "cancelled": bc["cancelled"],
            "pending": bc["pending"],
            "occupancy": occ["overall"],
            "occupancy_shows": occ["shows"],
            "new_users": new_users,
            "total_users": d["user_growth"]["total_now"],
            "peak_hour": d["peak_hours"]["peak_label"],
            "cancellation_rate": _pct(refunded, paid + refunded),
            "refunded": refunded,
            "refunded_amount": inr(ps["refunded_amount"]),
            "refund_pending": ps["refund_pending"],
            "refund_pending_amount": inr(ps["refund_pending_amount"]),
            "failure_rate": _pct(ps["failed"], ps["total"]),
            "failed": ps["failed"],
            "payments": ps["total"],
        },
        "top_movies": [
            {**m, "revenue": inr(m["revenue"])} for m in d["top_movies"]
        ],
        "top_theaters": [
            {**t, "revenue": inr(t["revenue"])} for t in d["top_theaters"]
        ],
        "occupancy_rows": occ["rows"][:12],
        "occupancy_total_rows": len(occ["rows"]),
        "charts": {
            "revenue": d["revenue_series"],
            "trend": d["booking_trend"],
            "users": d["user_growth"],
            "hours": d["peak_hours"],
            "occupancy": {
                "labels": [f"{r['theater']}" for r in occ["rows"][:12]],
                "values": [r["occupancy"] for r in occ["rows"][:12]],
            },
            "group": p.group,
        },
    }
    return render(request, "movies/dashboard.html", context)


# ------------------------------------------------------------------ CSV export

class _Echo:
    def write(self, value):
        return value


def _safe(value):
    """Stop spreadsheet formula injection (a title like '=HYPERLINK(...)')."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _local(dt):
    return timezone.localtime(dt).strftime("%Y-%m-%d %H:%M") if dt else ""


def _rows_bookings(p):
    yield ["booking_id", "user", "movie", "theater", "city", "screen", "show_date", "show_time",
           "seats", "amount", "status", "payment_status", "booked_at"]
    qs = (
        Booking.objects.filter(booked_at__gte=p.start_dt, booked_at__lt=p.end_dt)
        .annotate(seat_count=Count("seats"))
        .order_by("booked_at", "id")
        .values_list(
            "id", "user__username", "show__movie__title", "show__theater__name",
            "show__theater__city__name", "show__screen", "show__show_date", "show__show_time",
            "seat_count", "total_amount", "status", "payment__status", "booked_at",
        )
    )
    for row in qs.iterator(chunk_size=2000):
        (bid, user, movie, theater, city, screen, sdate, stime, seats, amount, status, pstatus, booked) = row
        yield [bid, user, movie, theater or "", city or "", screen, sdate, f"{stime:%H:%M}",
               seats, amount, status, pstatus or "", _local(booked)]


def _rows_revenue(p):
    data = revenue_series(p)
    yield [f"period_start_{p.group}", "revenue", "paid_orders"]
    for label, revenue, orders in zip(data["labels"], data["revenue"], data["orders"]):
        yield [label, f"{revenue:.2f}", int(orders)]


def _rows_trend(p):
    data = booking_trend(p)
    yield [f"period_start_{p.group}", "confirmed", "cancelled_or_expired"]
    for label, c, x in zip(data["labels"], data["confirmed"], data["cancelled"]):
        yield [label, int(c), int(x)]


def _rows_movies(p):
    yield ["movie", "confirmed_bookings", "ticket_sales"]
    for m in top_movies(p, limit=1000):
        yield [m["show__movie__title"], m["bookings"], m["revenue"]]


def _rows_theaters(p):
    sales = {(t["show__theater__name"], t["show__theater__city__name"]): t for t in top_theaters(p, limit=1000)}
    occ = occupancy(p)
    yield ["theater", "city", "confirmed_bookings", "ticket_sales", "shows_run", "seats_sold", "occupancy_percent"]
    for r in occ["rows"]:
        s = sales.get((r["theater"], r["city"]), {})
        yield [r["theater"], r["city"], s.get("bookings", 0), s.get("revenue", 0),
               r["shows"], r["seats"], r["occupancy"]]


def _rows_users(p):
    data = user_growth(p)
    yield [f"period_start_{p.group}", "new_users", "total_users"]
    for label, n, total in zip(data["labels"], data["new"], data["total"]):
        yield [label, int(n), total]


REPORTS = {
    "bookings": _rows_bookings,
    "revenue": _rows_revenue,
    "trends": _rows_trend,
    "movies": _rows_movies,
    "theaters": _rows_theaters,
    "users": _rows_users,
}


EXPORT_LINKS = [
    ("bookings", "All bookings"), ("revenue", "Revenue"), ("trends", "Booking trends"),
    ("movies", "Movies"), ("theaters", "Theaters and occupancy"), ("users", "User growth"),
]


@staff_required
def export_csv(request):
    report = request.GET.get("report", "bookings")
    if report not in REPORTS:
        raise Http404("Unknown report")
    p = Params(request.GET)
    writer = csv.writer(_Echo())

    def stream():
        yield "\ufeff"  # lets Excel open UTF-8 (the rupee sign, names) correctly
        for row in REPORTS[report](p):
            yield writer.writerow([_safe(v) for v in row])

    response = StreamingHttpResponse(stream(), content_type="text/csv; charset=utf-8")  # type: ignore
    response["Content-Disposition"] = (
        f'attachment; filename="{report}_{p.start:%Y%m%d}_{p.end:%Y%m%d}.csv"'
    )
    return response