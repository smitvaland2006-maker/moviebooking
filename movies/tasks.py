import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMessage
from django.utils import timezone

from .models import Booking
from .tickets import build_ticket_pdf

logger = logging.getLogger(__name__)

# 'Email me' can resend a ticket, but never more than once per minute
RESEND_COOLDOWN = timedelta(seconds=60)


def ticket_recipient(user):
    """Signup only asks for a username, which is often an email address."""
    if user.email:
        return user.email
    return user.username if "@" in user.username else ""


@shared_task(
    bind=True,
    name="movies.send_ticket_email",
    autoretry_for=(Exception,),   # any failure (SMTP down, network...) is retried
    retry_backoff=30,             # wait 30s, 60s, 120s, ... between attempts
    retry_backoff_max=600,
    retry_jitter=True,
       max_retries=0 if settings.CELERY_TASK_ALWAYS_EAGER else 5,
)
def send_ticket_email(self, booking_id, force=False):
    """Email the PDF ticket. Runs in a Celery worker, never in the web request."""
    booking = (
        Booking.objects.select_related("user", "show__movie", "show__theater__city")
        .filter(pk=booking_id, status="confirmed")
        .first()
    )
    if booking is None:
        return "skipped: booking is not confirmed"
    if booking.ticket_emailed_at:
        just_sent = timezone.now() - booking.ticket_emailed_at < RESEND_COOLDOWN
        if not force or just_sent:
            return "skipped: already sent"   # retries, duplicate callbacks and button-mashing never spam

    to_email = ticket_recipient(booking.user)
    if not to_email:
        return "skipped: user has no email address"

    show = booking.show
    message = EmailMessage(
        subject=f"Your ticket for {show.movie.title} (Booking #{booking.id})",
        body=(
            f"Hi {booking.user.username},\n\n"
            f"Your booking is confirmed. Your e-ticket is attached as a PDF.\n\n"
            f"Movie: {show.movie.title}\n"
            f"When: {show.show_date:%a, %d %b %Y} at {show.show_time:%I:%M %p}\n\n"
            f"Show the QR code on the ticket at the entrance. Enjoy the movie!\n\n"
            f"MovieBooking"
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to_email],
    )
    message.attach(f"ticket-{booking.id}.pdf", build_ticket_pdf(booking.id), "application/pdf")
    message.send(fail_silently=False)   # raises on failure -> Celery retries

    Booking.objects.filter(pk=booking.pk).update(ticket_emailed_at=timezone.now())
    logger.info("Ticket email sent for booking %s to %s", booking.id, to_email)
    return "sent"