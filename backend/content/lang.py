def pick_lang(request):
    """'en' only for ?lang=en; anything else is Hebrew, so the old behaviour never changes."""
    return "en" if request.GET.get("lang") == "en" else "he"
