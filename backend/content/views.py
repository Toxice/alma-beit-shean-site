from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.views.static import serve

from content.lang import pick_lang
from content.models import FaqItem, GalleryTab


@require_GET
def content_api(request):
    en = pick_lang(request) == "en"
    gallery = []
    for tab in GalleryTab.objects.prefetch_related("photos"):
        if en and not tab.title_en:
            continue
        photos = [
            {
                "url": request.build_absolute_uri(photo.image.url),
                # English never falls back to the Hebrew alt: use the English tab title instead.
                "alt": (photo.alt_text_en or tab.title_en) if en else photo.alt_text,
                "width": photo.width,
                "height": photo.height,
            }
            for photo in tab.photos.all()
        ]
        if photos:  # never show an empty tab on the site
            gallery.append({"title": tab.title_en if en else tab.title, "photos": photos})
    if en:
        faq = [
            {"q": item.question_en, "a": item.answer_en}
            for item in FaqItem.objects.exclude(question_en="").exclude(answer_en="")
        ]
    else:
        faq = [{"q": item.question, "a": item.answer} for item in FaqItem.objects.all()]
    response = JsonResponse({"lang": "en" if en else "he", "gallery": gallery, "faq": faq})
    response["Access-Control-Allow-Origin"] = settings.SITE_ORIGIN
    return response


@require_GET
def media(request, path):
    # ponytail: Django serves the photos itself; fine for ~60 images on a small site.
    # If traffic grows, move them to a bucket or let Cloudflare cache /media/.
    response = serve(request, path, document_root=settings.MEDIA_ROOT)
    response["Cache-Control"] = "public, max-age=31536000, immutable"  # safe: every upload has a unique name
    return response
