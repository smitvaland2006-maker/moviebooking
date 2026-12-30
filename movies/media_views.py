import mimetypes

from django.http import Http404, HttpResponse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET

from .models import StoredFile


@require_GET
@cache_control(public=True, max_age=86400)
def serve_db_media(request, name):
    """Serve an uploaded file (poster) that is stored in the database."""
    row = StoredFile.objects.filter(name=name).first()
    if row is None:
        raise Http404("File not found")
    content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return HttpResponse(bytes(row.content), content_type=content_type)