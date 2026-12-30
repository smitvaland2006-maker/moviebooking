import random
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth.models import User
from django.db import transaction

from movies.models import Booking, Show


class Command(BaseCommand):

    help = "Generate bulk test bookings for performance testing"

    def add_arguments(self, parser):
        parser.add_argument(
            "--count",
            type=int,
            default=100000,
            help="Number of bookings to generate",
        )

        parser.add_argument(
            "--batch-size",
            type=int,
            default=1000,
            help="Number of records inserted per batch",
        )

    def handle(self, *args, **options):

        count = options["count"]
        batch_size = options["batch_size"]

        if count <= 0:
            raise CommandError("Count must be greater than zero.")

        if batch_size <= 0:
            raise CommandError("Batch size must be greater than zero.")

        users = list(User.objects.only("id")) # type: ignore

        shows = list(
            Show.objects.select_related("movie").all()
        )

        if not users:
            raise CommandError(
                "No users found. Create at least one test user first."
            )

        if not shows:
            raise CommandError(
                "No shows found. Create movie shows before generating bookings."
            )

        statuses = ["confirmed", "pending", "cancelled"]

        status_weights = [70, 15, 15]

        self.stdout.write(
            self.style.WARNING(
                f"Generating {count:,} test bookings..."
            )
        )

        created = 0

        try:
            while created < count:

                current_batch = min(
                    batch_size,
                    count - created
                )

                bookings = []

                for _ in range(current_batch):

                    user = random.choice(users)
                    show = random.choice(shows)

                    status = random.choices(
                        statuses,
                        weights=status_weights,
                        k=1
                    )[0]

                    # Random number of seats for price estimation.
                    seat_count = random.randint(1, 4)

                    ticket_price = show.movie.ticket_price

                    total_amount = (
                        ticket_price * Decimal(seat_count)
                    )

                    booking = Booking(
                        user=user,
                        show=show,
                        status=status,
                        total_amount=total_amount,
                        is_watched=(
                            status == "confirmed"
                            and random.choice([True, False])
                        ),
                    )

                    bookings.append(booking)

                with transaction.atomic():

                    Booking.objects.bulk_create(
                        bookings,
                        batch_size=batch_size
                    )

                created += current_batch

                self.stdout.write(
                    f"Progress: {created:,}/{count:,}"
                )

            self.stdout.write(
                self.style.SUCCESS(
                    f"Successfully generated {created:,} test bookings."
                )
            )

        except Exception as error:

            raise CommandError(
                f"Booking generation failed: {error}"
            ) from error