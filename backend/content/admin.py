from adminsortable2.admin import SortableAdminMixin, SortableTabularInline
from django import forms
from django.contrib import admin
from django.db.models import Q
from django.utils.html import format_html

from content.images import UNSUPPORTED_MESSAGE
from content.models import FaqItem, GalleryPhoto, GalleryTab


class GalleryPhotoForm(forms.ModelForm):
    class Meta:
        model = GalleryPhoto
        fields = "__all__"
        # The form field rejects HEIC etc. before the model validator runs; give it the same clear message.
        error_messages = {"image": {"invalid_image": UNSUPPORTED_MESSAGE}}


class GalleryPhotoInline(SortableTabularInline):
    model = GalleryPhoto
    form = GalleryPhotoForm
    extra = 1
    readonly_fields = ("preview",)

    @admin.display(description="תצוגה מקדימה")
    def preview(self, obj):
        if not obj.pk or not obj.image:
            return ""
        return format_html('<img src="{}" alt="" style="height:64px;border-radius:6px;">', obj.image.url)


class MissingEnglishFilter(admin.SimpleListFilter):
    title = "אנגלית"
    parameter_name = "english"

    def lookups(self, request, model_admin):
        return [("missing", "חסרה אנגלית"), ("ready", "אנגלית מוכנה")]

    def queryset(self, request, queryset):
        if self.value() not in ("missing", "ready"):
            return queryset
        missing = Q(title_en="") if queryset.model is GalleryTab else Q(question_en="") | Q(answer_en="")
        return queryset.filter(missing) if self.value() == "missing" else queryset.exclude(missing)


@admin.register(GalleryTab)
class GalleryTabAdmin(SortableAdminMixin, admin.ModelAdmin):
    list_display = ("title", "title_en", "english_ready", "photo_count")
    list_filter = (MissingEnglishFilter,)
    inlines = [GalleryPhotoInline]

    @admin.display(description="אנגלית מוכנה", boolean=True)
    def english_ready(self, obj):
        return bool(obj.title_en)

    @admin.display(description="מספר תמונות")
    def photo_count(self, obj):
        return obj.photos.count()


@admin.register(FaqItem)
class FaqItemAdmin(SortableAdminMixin, admin.ModelAdmin):
    list_display = ("question", "english_ready")
    list_filter = (MissingEnglishFilter,)
    fieldsets = (
        ("עברית", {"fields": ("question", "answer")}),
        ("English (מוצג בעמוד האנגלי)", {"fields": ("question_en", "answer_en")}),
    )

    @admin.display(description="אנגלית מוכנה", boolean=True)
    def english_ready(self, obj):
        return bool(obj.question_en and obj.answer_en)
