# MovieBooking (Django)

A BookMyShow-style movie ticket booking website built with Django, Razorpay, Celery + Redis and Chart.js.
It runs locally on SQLite and is deployed on Vercel with PostgreSQL (Neon).

- **Live website:** https://moviebooking-bay.vercel.app
- **Code:** https://github.com/smitvaland2006-maker/moviebooking

## Features (internship tasks)

1. **Movie discovery** - search, filters (genre, language, city, theater, rating, timing, dates), sorting, trending, recently released and recommended movies.
2. **PDF ticket by email** - a PDF ticket with a QR code is generated and emailed in the background with Celery.
3. **Movie management** - Django admin for movies, posters, cast, trailers, shows and reviews.
4. **Payments** - Razorpay checkout, signature verification and a webhook; duplicate callbacks never create two bookings.
5. **Smart seat reservation** - selected seats are held for 2 minutes, live seat status, expired holds are released.
6. **Admin dashboard** - staff-only analytics at `/movies/dashboard/` with CSV export (see below).

## Admin login for evaluation

Use this account on the live website.

| | |
|---|---|
| Login page | https://moviebooking-bay.vercel.app/admin/ |
| Dashboard | https://moviebooking-bay.vercel.app/movies/dashboard/ |
| Username | `admin` |
| Password | `Admin@Movie2026` |

(Demo account only - it will be changed after the evaluation.)

## Try a booking on the live site

1. Click **Sign up** and create a free user (or log in as `admin`).
2. Open a movie, choose a show and seats. Seats are held for 2 minutes.
3. Click **Pay**. Razorpay is in **test mode**, so no real money moves.
4. In the Razorpay window choose **UPI** and enter `success@razorpay`, or use the test card below.
5. The booking shows **Confirmed** in **My Bookings**, with **View ticket** and **PDF**.

Razorpay test card: `4718 6091 0820 4366`, any future expiry, any CVV.

## Setup (local)

1. Install Python 3.13 and run: `python -m pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill in your Razorpay TEST keys.
3. Create the database: `python manage.py migrate`
4. Create an admin user: `python manage.py createsuperuser`
5. Run the site: `python manage.py runserver`
6. Open http://127.0.0.1:8000/movies/ (Django admin: http://127.0.0.1:8000/admin/)

To add the sample Bollywood, South Indian and Avengers movies with posters and shows: `python manage.py add_movies`

### Background emails (Celery, optional)

Start Redis (Memurai on Windows), then in a second terminal:
`python -m celery -A moviebooking worker --pool=solo -l info`
Without Redis the site still works; tickets can be downloaded as PDF from My Bookings.

## Deployment (Vercel + Neon)

- The site runs on Vercel from this repository; every push to `main` deploys again.
- The database is Neon PostgreSQL, set with the `DATABASE_URL` environment variable.
- Secrets (`SECRET_KEY`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, the email login) live only in Vercel environment variables. The `.env` file is not in this repository.
- Vercel cannot run a Celery worker, so there the ticket email task runs inside the request (`CELERY_EAGER=1`). Sending real email needs `EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD` (a Gmail app password).
- Vercel's disk is temporary, so poster images are stored in the database and served from `/media/`.
- Razorpay webhook URL: `https://moviebooking-bay.vercel.app/movies/payment/webhook/`

## Admin dashboard (Task 6)

URL: `/movies/dashboard/` (staff users only; others get 403, visitors are sent to login). Shows revenue (day/week/month/year), booking trends, theater occupancy %, most booked movies, top theaters, peak booking hours, cancellation / refund statistics, user growth and a custom date range. Every table can be exported as CSV.

Customers can cancel a confirmed booking until 2 hours before the show; the Razorpay refund is started automatically.

## Demo data and performance

- `python manage.py seed_demo_data` creates 100,000 bookings (`--bookings N` for fewer, `--clear-only` to remove it). Demo rows are prefixed `demo_` / `Demo` so they stay apart from the real movies.
- `python manage.py dashboard_benchmark --days 30 --explain` times every dashboard query with and without indexes.

All numbers are computed in the database with `COUNT`, `SUM` and `GROUP BY` (no Python loops over bookings). Indexes (see `movies/models.py`): `booking(status, booked_at)`, `booking(booked_at)`, `payment(status, created_at)`, `show(theater, show_date, show_time)`, `show(movie, show_date)`. A unique constraint on `(show, seat_label)` stops the same seat being sold twice.

Measured result (100,000 bookings, 30-day range, SQLite on a development machine): the whole dashboard took about 359 ms without the indexes and 164 ms with them (2.2x faster); counting bookings went from 10.5 ms to 1.7 ms and "top movies" / "top theaters" were about 7x faster. For a full-year range the indexes make no difference because most of the table must be read anyway. These figures were not measured on the live Neon database.

## Tests

`python manage.py test movies`

## Screenshots

Add your screenshots to a `screenshots/` folder and list them here.