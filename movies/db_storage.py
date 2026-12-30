"""
File storage that keeps uploaded files (movie posters) inside the database.

Why: on Vercel the server's disk is wiped between requests, so normal media files vanish.
Used only when USE_DB_MEDIA is on (it is on Vercel). On your laptop the normal media/ folder is used.
"""
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible


@deconstructible
class DatabaseStorage(Storage):
    def _model(self):
        from .models import StoredFile  # imported here so the app registry is ready
        return StoredFile

    def _open(self, name, mode="rb"):
        row = self._model().objects.get(name=name)
        return ContentFile(bytes(row.content), name=name)

    def _save(self, name, content):
        data = b"".join(content.chunks())
        self._model().objects.update_or_create(name=name, defaults={"content": data, "size": len(data)})
        return name

    def exists(self, name):
        return self._model().objects.filter(name=name).exists()

    def delete(self, name):
        self._model().objects.filter(name=name).delete()

    def size(self, name):
        return self._model().objects.values_list("size", flat=True).get(name=name)

    def url(self, name):
        return settings.MEDIA_URL + str(name).lstrip("/")