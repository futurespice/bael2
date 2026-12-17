# apps/products/serializers.py - ПОЛНАЯ ВЕРСИЯ v3.0
"""
Сериализаторы для products (на основе правильной архитектуры).

КРИТИЧЕСКИЕ ИЗМЕНЕНИЯ v3.0:
1. ExpenseSerializer - поддержка физических + накладных
2. ProductRecipeSerializer - связь товаров с расходами
3. ProductionCalculateSerializer - два сценария расчёта
4. Удалены сериализаторы для Ingredient (модель убрана)
"""

from rest_framework import serializers
from decimal import Decimal
from datetime import date
from drf_spectacular.utils import extend_schema_field
from typing import List, Dict, Any
import re


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

def parse_indexed_fields(data, field_name):
    """
    Парсинг индексированных полей типа recipe_items[0][expense] из QueryDict.
    Возвращает список словарей.
    """
    items = {}
    pattern = re.compile(rf'^{field_name}\[(\d+)\]\[(\w+)\]$')
    
    for key, value in data.items():
        match = pattern.match(key)
        if match:
            index = int(match.group(1))
            field = match.group(2)
            if index not in items:
                items[index] = {}
            items[index][field] = value
            
    # Преобразуем в список, сортируя по индексу
    return [items[i] for i in sorted(items.keys())]


from .models import (
    Expense,
    ExpenseType,
    ExpenseStatus,
    Product,
    ProductRecipe,
    ProductionBatch,
    ProductImage,
    ProductExpenseRelation,
    PartnerExpense,
    AdditionalPrice,
)


# =============================================================================
# ВАЛИДАЦИЯ ИЗОБРАЖЕНИЙ
# =============================================================================

MAX_IMAGE_SIZE = 5 * 1024 * 1024  # 5 MB


def validate_image_size(image):
    """
    Валидация размера изображения (макс 5 МБ).
    
    ТЗ v3.0: Изображения до 5 МБ, JPG/PNG.
    """
    if image.size > MAX_IMAGE_SIZE:
        size_mb = image.size / 1024 / 1024
        raise serializers.ValidationError(
            f'Изображение слишком большое ({size_mb:.1f} МБ). Максимум 5 МБ.'
        )
    return image


# =============================================================================
# EXPENSE SERIALIZERS
# =============================================================================

class ExpenseSerializer(serializers.ModelSerializer):
    """
    Сериализатор расхода (физический или накладной).

    ПРИМЕРЫ:
    - Физический: Лук, Мука, Фарш (с price_per_unit)
    - Накладной: Аренда, Зарплата (с monthly_amount, daily_amount)
    """

    expense_type_display = serializers.CharField(
        source='get_expense_type_display',
        read_only=True
    )
    expense_status_display = serializers.CharField(
        source='get_expense_status_display',
        read_only=True
    )
    expense_state_display = serializers.CharField(
        source='get_expense_state_display',
        read_only=True
    )
    apply_type_display = serializers.CharField(
        source='get_apply_type_display',
        read_only=True
    )
    unit_type_display = serializers.CharField(
        source='get_unit_type_display',
        read_only=True
    )

    class Meta:
        model = Expense
        fields = [
            'id',
            'name',
            'expense_type',
            'expense_type_display',
            'expense_status',
            'expense_status_display',
            'expense_state',
            'expense_state_display',
            'apply_type',
            'apply_type_display',
            'unit_type',
            'unit_type_display',
            'price_per_unit',
            'depends_on_suzerain',
            'dependency_ratio',
            'monthly_amount',
            'daily_amount',
            'default_quantity_per_unit',
            'description',
            'is_active',
            'created_at',
            'updated_at'
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']

    def validate_name(self, value):
        qs = Expense.objects.filter(name__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(
                f"Расход с названием '{value}' уже существует."
            )
        return value

    def validate(self, attrs):
        # Для PATCH: expense_type берём из instance если не передан
        expense_type = attrs.get('expense_type')
        if expense_type is None and self.instance:
            expense_type = self.instance.expense_type
        expense_state = attrs.get('expense_state')
        if expense_state is None and self.instance:
            expense_state = self.instance.expense_state

        return attrs


class ExpenseCreateSerializer(serializers.ModelSerializer):
    """Создание расхода."""

    class Meta:
        model = Expense
        fields = [
            'name',
            'expense_type',
            'expense_status',
            'expense_state',
            'apply_type',
            'unit_type',
            'price_per_unit',
            'depends_on_suzerain',
            'dependency_ratio',
            'monthly_amount',
            'daily_amount',
            'default_quantity_per_unit',
            'description'
        ]

    def validate_name(self, value):
        qs = Expense.objects.filter(name__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(
                f"Расход с названием '{value}' уже существует."
            )
        return value

    def validate(self, attrs):
        """Валидация полей."""
        expense_type = attrs.get('expense_type')

        # Физические должны иметь unit_type и price_per_unit
        if expense_type == ExpenseType.PHYSICAL:
            if not attrs.get('unit_type'):
                raise serializers.ValidationError({
                    'unit_type': 'Физический расход должен иметь тип учёта'
                })
            if not attrs.get('price_per_unit') or attrs.get('price_per_unit') <= 0:
                raise serializers.ValidationError({
                    'price_per_unit': 'Физический расход должен иметь цену за единицу'
                })

        # Автоопределение Вассала: overhead + mechanical + universal → vassal
        # Это условие всегда перекрывает любое значение expense_status от клиента
        is_vassal_combination = (
            attrs.get('expense_type') == 'overhead'
            and attrs.get('expense_state') == 'mechanical'
            and attrs.get('apply_type') == 'universal'
        )
        if is_vassal_combination:
            attrs['expense_status'] = ExpenseStatus.VASSAL
            # При создании вассала платы не требуются — они будут записаны через механический учёт
            if 'monthly_amount' not in attrs or attrs['monthly_amount'] is None:
                attrs['monthly_amount'] = Decimal('0')
            if 'daily_amount' not in attrs or attrs['daily_amount'] is None:
                attrs['daily_amount'] = Decimal('0')
        elif attrs.get('expense_status') == ExpenseStatus.VASSAL:
            # ТЗ: пользователь НЕ может выбрать Vassal вручную — это автостатус через комбинацию
            raise serializers.ValidationError({
                'expense_status': (
                    'Статус «Вассал» нельзя задать вручную. '
                    'Он устанавливается автоматически при комбинации: '
                    'expense_type=overhead + expense_state=mechanical + apply_type=universal.'
                )
            })

        return attrs


class ExpenseListSerializer(serializers.ModelSerializer):
    """Краткий список расходов."""

    expense_type_display = serializers.CharField(source='get_expense_type_display', read_only=True)
    expense_status_display = serializers.CharField(source='get_expense_status_display', read_only=True)
    unit_type_display = serializers.CharField(source='get_unit_type_display', read_only=True)

    class Meta:
        model = Expense
        fields = [
            'id',
            'name',
            'expense_type',
            'expense_type_display',
            'expense_status',
            'expense_status_display',
            'unit_type',
            'unit_type_display',
            'price_per_unit',
            'monthly_amount',
            'daily_amount',
            'is_active'
        ]


# =============================================================================
# PRODUCT RECIPE SERIALIZERS
# =============================================================================

class ProductRecipeSerializer(serializers.ModelSerializer):
    """
    Сериализатор рецепта товара.

    ПРИМЕР:
    {
        "product": 1,
        "expense": 2,
        "quantity_per_unit": 0.01,  // для Сюзерена
        "proportion": 0.5            // для остальных
    }
    """

    product_name = serializers.CharField(source='product.name', read_only=True)
    expense_name = serializers.CharField(source='expense.name', read_only=True)
    expense_type = serializers.CharField(source='expense.expense_type', read_only=True)
    expense_status = serializers.CharField(source='expense.expense_status', read_only=True)

    class Meta:
        model = ProductRecipe
        fields = [
            'id',
            'product',
            'product_name',
            'expense',
            'expense_name',
            'expense_type',
            'expense_status',
            'quantity_per_unit',
            'proportion',
            'absolute_quantity',
            'product_quantity',
            'created_at'
        ]
        read_only_fields = ['id', 'created_at']


class ProductRecipeCreateSerializer(serializers.ModelSerializer):
    """Создание/обновление рецепта.

    Поддерживает ДВА формата ввода (ТЗ v3.0):
    1. Новый: absolute_quantity + product_quantity (backend считает пропорцию/quantity_per_unit)
    2. Старый: quantity_per_unit/proportion напрямую (обратная совместимость)
    """

    class Meta:
        model = ProductRecipe
        fields = ['product', 'expense', 'quantity_per_unit', 'proportion',
                  'absolute_quantity', 'product_quantity']

    def validate(self, attrs):
        """Валидация: поддержка нового (absolute) и старого (direct) формата."""
        expense = attrs.get('expense')
        has_absolute = bool(attrs.get('absolute_quantity'))
        has_qpu = bool(attrs.get('quantity_per_unit'))
        has_proportion = bool(attrs.get('proportion'))

        # Накладные и универсальные — только связь, поля не обязательны
        if expense.expense_type == 'overhead' or expense.apply_type == 'universal':
            return attrs

        if expense.expense_status == ExpenseStatus.SUZERAIN:
            # Сюзерен: absolute_quantity+product_quantity ИЛИ quantity_per_unit напрямую
            if has_absolute:
                if not attrs.get('product_quantity'):
                    raise serializers.ValidationError({
                        'product_quantity': 'Для Сюзерена с absolute_quantity обязателен product_quantity'
                    })
            elif not has_qpu:
                raise serializers.ValidationError({
                    'absolute_quantity': 'Сюзерен: введите absolute_quantity+product_quantity или quantity_per_unit'
                })
        else:
            # Civilian/Vassal: absolute_quantity ИЛИ proportion напрямую
            if not has_absolute and not has_proportion:
                raise serializers.ValidationError({
                    'proportion': 'Физический расход: введите absolute_quantity или proportion'
                })

        return attrs


class ProductRecipeNestedSerializer(serializers.ModelSerializer):
    """Вложенный сериализатор для создания/обновления товара (без field 'product').

    Поддерживает ДВА формата ввода:
    1. Прямой (мобильный клиент): quantity_per_unit + proportion
    2. Абсолютный: absolute_quantity + product_quantity → авторасчёт

    ПРАВИЛА:
    - Сюзерен: обязателен quantity_per_unit (или absolute_quantity + product_quantity)
    - Civilian (физический): обязателен proportion (или absolute_quantity)
    - Overhead / Universal: поля необязательны (только связь)
    """

    quantity_per_unit = serializers.DecimalField(
        max_digits=12, decimal_places=4, required=False, allow_null=True
    )
    proportion = serializers.DecimalField(
        max_digits=10, decimal_places=3, required=False, allow_null=True
    )

    class Meta:
        model = ProductRecipe
        fields = ['expense', 'absolute_quantity', 'product_quantity', 'quantity_per_unit', 'proportion']

    def to_internal_value(self, data):
        """Конвертация пустых строк в None для decimal полей."""
        cleaned = {}
        for key, value in data.items():
            if key in ('quantity_per_unit', 'absolute_quantity', 'product_quantity', 'proportion'):
                if value == '' or value is None:
                    cleaned[key] = None
                else:
                    cleaned[key] = value
            else:
                cleaned[key] = value
        return super().to_internal_value(cleaned)

    def validate(self, attrs):
        expense = attrs.get('expense')
        has_absolute = bool(attrs.get('absolute_quantity'))
        has_direct_qpu = bool(attrs.get('quantity_per_unit'))
        has_proportion = bool(attrs.get('proportion'))

        # Overhead и Universal — поля необязательны (только привязка)
        if expense.expense_type == 'overhead' or expense.apply_type == 'universal':
            return attrs

        # Сюзерен: обязателен absolute_quantity+product_quantity или quantity_per_unit
        if expense.expense_status == ExpenseStatus.SUZERAIN:
            if has_absolute:
                if not attrs.get('product_quantity'):
                    raise serializers.ValidationError({
                        'product_quantity': 'Для Сюзерена обязателен product_quantity при вводе absolute_quantity'
                    })
            elif not has_direct_qpu:
                raise serializers.ValidationError({
                    'absolute_quantity': (
                        'Сюзерен: введите absolute_quantity + product_quantity '
                        'или quantity_per_unit напрямую.'
                    )
                })
            return attrs

        # Civilian (физический): proportion напрямую или absolute_quantity
        if expense.expense_type == 'physical' and not has_absolute and not has_proportion:
            raise serializers.ValidationError({
                'proportion': (
                    'Физический расход (Civilian): введите proportion или absolute_quantity.'
                )
            })

        return attrs


# =============================================================================
# PRODUCT SERIALIZERS
# =============================================================================

class ProductImageSerializer(serializers.ModelSerializer):
    """Сериализатор изображения."""

    class Meta:
        model = ProductImage
        fields = ['id', 'image', 'order', 'created_at']
        read_only_fields = ['id', 'created_at']

    def validate_image(self, value):
        """Валидация размера изображения (макс 5 МБ)."""
        return validate_image_size(value)


class AdditionalPriceSerializer(serializers.ModelSerializer):
    """Сериализатор доп цены товара."""

    class Meta:
        model = AdditionalPrice
        fields = ['id', 'name', 'price', 'is_active', 'created_at', 'updated_at']
        read_only_fields = ['id', 'created_at', 'updated_at']


class AdditionalPriceNestedSerializer(serializers.Serializer):
    """Сериализатор для вложенного создания/обновления доп цен."""
    id = serializers.IntegerField(required=False)
    name = serializers.CharField(max_length=200)
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'))
    is_active = serializers.BooleanField(default=True)


class ProductListSerializer(serializers.ModelSerializer):
    """Список товаров (для партнёров и магазинов)."""

    images = serializers.SerializerMethodField()
    unit_display = serializers.CharField(source='get_unit_display', read_only=True)
    additional_prices = AdditionalPriceSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        fields = [
            'id',
            'name',
            'description',
            'unit',
            'unit_display',
            'is_weight_based',
            'is_bonus',
            'final_price',
            'price_per_100g',
            'stock_quantity',
            'is_active',
            'is_available',
            'images',
            'additional_prices',
        ]

    @extend_schema_field(serializers.ListSerializer(child=serializers.DictField()))
    def get_images(self, obj) -> List[Dict[str, Any]]:
        request = self.context.get('request')
        images = []
        for img in obj.images.all()[:3]:
            image_url = None
            preview_url = None
            if img.image:
                image_url = request.build_absolute_uri(img.image.url) if request else img.image.url
            if img.preview:
                preview_url = request.build_absolute_uri(img.preview.url) if request else img.preview.url
            images.append({
                'id': img.id,
                'image': image_url,
                'preview': preview_url or image_url,
                'order': img.order
            })
        return images


class ProductDetailSerializer(serializers.ModelSerializer):
    """Детальная информация о товаре (для админа)."""

    images_read = serializers.SerializerMethodField(source='images')
    images = serializers.ListField(
        child=serializers.ImageField(),
        max_length=3,
        required=False,
        write_only=True
    )
    recipe_items = ProductRecipeNestedSerializer(many=True, required=False, write_only=True)
    recipe_items_read = ProductRecipeSerializer(source='recipe_items', many=True, read_only=True)
    additional_prices = AdditionalPriceNestedSerializer(many=True, required=False)
    additional_prices_read = AdditionalPriceSerializer(
        source='additional_prices', many=True, read_only=True
    )
    unit_display = serializers.CharField(source='get_unit_display', read_only=True)
    profit = serializers.DecimalField(
        source='profit_per_unit',
        max_digits=12,
        decimal_places=2,
        read_only=True
    )

    class Meta:
        model = Product
        fields = [
            'id',
            'name',
            'description',
            'unit',
            'unit_display',
            'is_weight_based',
            'is_bonus',
            'average_cost_price',
            'markup_percentage',
            'manual_price',
            'final_price',
            'price_per_100g',
            'profit',
            'stock_quantity',
            'is_active',
            'is_available',
            'popularity_weight',
            'images',
            'images_read',
            'recipe_items',
            'recipe_items_read',
            'additional_prices',
            'additional_prices_read',
            'created_at',
            'updated_at'
        ]
        read_only_fields = [
            'id', 'average_cost_price', 'final_price',
            'price_per_100g', 'profit', 'created_at', 'updated_at'
        ]

    @extend_schema_field(serializers.ListSerializer(child=serializers.DictField()))
    def get_images_read(self, obj) -> List[Dict[str, Any]]:
        """Возвращает список изображений для чтения."""
        request = self.context.get('request')
        images = []
        for img in obj.images.all():
            image_url = None
            preview_url = None
            if img.image:
                image_url = request.build_absolute_uri(img.image.url) if request else img.image.url
            if img.preview:
                preview_url = request.build_absolute_uri(img.preview.url) if request else img.preview.url
            images.append({
                'id': img.id,
                'image': image_url,
                'preview': preview_url or image_url,
                'order': img.order
            })
        return images

    def to_representation(self, instance):
        """Переименовываем *_read → * в ответе."""
        rep = super().to_representation(instance)
        if 'images_read' in rep:
            rep['images'] = rep.pop('images_read')
        if 'recipe_items_read' in rep:
            rep['recipe_items'] = rep.pop('recipe_items_read')
        if 'additional_prices_read' in rep:
            rep['additional_prices'] = rep.pop('additional_prices_read')
        return rep

    def validate_name(self, value):
        """Проверка уникальности (исключаем текущий товар)."""
        qs = Product.objects.filter(name__iexact=value.strip())
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(
                f'Товар с названием "{value}" уже существует'
            )
        return value.strip()

    def validate(self, attrs):
        """Валидация при обновлении."""
        # При PATCH поля могут отсутствовать — берём из instance
        is_weight = attrs.get(
            'is_weight_based',
            self.instance.is_weight_based if self.instance else False
        )
        unit = attrs.get(
            'unit',
            self.instance.unit if self.instance else 'piece'
        )
        is_bonus = attrs.get(
            'is_bonus',
            self.instance.is_bonus if self.instance else False
        )

        if is_weight and unit != 'kg':
            raise serializers.ValidationError({
                'unit': 'Весовые товары должны быть в кг'
            })

        if is_weight and is_bonus:
            raise serializers.ValidationError({
                'is_bonus': 'Весовые товары не могут быть бонусными'
            })

        # Запрет смены весовой → штучный (ТЗ)
        if self.instance and self.instance.is_weight_based and not is_weight:
            raise serializers.ValidationError({
                'is_weight_based': 'Запрещена смена категории "Весовой" → "Штучный"'
            })

        return attrs

    def validate_images(self, value):
        """Валидация размера изображений (макс 5 МБ)."""
        for image in value:
            validate_image_size(image)
        return value

    def to_internal_value(self, data):
        """Обработка indexed fields для recipe_items и additional_prices."""
        if hasattr(data, 'getlist'):
            new_data = data.dict()
            if 'images' in data:
                new_data['images'] = data.getlist('images')
        else:
            new_data = data.copy()

        # Убираем images если это не файлы (а URL строки из GET-ответа)
        images = new_data.get('images')
        if images:
            if isinstance(images, list):
                # Фильтруем: оставляем только реальные файлы
                real_files = [img for img in images if hasattr(img, 'read')]
                if real_files:
                    new_data['images'] = real_files
                else:
                    new_data.pop('images', None)
            elif isinstance(images, str):
                # Одиночная строка URL — игнорируем
                new_data.pop('images', None)

        # 1. Обработка "[]" (строка вместо пустого списка)
        if new_data.get('recipe_items') == '[]':
            new_data['recipe_items'] = []
        if new_data.get('additional_prices') == '[]':
            new_data['additional_prices'] = []

        # 2. Обработка indexed fields: recipe_items[0][expense]
        if 'recipe_items' not in new_data:
            recipe_items = parse_indexed_fields(data, 'recipe_items')
            if recipe_items:
                new_data['recipe_items'] = recipe_items

        # 3. Обработка indexed fields: additional_prices[0][name]
        if 'additional_prices' not in new_data:
            additional_prices = parse_indexed_fields(data, 'additional_prices')
            if additional_prices:
                new_data['additional_prices'] = additional_prices

        return super().to_internal_value(new_data)

    def update(self, instance, validated_data):
        """Обновление товара с изображениями, рецептами, доп ценами и авто-подтягиванием универсальных."""
        from .models import ApplyType, ExpenseType as ET
        images_data = validated_data.pop('images', None)
        recipe_items_data = validated_data.pop('recipe_items', None)
        additional_prices_data = validated_data.pop('additional_prices', None)

        # Авто-восстановление is_available при пополнении остатка
        new_stock = validated_data.get('stock_quantity')
        if new_stock is not None and new_stock > Decimal('0'):
            if 'is_available' not in validated_data:
                validated_data['is_available'] = True
            elif (
                not validated_data['is_available']
                and not instance.is_available
                and new_stock > instance.stock_quantity
            ):
                # Мобильный клиент при PUT может прислать устаревший is_available=False из GET
                validated_data['is_available'] = True

        # Обновляем поля товара
        instance = super().update(instance, validated_data)

        # 1. ИЗОБРАЖЕНИЯ (APPEND)
        if images_data:
            # Находим следующий свободный order
            max_order = (
                instance.images.order_by('-order')
                .values_list('order', flat=True)
                .first()
            )
            next_order = (max_order + 1) if max_order is not None else 0
            current_count = instance.images.count()

            for i, image in enumerate(images_data):
                if current_count + i < 3:
                    ProductImage.objects.create(
                        product=instance,
                        image=image,
                        order=next_order + i
                    )

        # 2. РЕЦЕПТЫ (REPLACE)
        if recipe_items_data is not None:
            ProductRecipe.objects.filter(product=instance).delete()
            # Сначала Сюзерен — иначе proportion у Civilian не рассчитается
            suzerain_items = [i for i in recipe_items_data
                              if i['expense'].expense_status == ExpenseStatus.SUZERAIN]
            other_items = [i for i in recipe_items_data
                           if i['expense'].expense_status != ExpenseStatus.SUZERAIN]
            for item in suzerain_items + other_items:
                ProductRecipe.objects.create(
                    product=instance,
                    **item
                )

            # Автоматически подтягиваем универсальные физические расходы
            existing_expense_ids = set(
                ProductRecipe.objects.filter(product=instance).values_list('expense_id', flat=True)
            )
            universal_physical = Expense.objects.filter(
                apply_type=ApplyType.UNIVERSAL,
                expense_type=ET.PHYSICAL,
                is_active=True
            ).exclude(id__in=existing_expense_ids)

            for expense in universal_physical:
                ProductRecipe.objects.create(
                    product=instance,
                    expense=expense,
                    quantity_per_unit=expense.default_quantity_per_unit
                )

        # 3. ДОП ЦЕНЫ (SMART UPSERT)
        if additional_prices_data is not None:
            incoming_ids = set()
            for ap_data in additional_prices_data:
                ap_id = ap_data.get('id')
                if ap_id:
                    # Обновляем существующую
                    AdditionalPrice.objects.filter(
                        pk=ap_id, product=instance
                    ).update(
                        name=ap_data['name'],
                        price=ap_data['price'],
                        is_active=ap_data.get('is_active', True),
                    )
                    incoming_ids.add(ap_id)
                else:
                    # Создаём новую
                    new_ap = AdditionalPrice.objects.create(
                        product=instance,
                        name=ap_data['name'],
                        price=ap_data['price'],
                        is_active=ap_data.get('is_active', True),
                    )
                    incoming_ids.add(new_ap.pk)
            # Удаляем доп цены, которые не пришли в запросе
            instance.additional_prices.exclude(pk__in=incoming_ids).delete()

        # Refresh для корректного ответа
        instance = Product.objects.prefetch_related(
            'images', 'recipe_items__expense', 'additional_prices'
        ).get(pk=instance.pk)

        return instance


class ProductCreateSerializer(serializers.ModelSerializer):
    """Создание товара."""

    images = serializers.ListField(
        child=serializers.ImageField(),
        max_length=3,
        required=False,
        write_only=True
    )
    recipe_items = ProductRecipeNestedSerializer(many=True, required=False)
    additional_prices = AdditionalPriceNestedSerializer(many=True, required=False)

    # Read-only поля для ответа
    images_read = serializers.SerializerMethodField(read_only=True)
    recipe_items_read = ProductRecipeSerializer(
        source='recipe_items', many=True, read_only=True
    )
    additional_prices_read = AdditionalPriceSerializer(
        source='additional_prices', many=True, read_only=True
    )
    unit_display = serializers.CharField(
        source='get_unit_display', read_only=True
    )
    price_per_100g = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True
    )

    class Meta:
        model = Product
        fields = [
            'id',
            'name',
            'description',
            'unit',
            'unit_display',
            'is_weight_based',
            'is_bonus',
            'average_cost_price',
            'markup_percentage',
            'manual_price',
            'final_price',
            'price_per_100g',
            'stock_quantity',
            'is_active',
            'is_available',
            'popularity_weight',
            'images',
            'images_read',
            'recipe_items',
            'recipe_items_read',
            'additional_prices',
            'additional_prices_read',
            'created_at',
        ]
        read_only_fields = [
            'id', 'final_price', 'price_per_100g', 'is_available', 'created_at'
        ]

    @extend_schema_field(serializers.ListSerializer(child=serializers.DictField()))
    def get_images_read(self, obj) -> List[Dict[str, Any]]:
        """Возвращает список изображений для ответа."""
        request = self.context.get('request')
        images = []
        for img in obj.images.all()[:3]:
            image_url = None
            preview_url = None
            if img.image:
                image_url = request.build_absolute_uri(img.image.url) if request else img.image.url
            if img.preview:
                preview_url = request.build_absolute_uri(img.preview.url) if request else img.preview.url
            images.append({
                'id': img.id,
                'image': image_url,
                'preview': preview_url or image_url,
                'order': img.order
            })
        return images

    def to_representation(self, instance):
        """Переименовываем *_read → * в ответе."""
        rep = super().to_representation(instance)
        if 'images_read' in rep:
            rep['images'] = rep.pop('images_read')
        if 'recipe_items_read' in rep:
            rep['recipe_items'] = rep.pop('recipe_items_read')
        if 'additional_prices_read' in rep:
            rep['additional_prices'] = rep.pop('additional_prices_read')
        return rep

    def validate_name(self, value):
        """Проверка уникальности."""
        if Product.objects.filter(name__iexact=value.strip()).exists():
            raise serializers.ValidationError(
                f'Товар с названием "{value}" уже существует'
            )
        return value.strip()

    def validate_images(self, value):
        """Валидация размера изображений (макс 5 МБ)."""
        for image in value:
            validate_image_size(image)
        return value

    def to_internal_value(self, data):
        """Обработка indexed fields для recipe_items и additional_prices."""
        if hasattr(data, 'getlist'):
            new_data = data.dict()
            if 'images' in data:
                new_data['images'] = data.getlist('images')
        else:
            new_data = data.copy()

        # 1. Обработка "[]"
        if new_data.get('recipe_items') == '[]':
            new_data['recipe_items'] = []
        if new_data.get('additional_prices') == '[]':
            new_data['additional_prices'] = []

        # 2. Обработка indexed fields
        if 'recipe_items' not in new_data:
            recipe_items = parse_indexed_fields(data, 'recipe_items')
            if recipe_items:
                new_data['recipe_items'] = recipe_items

        # 3. Обработка indexed fields для additional_prices
        if 'additional_prices' not in new_data:
            additional_prices = parse_indexed_fields(data, 'additional_prices')
            if additional_prices:
                new_data['additional_prices'] = additional_prices

        return super().to_internal_value(new_data)

    def validate(self, attrs):
        """Валидация."""
        if attrs.get('is_weight_based') and attrs.get('unit') != 'kg':
            raise serializers.ValidationError({
                'unit': 'Весовые товары должны быть в кг'
            })

        if attrs.get('is_weight_based') and attrs.get('is_bonus'):
            raise serializers.ValidationError({
                'is_bonus': 'Весовые товары не могут быть бонусными'
            })

        return attrs

    def create(self, validated_data):
        """Создание товара с изображениями, рецептами, доп ценами и авто-подтягиванием универсальных."""
        from .models import ApplyType, ExpenseType as ET
        images_data = validated_data.pop('images', [])
        recipe_items_data = validated_data.pop('recipe_items', [])
        additional_prices_data = validated_data.pop('additional_prices', [])

        product = Product.objects.create(**validated_data)

        # Создаём изображения
        for i, image in enumerate(images_data[:3]):
            ProductImage.objects.create(
                product=product,
                image=image,
                order=i
            )

        # Создаём рецепты: сначала Сюзерен, потом остальные,
        # иначе proportion не рассчитается для Civilian (Сюзерен ещё не в БД)
        suzerain_items = [i for i in recipe_items_data
                          if i['expense'].expense_status == ExpenseStatus.SUZERAIN]
        other_items = [i for i in recipe_items_data
                       if i['expense'].expense_status != ExpenseStatus.SUZERAIN]
        for item in suzerain_items + other_items:
            ProductRecipe.objects.create(
                product=product,
                **item
            )

        # Автоматически подтягиваем универсальные физические расходы
        existing_expense_ids = set(
            ProductRecipe.objects.filter(product=product).values_list('expense_id', flat=True)
        )
        universal_physical = Expense.objects.filter(
            apply_type=ApplyType.UNIVERSAL,
            expense_type=ET.PHYSICAL,
            is_active=True
        ).exclude(id__in=existing_expense_ids)

        for expense in universal_physical:
            ProductRecipe.objects.create(
                product=product,
                expense=expense,
                quantity_per_unit=expense.default_quantity_per_unit
            )

        # Создаём доп цены
        for ap_data in additional_prices_data:
            AdditionalPrice.objects.create(
                product=product,
                name=ap_data['name'],
                price=ap_data['price'],
                is_active=ap_data.get('is_active', True),
            )

        # Prefetch для корректного ответа
        product = Product.objects.prefetch_related(
            'images', 'recipe_items__expense', 'additional_prices'
        ).get(pk=product.pk)

        return product


# =============================================================================
# PRODUCTION BATCH SERIALIZERS
# =============================================================================

class ProductionBatchSerializer(serializers.ModelSerializer):
    """Сериализатор производственной партии."""

    product_name = serializers.CharField(source='product.name', read_only=True)
    input_type_display = serializers.CharField(source='get_input_type_display', read_only=True)

    class Meta:
        model = ProductionBatch
        fields = [
            'id',
            'product',
            'product_name',
            'date',
            'quantity_produced',
            'total_physical_cost',
            'total_overhead_cost',
            'cost_per_unit',
            'input_type',
            'input_type_display',
            'notes',
            'created_at',
            'updated_at'
        ]
        read_only_fields = [
            'id', 'total_physical_cost', 'total_overhead_cost',
            'cost_per_unit', 'created_at', 'updated_at'
        ]


class ProductionCalculateSerializer(serializers.Serializer):
    """
    Расчёт производства (два сценария).

    СЦЕНАРИЙ 1: От количества товара
    {
        "input_type": "quantity",
        "quantity": 200
    }

    СЦЕНАРИЙ 2: От объёма Сюзерена
    {
        "input_type": "suzerain",
        "suzerain_quantity": 2.0
    }
    """

    input_type = serializers.ChoiceField(
        choices=['quantity', 'suzerain'],
        help_text='Тип ввода: quantity (от количества) или suzerain (от Сюзерена)'
    )

    quantity = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        min_value=Decimal('0.01'),
        help_text='Количество товара (для input_type=quantity)'
    )

    suzerain_quantity = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        min_value=Decimal('0.01'),
        help_text='Количество Сюзерена в кг/шт (для input_type=suzerain)'
    )

    def validate(self, attrs):
        """Валидация."""
        input_type = attrs.get('input_type')

        if input_type == 'quantity':
            if not attrs.get('quantity'):
                raise serializers.ValidationError({
                    'quantity': 'Укажите quantity для input_type=quantity'
                })
        elif input_type == 'suzerain':
            if not attrs.get('suzerain_quantity'):
                raise serializers.ValidationError({
                    'suzerain_quantity': 'Укажите suzerain_quantity для input_type=suzerain'
                })

        return attrs


class ProductionBatchCreateSerializer(serializers.Serializer):
    """
    Создание производственной партии.

    ПРИМЕР:
    {
        "input_type": "quantity",
        "quantity": 200,
        "date": "2026-01-02",
        "notes": "Производство пельменей"
    }
    """

    input_type = serializers.ChoiceField(choices=['quantity', 'suzerain'])
    quantity = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        min_value=Decimal('0.01')
    )
    suzerain_quantity = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        min_value=Decimal('0.01')
    )
    date = serializers.DateField(required=False, default=date.today)
    notes = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        """Валидация."""
        input_type = attrs.get('input_type')

        if input_type == 'quantity' and not attrs.get('quantity'):
            raise serializers.ValidationError({
                'quantity': 'Укажите quantity'
            })

        if input_type == 'suzerain' and not attrs.get('suzerain_quantity'):
            raise serializers.ValidationError({
                'suzerain_quantity': 'Укажите suzerain_quantity'
            })

        return attrs


# =============================================================================
# PARTNER EXPENSE SERIALIZERS
# =============================================================================

class PartnerExpenseCreateSerializer(serializers.ModelSerializer):
    """Создание расхода партнёра."""

    class Meta:
        model = PartnerExpense
        fields = ['amount', 'description', 'date']

    def validate_amount(self, value):
        if value <= Decimal('0'):
            raise serializers.ValidationError('Сумма должна быть больше 0')
        return value


class PartnerExpenseListSerializer(serializers.ModelSerializer):
    """Список расходов партнёра."""

    class Meta:
        model = PartnerExpense
        fields = ['id', 'amount', 'description', 'date', 'created_at']
        read_only_fields = fields


# =============================================================================
# ACCOUNTING DATA SERIALIZERS (Экран "Учёт данных")
# =============================================================================

class MechanicalExpenseItemSerializer(serializers.Serializer):
    """Элемент механического расхода для учёта."""
    expense_id = serializers.IntegerField()
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal('0'))


class ProductionBatchItemSerializer(serializers.Serializer):
    """Элемент производственной партии для учёта."""
    product_id = serializers.IntegerField()
    input_type = serializers.ChoiceField(choices=['quantity', 'suzerain'])
    quantity = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, min_value=Decimal('0.01')
    )
    suzerain_quantity = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, min_value=Decimal('0.01')
    )
    date = serializers.DateField(required=False)
    notes = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        input_type = attrs.get('input_type')
        if input_type == 'quantity' and not attrs.get('quantity'):
            raise serializers.ValidationError({'quantity': 'Обязательно для input_type=quantity'})
        if input_type == 'suzerain' and not attrs.get('suzerain_quantity'):
            raise serializers.ValidationError({'suzerain_quantity': 'Обязательно для input_type=suzerain'})
        return attrs


class RecipeItemSerializer(serializers.Serializer):
    """Элемент котлованской части — рецепт (связь товар-расход)."""
    product_id = serializers.IntegerField()
    expense_id = serializers.IntegerField()
    absolute_quantity = serializers.DecimalField(
        max_digits=12, decimal_places=4, required=False, allow_null=True
    )
    product_quantity = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, allow_null=True
    )
    quantity_per_unit = serializers.DecimalField(
        max_digits=12, decimal_places=4, required=False, allow_null=True
    )
    proportion = serializers.DecimalField(
        max_digits=10, decimal_places=3, required=False, allow_null=True
    )


class AccountingDataSaveSerializer(serializers.Serializer):
    """Сериализатор для сохранения данных учёта (механика + котлован + партии)."""
    mechanical_expenses = MechanicalExpenseItemSerializer(many=True, required=False, default=[])
    recipe_items = RecipeItemSerializer(many=True, required=False, default=[])
    production_batches = ProductionBatchItemSerializer(many=True, required=False, default=[])


# =============================================================================
# ОБРАТНАЯ СОВМЕСТИМОСТЬ
# =============================================================================

class ProductExpenseRelationSerializer(serializers.ModelSerializer):
    """
    УСТАРЕЛО! Для обратной совместимости.
    Используйте ProductRecipeSerializer вместо этого.
    """

    product_name = serializers.CharField(source='product.name', read_only=True)
    expense_name = serializers.CharField(source='expense.name', read_only=True)

    class Meta:
        model = ProductExpenseRelation
        fields = [
            'id',
            'product',
            'product_name',
            'expense',
            'expense_name',
            'proportion',
            'created_at'
        ]
        read_only_fields = ['id', 'created_at']