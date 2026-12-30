from django import forms
from django.contrib import admin

from .models import (
    BookedSeat,
    Booking,
    CastMember,
    City,
    Genre,
    Language,
    Movie,
    Payment,
    PosterImage,
    RecentlyViewed,
    Review,
    Show,
    Theater,
)


class PosterInline(admin.TabularInline):
    model = PosterImage
    extra = 1


class CastInline(admin.TabularInline):
    model = CastMember
    extra = 3


class MovieAdminForm(forms.ModelForm):
    class Meta:
        model = Movie
        fields = "__all__"

    def clean_trailer_url(self):
        url = self.cleaned_data.get("trailer_url", "")
        # Only real YouTube links are accepted (secure embed).
        if url and not Movie(trailer_url=url).trailer_embed_url():
            raise forms.ValidationError(
                "Enter a valid YouTube link, for example "
                "https://www.youtube.com/watch?v=VIDEO_ID or https://youtu.be/VIDEO_ID"
            )
        return url


@admin.register(Movie)
class MovieAdmin(admin.ModelAdmin):
    form = MovieAdminForm
    list_display = (
        "title", "release_date", "age_certification", "duration_minutes", "ticket_price",
    )
    list_filter = ("genres", "languages", "age_certification")
    search_fields = ("title",)
    filter_horizontal = ("genres", "languages", "cities")
    inlines = [PosterInline, CastInline]


@admin.register(Show)
class ShowAdmin(admin.ModelAdmin):
    list_display = ("movie", "theater", "screen", "show_date", "show_time")
    list_filter = ("show_date", "theater__city", "theater")
    search_fields = ("movie__title", "theater__name")
    date_hierarchy = "show_date"


@admin.register(Theater)
class TheaterAdmin(admin.ModelAdmin):
    list_display = ("name", "city")
    list_filter = ("city",)
    search_fields = ("name",)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ("movie", "user", "rating", "verified_viewer", "reported", "created_at")
    list_filter = ("reported", "verified_viewer", "rating")
    search_fields = ("movie__title", "user__username", "text")
    actions = ["clear_reports"]

    @admin.action(description="Clear 'reported' flag on selected reviews")
    def clear_reports(self, request, queryset):
        queryset.update(reported=False)


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "show", "status", "total_amount", "is_watched", "booked_at", "ticket_emailed_at")
    list_filter = ("status", "is_watched")
    search_fields = ("user__username", "show__movie__title")


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "booking", "amount", "status", "razorpay_order_id", "razorpay_payment_id", "created_at")
    list_filter = ("status",)
    search_fields = ("razorpay_order_id", "razorpay_payment_id")


admin.site.register(Genre)
admin.site.register(Language)
admin.site.register(City)
admin.site.register(BookedSeat)
admin.site.register(RecentlyViewed)