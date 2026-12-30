# MovieBooking (Django)

A BookMyShow-style movie ticket booking website built with Django, SQLite, Razorpay, Celery + Redis and Chart.js.

## Features (internship tasks)
1. **Movie discovery** - search, filters (genre, language, city, theater, rating, timing, dates), sorting, trending, recently released and recommended movies.
2. **PDF ticket by email** - a PDF ticket with a QR code is generated and emailed in the background with Celery.
3. **Movie management** - Django admin for movies, posters, cast, trailers, shows and reviews.
4. **Payments** - Razorpay checkout, signature verification and a webhook; duplicate callbacks never create two bookings.
5. **Smart seat reservation** - selected seats are held for 2 minutes, live seat status, expired holds are released.
6. **Admin dashboard** - staff-only analytics at `/movies/dashboard/` with CSV export (see below).

## Setup
1. Install Python 3.13 and run: `python -m pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill in your Razorpay TEST keys.
3. Create the database: `python manage.py migrate`
4. Create an admin user: `python manage.py createsuperuser`
5. Run the site: `python manage.py runserver`
6. Open http://127.0.0.1:8000/movies/ (Django admin: http://127.0.0.1:8000/admin/)

### Background emails (Celery, optional)
Start Redis (Memurai on Windows), then in a second terminal:
`python -m celery -A moviebooking worker --pool=solo -l info`
Without Redis the site still works; tickets can be downloaded as PDF from My Bookings.

### Test payment
Razorpay test card: `4718 6091 0820 4366`, any future expiry, any CVV.

## Admin dashboard (Task 6)
URL: `/movies/dashboard/` (staff users only; others get 403, visitors are sent to login).
Shows revenue (day/week/month/year), booking trends, theater occupancy %, most booked movies, top theaters, peak booking hours, cancellation / refund statistics, user growth and a custom date range. Every table can be exported as CSV.

Customers can cancel a confirmed booking until 2 hours before the show; the Razorpay refund is started automatically.

### Demo data and performance
- `python manage.py seed_demo_data` creates 100,000 bookings (`--bookings N` for fewer, `--clear-only` to remove it).
- `python manage.py dashboard_benchmark --days 30 --explain` times every dashboard query with and without indexes.

All numbers are computed in the database with `COUNT`, `SUM` and `GROUP BY` (no Python loops over bookings).
Indexes (see `movies/models.py`): `booking(status, booked_at)`, `booking(booked_at)`, `payment(status, created_at)`, `show(theater, show_date, show_time)`, `show(movie, show_date)`.

**Measured result (100,000 bookings, 30-day range, SQLite):** the whole dashboard took about 359 ms without the indexes and 164 ms with them (2.2x faster); counting bookings went from 10.5 ms to 1.7 ms and "top movies" / "top theaters" were about 7x faster. For a full-year range the indexes make no difference because most of the table must be read anyway.

## Admin login for evaluation
- Username: smit@1234
- Password: jinal@1234

(Demo account only - change the password after the evaluation.)

## Tests
`python manage.py test movies`

## Screenshots
Add your screenshots to a `screenshots/` folder and list them here.