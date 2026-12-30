from django.urls import path
from django.contrib.auth import views as auth_views
from . import views, dashboard

urlpatterns = [
    path('', views.movie_list, name='movie_list'),
    path('<int:movie_id>/', views.movie_detail, name='movie_detail'),
    path('review/<int:review_id>/report/', views.report_review, name='report_review'),

    path('signup/', views.signup, name='signup'),
    path('login/', auth_views.LoginView.as_view(template_name='movies/login.html'), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),

    path('show/<int:show_id>/seats/', views.seat_select, name='seat_select'),
    path('show/<int:show_id>/seats/status/', views.seat_status, name='seat_status'),
    path('checkout/<int:booking_id>/', views.checkout, name='checkout'),
    path('payment/verify/<int:booking_id>/', views.verify_payment, name='verify_payment'),
    path('payment/cancel/<int:booking_id>/', views.payment_cancel, name='payment_cancel'),
    path('payment/webhook/', views.razorpay_webhook, name='razorpay_webhook'),

    path('my-bookings/', views.my_bookings, name='my_bookings'),
    path('bookings/<int:booking_id>/cancel/', views.cancel_booking, name='cancel_booking'),
    path('ticket/<int:booking_id>/', views.ticket, name='ticket'),
    path('ticket/<int:booking_id>/pdf/', views.ticket_pdf, name='ticket_pdf'),
    path('ticket/<int:booking_id>/email/', views.email_ticket, name='email_ticket'),
    path('profile/', views.profile, name='profile'),

    path('dashboard/', dashboard.dashboard, name='dashboard'),
    path('dashboard/export/', dashboard.export_csv, name='dashboard_export'),
]