from decimal import Decimal
from django.db import migrations


def restore_is_available(apps, schema_editor):
    """Восстановить is_available=True для активных товаров с остатком на складе."""
    Product = apps.get_model('products', 'Product')
    Product.objects.filter(
        stock_quantity__gt=Decimal('0'),
        is_active=True,
        is_available=False,
    ).update(is_available=True)


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0012_add_additional_price'),
    ]

    operations = [
        migrations.RunPython(restore_is_available, migrations.RunPython.noop),
    ]
