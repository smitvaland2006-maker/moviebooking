"""
One-time cleanup: remove bookings that an old generator script created all at once.

Those bookings all share (almost) the same booked_at time, which shows up on the dashboard
as one huge spike and a fake "peak hour". This command finds the busiest hour among
bookings that do NOT belong to demo users, shows what it found, and deletes them only
after you type "yes".

    python manage.py remove_burst_bookings            # look, then confirm
    python manage.py remove_burst_bookings --dry-run  # only look
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count
from django.db.models.functions import TruncHour

from movies.models import BookedSeat, Booking, Payment

DEMO_PREFIX = "demo_user_"
MIN_BURST = 500  # a real site never gets this many bookings in one hour in this project


class Command(BaseCommand):
    help = "Remove the one-hour burst of bookings left by an old data generator."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **o):
        real = Booking.objects.exclude(user__username__startswith=DEMO_PREFIX)
        top = (
            real.annotate(h=TruncHour("booked_at"))
            .values("h").annotate(n=Count("id")).order_by("-n").first()
        )
        if not top or top["n"] < MIN_BURST:
            self.stdout.write("No burst found. Nothing to remove.")
            return

        start = top["h"]
        end = start + timedelta(hours=1)
        burst = real.filter(booked_at__gte=start, booked_at__lt=end)
        self.stdout.write(f"Busiest hour: {start:%Y-%m-%d %H:%M} UTC with {top['n']:,} bookings.")
        by_status = list(burst.values_list("status").annotate(n=Count("id")))
        self.stdout.write(f"By status: {by_status}")
        users = burst.values("user__username").annotate(n=Count("id")).order_by("-n")[:5]
        self.stdout.write("Top users in that hour: " + ", ".join(f"{u['user__username']} ({u['n']})" for u in users))

        if o["dry_run"]:
            return
        if input("Delete these bookings, their seats and payments? Type yes: ").strip().lower() != "yes":
            self.stdout.write("Cancelled. Nothing deleted.")
            return

        ids = burst.values("id")
        with transaction.atomic():
            BookedSeat.objects.filter(booking__in=ids)._raw_delete("default")
            Payment.objects.filter(booking__in=ids)._raw_delete("default")
            burst._raw_delete("default")
        self.stdout.write(self.style.SUCCESS("Removed."))