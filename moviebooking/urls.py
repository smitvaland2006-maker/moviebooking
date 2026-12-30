from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include, re_path
from django.views.generic import RedirectView

from movies.media_views import serve_db_media # type: ignore

urlpatterns = [
    path('admin/', admin.site.urls),
    path('movies/', include('movies.urls')),
    path('', RedirectView.as_view(url='/movies/', permanent=False)),
]

if settings.USE_DB_MEDIA:
    # posters kept in the database (live site)
    urlpatterns += [re_path(r"^media/(?P<name>.+)$", serve_db_media, name="db_media")]
elif settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)