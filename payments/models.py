from django.db import models
from django.conf import settings

class Booking(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    status = models.CharField(max_length=20, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
  

    def release_seats(self):
         self.status = 'cancelled'
         self.save()
         Seat.objects.filter(booking=self).update(status='available', booking=None)



class Payment(models.Model):
    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name='payment')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    razorpay_order_id = models.CharField(max_length=100, unique=True)
    razorpay_payment_id = models.CharField(max_length=100, blank=True, null=True)
    razorpay_signature = models.CharField(max_length=255, blank=True, null=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, default='created')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

class Seat(models.Model):
    STATUS_CHOICES = [
        ('available', 'Available'),
        ('held', 'Held'),
        ('booked', 'Booked'),
    ]
    theater_name = models.CharField(max_length=100)
    screen_number = models.PositiveIntegerField()
    seat_number = models.CharField(max_length=10)       # e.g. "A1", "B12"
    show_datetime = models.DateTimeField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='available')
    booking = models.ForeignKey(
        'Booking', on_delete=models.SET_NULL, null=True, blank=True, related_name='seats'
    )

    class Meta:
        unique_together = ('theater_name', 'screen_number', 'seat_number', 'show_datetime')

    def __str__(self):
        return f"{self.theater_name} - {self.seat_number} ({self.show_datetime})"