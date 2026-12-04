"""Віддача завантажених фото. Несхвалені фото відгуків бачить лише персонал."""
import posixpath

from django.conf import settings
from django.http import Http404
from django.views.decorators.http import require_safe
from django.views.static import serve

from .models import ReviewPhoto


@require_safe
def media_file(request, path):
    path = posixpath.normpath(path).lstrip("/")  # щоб "./ім'я" не обійшло перевірку нижче
    hidden = ReviewPhoto.objects.filter(image__iexact=path, is_approved=False).exists()
    if hidden and not request.user.is_staff:
        raise Http404
    response = serve(request, path, document_root=settings.PRODUCT_IMAGES_DIR)
    response["Cache-Control"] = "private, no-store" if hidden else "public, max-age=86400"
    return response
