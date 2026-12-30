"""PDF ticket generation (reportlab + qrcode)."""
import io

import qrcode
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas

from .models import BookedSeat, Booking, Payment

BRAND = colors.HexColor("#f84464")
DARK = colors.HexColor("#0b0d14")
GREY = colors.HexColor("#6b7280")


def seat_sort_key(label):
    return (label[0], int(label[1:]) if label[1:].isdigit() else 0)


def ticket_qr_text(booking, seats):
    return f"BOOKING-{booking.id}|SHOW-{booking.show_id}|SEATS-{','.join(seats)}"


def _qr_image(text):
    img = qrcode.make(text, box_size=8, border=1)
    buf = io.BytesIO()
    img.get_image().save(buf, format="PNG")
    buf.seek(0)
    return ImageReader(buf)


def build_ticket_pdf(booking_id):
    """Return the PDF ticket for a booking as bytes."""
    booking = Booking.objects.select_related(
        "user", "show__movie", "show__theater__city"
    ).get(pk=booking_id)
    show, movie = booking.show, booking.show.movie
    seats = sorted(
        BookedSeat.objects.filter(booking=booking).values_list("seat_label", flat=True),
        key=seat_sort_key,
    )
    payment = Payment.objects.filter(booking=booking).first()
    payment_ref = (payment.razorpay_payment_id or payment.razorpay_order_id) if payment else "-"

    theater = f"{show.theater.name}, {show.theater.city.name}" if show.theater else "Theater TBA"
    show_when = f"{show.show_date:%a, %d %b %Y}  |  {show.show_time:%I:%M %p}"

    buf = io.BytesIO()
    width, height = A4
    c = canvas.Canvas(buf, pagesize=A4, pageCompression=0)
    c.setTitle(f"Ticket #{booking.id} - {movie.title}")

    # Header band
    c.setFillColor(BRAND)
    c.rect(0, height - 38 * mm, width, 38 * mm, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 26)
    c.drawString(20 * mm, height - 22 * mm, "MovieBooking")
    c.setFont("Helvetica", 12)
    c.drawString(20 * mm, height - 30 * mm, "E-TICKET  |  Show this QR code at the entrance")

    # Movie title (wrapped)
    y = height - 58 * mm
    c.setFillColor(DARK)
    c.setFont("Helvetica-Bold", 24)
    for line in simpleSplit(movie.title, "Helvetica-Bold", 24, width - 40 * mm)[:2]:
        c.drawString(20 * mm, y, line)
        y -= 10 * mm

    meta = " | ".join(x for x in (movie.age_certification, movie.duration_display()) if x)
    if meta:
        c.setFont("Helvetica", 11)
        c.setFillColor(GREY)
        c.drawString(20 * mm, y, meta)
        y -= 6 * mm

    # Details
    rows = [
        ("Theater", theater),
        ("Screen", show.screen),
        ("Date & time", show_when),
        ("Seats", ", ".join(seats)),
        ("Amount paid", f"Rs. {booking.total_amount}"),
        ("Booking ID", f"#{booking.id}"),
        ("Payment reference", payment_ref),
    ]
    y -= 8 * mm
    for label, value in rows:
        c.setFillColor(GREY)
        c.setFont("Helvetica", 10)
        c.drawString(20 * mm, y, label.upper())
        c.setFillColor(DARK)
        c.setFont("Helvetica-Bold", 13)
        lines = simpleSplit(value, "Helvetica-Bold", 13, 100 * mm) or [""]
        for i, line in enumerate(lines[:2]):
            c.drawString(20 * mm, y - 5.5 * mm - i * 5.5 * mm, line)
        y -= 16 * mm + (5.5 * mm if len(lines) > 1 else 0)

    # QR code
    qr_size = 50 * mm
    qr_x, qr_y = width - 20 * mm - qr_size, height - 118 * mm
    c.drawImage(_qr_image(ticket_qr_text(booking, seats)), qr_x, qr_y, qr_size, qr_size)
    c.setFont("Helvetica", 9)
    c.setFillColor(GREY)
    c.drawCentredString(qr_x + qr_size / 2, qr_y - 5 * mm, f"Booking #{booking.id}")

    # Dashed tear line + footer
    c.setStrokeColor(GREY)
    c.setDash(3, 3)
    c.line(15 * mm, 35 * mm, width - 15 * mm, 35 * mm)
    c.setDash()
    c.setFont("Helvetica", 9)
    c.drawString(20 * mm, 27 * mm, "Please arrive 15 minutes before the show. This ticket is valid for one entry per seat.")
    c.drawString(20 * mm, 22 * mm, f"Booked by {booking.user.username} on {timezone.localtime(booking.booked_at):%d %b %Y, %I:%M %p}")

    c.showPage()
    c.save()
    return buf.getvalue()