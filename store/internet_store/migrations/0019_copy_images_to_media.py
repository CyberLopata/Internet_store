"""Копіює вже завантажені фото зі static/images/ у media/. Оригінали не видаляються."""
import shutil
from pathlib import Path

from django.conf import settings
from django.db import migrations


def copy_images(apps, schema_editor):
    source = Path(settings.BASE_DIR) / "static" / "images"
    target = Path(settings.PRODUCT_IMAGES_DIR)
    for model_name in ("Product", "ProductImage", "ReviewPhoto"):
        model = apps.get_model("internet_store", model_name)
        for name in model.objects.exclude(image="").values_list("image", flat=True):
            old, new = source / name, target / name
            if new.exists():
                continue
            if old.is_file():
                new.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(old, new)
            else:
                print(f"\n  Увага: фото {name} не знайдено у {source}")


class Migration(migrations.Migration):
    dependencies = [("internet_store", "0018_alter_pendingregistration_email_alter_product_image_and_more")]
    operations = [migrations.RunPython(copy_images, migrations.RunPython.noop)]
