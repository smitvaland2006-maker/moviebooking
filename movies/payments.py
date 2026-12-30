import hashlib, hmac, json
from datetime import date, time, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import BookedSeat, Booking, City, Movie, Payment, Show, Theater
from .views import _confirm_payment, _release_expired

SECRET = "whsec_test"


def sign(body: bytes) -> str:
    return hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


@override_settings(RAZORPAY_WEBHOOK_SECRET=SECRET)
class PaymentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("u1", password="x")
        city = City.objects.create(name="Ahmedabad")
        theater = Theater.objects.create(name="Test Cinema", city=city)
        movie = Movie.objects.create(title="Test", release_date=date(2027, 1, 1))
        self.show = Show.objects.create(
            movie=movie, theater=theater, show_date=date(2027, 1, 2), show_time=time(18, 0)
        )
        self.booking = Booking.objects.create(user=self.user, show=self.show, total_amount=400)
        BookedSeat.objects.create(booking=self.booking, show=self.show, seat_label="A1")
        BookedSeat.objects.create(booking=self.booking, show=self.show, seat_label="A2")
        self.payment = Payment.objects.create(
            booking=self.booking, razorpay_order_id="order_1", amount=400
        )

    def post_webhook(self, event, order_id="order_1", pay_id="pay_1", signature=None):
        body = json.dumps({
            "event": event,
            "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id}}},
        }).encode()
        return self.client.post(
            reverse("razorpay_webhook"), data=body, content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=sign(body) if signature is None else signature,
        )

    def test_webhook_rejects_bad_signature(self):
        r = self.post_webhook("payment.captured", signature="wrong")
        self.assertEqual(r.status_code, 400)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "pending")

    def test_webhook_confirms_booking(self):
        r = self.post_webhook("payment.captured")
        self.assertEqual(r.status_code, 200)
        self.booking.refresh_from_db(); self.payment.refresh_from_db()
        self.assertEqual(self.booking.status, "confirmed")
        self.assertEqual(self.payment.status, "paid")
        self.assertEqual(self.payment.razorpay_payment_id, "pay_1")

    def test_duplicate_confirmations_create_no_duplicates(self):
        for _ in range(3):
            self.post_webhook("payment.captured")
        _confirm_payment(self.payment, "pay_1", "sig")
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(BookedSeat.objects.count(), 2)
        self.assertEqual(Booking.objects.get().status, "confirmed")

    def test_failed_webhook_marks_failed_but_later_success_still_works(self):
        self.post_webhook("payment.failed")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, "failed")
        self.post_webhook("payment.captured")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "confirmed")

    def test_failed_webhook_cannot_undo_paid(self):
        self.post_webhook("payment.captured")
        self.post_webhook("payment.failed")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, "paid")

    def test_payment_after_expiry_is_refunded_not_booked(self):
        Booking.objects.filter(pk=self.booking.pk).update(
            booked_at=timezone.now() - timedelta(minutes=5)
        )
        _release_expired(self.show)  # hold expired, seats freed
        self.assertEqual(BookedSeat.objects.count(), 0)
        with mock.patch("movies.views._razorpay_client") as client:
            client.return_value.payment.refund.return_value = {"id": "rfnd_1", "status": "processed"}
            result = _confirm_payment(self.payment, "pay_late")
        self.assertEqual(result, "refunded")
        client.return_value.payment.refund.assert_called_once_with("pay_late", {"amount": 40000})
        self.booking.refresh_from_db(); self.payment.refresh_from_db()
        self.assertEqual(self.booking.status, "cancelled")
        self.assertEqual(self.payment.status, "refunded")
        self.assertEqual(self.payment.razorpay_refund_id, "rfnd_1")

    def test_cancel_view_releases_seats(self):
        self.client.force_login(self.user)
        self.client.post(reverse("payment_cancel", args=[self.booking.id]), {"reason": "failed"})
        self.booking.refresh_from_db(); self.payment.refresh_from_db()
        self.assertEqual(self.booking.status, "cancelled")
        self.assertEqual(self.payment.status, "failed")
        self.assertEqual(BookedSeat.objects.count(), 0)

    def test_cancel_view_cannot_cancel_paid_booking(self):
        self.post_webhook("payment.captured")
        self.client.force_login(self.user)
        self.client.post(reverse("payment_cancel", args=[self.booking.id]))
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "confirmed")
        self.assertEqual(BookedSeat.objects.count(), 2)

    def test_bad_signature_in_verify_view_releases_seats(self):
        self.client.force_login(self.user)
        self.client.post(reverse("verify_payment", args=[self.booking.id]), {
            "razorpay_order_id": "order_1", "razorpay_payment_id": "p", "razorpay_signature": "bad",
        })
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "cancelled")
        self.assertEqual(BookedSeat.objects.count(), 0)