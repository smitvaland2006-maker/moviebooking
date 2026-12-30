from datetime import date, time, timedelta
from smtplib import SMTPException
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import BookedSeat, Booking, City, Movie, Payment, Show, Theater
from .tasks import send_ticket_email
from .tickets import build_ticket_pdf
from .views import _confirm_payment


def run_task(*args):
    """Run the Celery task right now, inside this process (no Redis needed)."""
    return send_ticket_email.apply(args=list(args))  # type: ignore


class TicketBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("buyer@example.com", password="x")
        self.other = User.objects.create_user("other@example.com", password="x")
        city = City.objects.create(name="Ahmedabad")
        theater = Theater.objects.create(name="Mango Cinema", city=city)
        movie = Movie.objects.create(
            title="Doomsday", release_date=date(2027, 1, 1),
            duration_minutes=135, age_certification="UA",
        )
        self.show = Show.objects.create(
            movie=movie, theater=theater, screen="Screen 3",
            show_date=date(2027, 1, 20), show_time=time(18, 30),
        )
        self.booking = Booking.objects.create(
            user=self.user, show=self.show, status="confirmed", total_amount=400
        )
        BookedSeat.objects.create(booking=self.booking, show=self.show, seat_label="C7")
        BookedSeat.objects.create(booking=self.booking, show=self.show, seat_label="C10")
        self.payment = Payment.objects.create(
            booking=self.booking, razorpay_order_id="order_X1",
            razorpay_payment_id="pay_ABC123", amount=400, status="paid",
        )


class PdfTests(TicketBase):
    def test_pdf_contains_every_required_detail(self):
        pdf = build_ticket_pdf(self.booking.id)
        self.assertTrue(pdf.startswith(b"%PDF"))
        for text in [b"Doomsday", b"Mango Cinema", b"Ahmedabad", b"Screen 3", b"C7, C10",
                     b"#%d" % self.booking.id, b"pay_ABC123", b"06:30 PM", b"20 Jan 2027", b"Rs. 400"]:
            self.assertIn(text, pdf)
        self.assertIn(b"/Subtype /Image", pdf)  # the QR code

    def test_pdf_without_payment_record_still_builds(self):
        self.payment.delete()
        self.assertTrue(build_ticket_pdf(Booking.objects.get(pk=self.booking.pk).id).startswith(b"%PDF"))

    def test_download_only_for_owner_and_confirmed(self):
        url = reverse("ticket_pdf", args=[self.booking.id])
        self.assertEqual(self.client.get(url).status_code, 302)            # not logged in
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)            # someone else's ticket
        self.client.force_login(self.user)
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertIn(f'filename="ticket-{self.booking.id}.pdf"', r["Content-Disposition"])
        self.assertTrue(r.content.startswith(b"%PDF"))
        Booking.objects.filter(pk=self.booking.pk).update(status="pending")
        self.assertEqual(self.client.get(url).status_code, 404)            # unpaid booking


class EmailTaskTests(TicketBase):
    def test_email_has_pdf_attachment_and_is_sent_once(self):
        self.assertEqual(run_task(self.booking.id).get(), "sent")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["buyer@example.com"])   # username used as email
        self.assertIn("Doomsday", message.subject)
        name, content, mimetype = message.attachments[0]
        self.assertEqual((name, mimetype), (f"ticket-{self.booking.id}.pdf", "application/pdf"))
        self.assertTrue(content.startswith(b"%PDF"))
        self.booking.refresh_from_db()
        self.assertIsNotNone(self.booking.ticket_emailed_at)

        # running it again (retry / duplicate callback) sends nothing new
        self.assertEqual(run_task(self.booking.id).get(), "skipped: already sent")
        self.assertEqual(len(mail.outbox), 1)
        # 'Email me' pressed again right away is ignored (60 second cooldown)
        self.assertEqual(run_task(self.booking.id, True).get(), "skipped: already sent")
        self.assertEqual(len(mail.outbox), 1)
        # after the cooldown, 'Email me' sends a fresh copy
        Booking.objects.filter(pk=self.booking.pk).update(ticket_emailed_at=timezone.now() - timedelta(minutes=5))
        run_task(self.booking.id, True)
        self.assertEqual(len(mail.outbox), 2)

    def test_unconfirmed_booking_gets_no_email(self):
        Booking.objects.filter(pk=self.booking.pk).update(status="cancelled")
        self.assertIn("skipped", run_task(self.booking.id).get())
        self.assertEqual(len(mail.outbox), 0)

    def test_failed_send_is_retried_with_backoff(self):
        self.assertEqual(send_ticket_email.max_retries, 5)
        self.assertTrue(send_ticket_email.retry_backoff)
        with mock.patch("movies.tasks.EmailMessage.send", side_effect=SMTPException("smtp down")) as send:
            result = run_task(self.booking.id)
        self.assertTrue(result.failed())
        self.assertEqual(send.call_count, 6)          # first try + 5 retries
        self.booking.refresh_from_db()
        self.assertIsNone(self.booking.ticket_emailed_at)   # not marked sent


class BookingNeverWaitsTests(TicketBase):
    def setUp(self):
        super().setUp()
        Booking.objects.filter(pk=self.booking.pk).update(status="pending")
        Payment.objects.filter(pk=self.payment.pk).update(status="created", razorpay_payment_id="")
        self.payment.refresh_from_db()

    def test_confirmation_queues_exactly_one_email(self):
        with mock.patch("movies.views.send_ticket_email.apply_async") as queued:
            with self.captureOnCommitCallbacks(execute=True):  # type: ignore
                self.assertEqual(_confirm_payment(self.payment, "pay_1"), "confirmed")
                self.assertEqual(_confirm_payment(self.payment, "pay_1"), "already")   # duplicate callback
        queued.assert_called_once()
        self.assertEqual(queued.call_args.kwargs["args"], [self.booking.id, False])

    def test_booking_confirmed_even_if_redis_is_down(self):
        with mock.patch("movies.views.send_ticket_email.apply_async", side_effect=ConnectionError("redis down")):
            with self.assertLogs("movies.views", level="WARNING"):
                with self.captureOnCommitCallbacks(execute=True):  # type: ignore
                    result = _confirm_payment(self.payment, "pay_1")
        self.assertEqual(result, "confirmed")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "confirmed")

    def test_email_me_button(self):
        Booking.objects.filter(pk=self.booking.pk).update(status="confirmed")
        self.client.force_login(self.user)
        url = reverse("email_ticket", args=[self.booking.id])
        with mock.patch("movies.views.send_ticket_email.apply_async") as queued:
            self.client.post(url)
        self.assertEqual(queued.call_args.kwargs["args"], [self.booking.id, True])
        with mock.patch("movies.views.send_ticket_email.apply_async", side_effect=ConnectionError):
            with self.assertLogs("movies.views", level="WARNING"):
                r = self.client.post(url, follow=True)
        self.assertEqual(r.status_code, 200)            # no crash when the queue is down
        self.assertEqual(self.client.get(url).status_code, 405)   # POST only