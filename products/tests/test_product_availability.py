"""Регрессионные тесты восстановления is_available при пополнении остатка товара."""

from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory, TestCase
from rest_framework import status
from rest_framework.test import APIClient

from orders.models import (
    PartnerRequest,
    PartnerRequestItem,
    PartnerRequestType,
    StoreOrder,
    StoreOrderItem,
    StoreOrderStatus,
)
from orders.services import PartnerRequestService
from products.admin import ProductAdmin
from products.models import (
    Expense,
    ExpenseStatus,
    ExpenseType,
    Product,
    ProductRecipe,
)
from products.services import ProductionService
from stores.models import City, PartnerInventory, Region, Store
from users.models import User


class ProductAvailabilityTest(TestCase):
    """Тесты видимости и авто-восстановления флага is_available."""

    def setUp(self):
        self.admin_client = APIClient()
        self.partner_client = APIClient()

        self.admin = User.objects.create_user(
            phone='+996700200001',
            email='avail_admin@test.com',
            name='Admin',
            second_name='User',
            password='pass',
            role='admin',
            is_active=True,
        )
        self.partner = User.objects.create_user(
            phone='+996700200002',
            email='avail_partner@test.com',
            name='Partner',
            second_name='User',
            password='pass',
            role='partner',
            is_active=True,
        )
        self.store_user = User.objects.create_user(
            phone='+996700200003',
            email='avail_store@test.com',
            name='Store',
            second_name='User',
            password='pass',
            role='store',
            is_active=True,
        )

        self.admin_client.force_authenticate(user=self.admin)
        self.partner_client.force_authenticate(user=self.partner)

        self.product = Product.objects.create(
            name='Курица тест',
            unit='kg',
            is_weight_based=True,
            manual_price=Decimal('250.00'),
            stock_quantity=Decimal('100.00'),
            is_active=True,
            is_available=False,
        )

    def test_admin_sees_unavailable_product_partner_does_not(self):
        """Админ видит товар с is_available=False, партнёр — нет."""
        admin_resp = self.admin_client.get('/api/products/products/')
        partner_resp = self.partner_client.get('/api/products/products/')

        self.assertEqual(admin_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(partner_resp.status_code, status.HTTP_200_OK)

        admin_ids = [item['id'] for item in admin_resp.data['results']]
        partner_ids = [item['id'] for item in partner_resp.data['results']]

        self.assertIn(self.product.id, admin_ids)
        self.assertNotIn(self.product.id, partner_ids)

    def test_patch_replenish_stock_restores_is_available(self):
        """PATCH stock_quantity > 0 без is_available восстанавливает is_available=True."""
        self.product.stock_quantity = Decimal('0.00')
        self.product.is_available = False
        self.product.save(update_fields=['stock_quantity', 'is_available'])

        resp = self.admin_client.patch(
            f'/api/products/products/{self.product.id}/',
            {'stock_quantity': '500.00'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        self.product.refresh_from_db()
        self.assertTrue(self.product.is_available)

        partner_resp = self.partner_client.get('/api/products/products/')
        partner_ids = [item['id'] for item in partner_resp.data['results']]
        self.assertIn(self.product.id, partner_ids)

    def test_put_with_stale_is_available_false_and_increased_stock_restores_true(self):
        """PUT с увеличенным stock_quantity и устаревшим is_available=false восстанавливает is_available=True."""
        self.product.stock_quantity = Decimal('0.00')
        self.product.is_available = False
        self.product.save(update_fields=['stock_quantity', 'is_available'])

        resp = self.admin_client.put(
            f'/api/products/products/{self.product.id}/',
            {
                'name': self.product.name,
                'unit': self.product.unit,
                'is_weight_based': True,
                'stock_quantity': '1000.00',
                'is_active': True,
                'is_available': False,
            },
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        self.product.refresh_from_db()
        self.assertTrue(self.product.is_available)

    def test_explicit_patch_is_available_false_preserved(self):
        """Явное скрытие товара (PATCH is_available=false) с остатком на складе сохраняется."""
        self.product.is_available = True
        self.product.save(update_fields=['is_available'])

        resp = self.admin_client.patch(
            f'/api/products/products/{self.product.id}/',
            {'is_available': False},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        self.product.refresh_from_db()
        self.assertFalse(self.product.is_available)

        # Even if stock_quantity is sent equal to current stock while explicitly hiding
        resp2 = self.admin_client.patch(
            f'/api/products/products/{self.product.id}/',
            {'stock_quantity': '100.00', 'is_available': False},
            format='json',
        )
        self.assertEqual(resp2.status_code, status.HTTP_200_OK)
        self.product.refresh_from_db()
        self.assertFalse(self.product.is_available)

    def test_production_service_restores_is_available(self):
        """ProductionService.create_batch_from_quantity и create_batch_from_suzerain восстанавливают is_available=True."""
        suzerain = Expense.objects.create(
            name='Сюзерен мясо',
            expense_type=ExpenseType.PHYSICAL,
            expense_status=ExpenseStatus.SUZERAIN,
            unit_type='per_weight',
            price_per_unit=Decimal('100.00'),
            is_active=True,
        )
        ProductRecipe.objects.create(
            product=self.product,
            expense=suzerain,
            quantity_per_unit=Decimal('0.5000'),
        )

        # 1. create_batch_from_quantity
        self.product.stock_quantity = Decimal('0.00')
        self.product.is_available = False
        self.product.save(update_fields=['stock_quantity', 'is_available'])

        ProductionService.create_batch_from_quantity(
            product_id=self.product.id,
            quantity=Decimal('20.00'),
            date=date.today(),
        )
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, Decimal('20.00'))
        self.assertTrue(self.product.is_available)

        # 2. create_batch_from_suzerain
        self.product.stock_quantity = Decimal('0.00')
        self.product.is_available = False
        self.product.save(update_fields=['stock_quantity', 'is_available'])

        ProductionService.create_batch_from_suzerain(
            product_id=self.product.id,
            suzerain_quantity=Decimal('5.00'),
            date=date.today(),
        )
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, Decimal('10.00'))
        self.assertTrue(self.product.is_available)

    def test_remove_from_basket_restores_is_available(self):
        """Возврат товаров из корзины на склад восстанавливает is_available=True."""
        region = Region.objects.create(name='Avail Region')
        city = City.objects.create(name='Avail City', region=region)
        store = Store.objects.create(
            name='Avail Store',
            owner=self.store_user,
            address='Avail St 1',
            region=region,
            city=city,
            inn='123456789099',
            phone='+996555999001',
            owner_name='Owner',
            is_active=True,
            approval_status='approved',
        )

        product2 = Product.objects.create(
            name='Фарш тест',
            unit='piece',
            is_weight_based=False,
            manual_price=Decimal('200.00'),
            stock_quantity=Decimal('0.00'),
            is_active=True,
            is_available=False,
        )

        self.product.stock_quantity = Decimal('0.00')
        self.product.is_available = False
        self.product.save(update_fields=['stock_quantity', 'is_available'])

        order = StoreOrder.objects.create(
            order_type='preorder',
            store=store,
            partner=self.partner,
            created_by=self.store_user,
            status=StoreOrderStatus.IN_TRANSIT,
            total_amount=Decimal('3500.00'),
        )
        StoreOrderItem.objects.create(
            order=order,
            product=self.product,
            quantity=Decimal('10.00'),
            price=Decimal('250.00'),
            total=Decimal('2500.00'),
        )
        StoreOrderItem.objects.create(
            order=order,
            product=product2,
            quantity=Decimal('5.00'),
            price=Decimal('200.00'),
            total=Decimal('1000.00'),
        )

        PartnerInventory.objects.create(
            partner=self.partner,
            product=self.product,
            quantity=Decimal('10.00'),
            reserved_quantity=Decimal('10.00'),
        )
        PartnerInventory.objects.create(
            partner=self.partner,
            product=product2,
            quantity=Decimal('5.00'),
            reserved_quantity=Decimal('5.00'),
        )

        resp = self.partner_client.post(
            f'/api/stores/stores/{store.id}/basket/remove/',
            {
                'items_to_remove': [self.product.id],
                'items_to_modify': [{'product_id': product2.id, 'quantity_to_remove': 2}],
            },
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        self.product.refresh_from_db()
        product2.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, Decimal('10.00'))
        self.assertTrue(self.product.is_available)
        self.assertEqual(product2.stock_quantity, Decimal('2.00'))
        self.assertTrue(product2.is_available)

    def test_admin_save_model_restores_is_available(self):
        """ProductAdmin.save_model восстанавливает is_available=True при изменении stock_quantity > 0."""
        self.product.stock_quantity = Decimal('0.00')
        self.product.is_available = False
        self.product.save(update_fields=['stock_quantity', 'is_available'])

        admin_instance = ProductAdmin(Product, AdminSite())
        request = RequestFactory().post('/admin/products/product/')
        request.user = self.admin

        self.product.stock_quantity = Decimal('250.00')
        form = MagicMock()
        form.changed_data = ['stock_quantity']

        admin_instance.save_model(request, self.product, form, change=True)
        self.product.refresh_from_db()
        self.assertTrue(self.product.is_available)

    def test_end_to_end_deplete_and_replenish_visibility(self):
        """Сквозной сценарий: исчерпание остатка -> скрытие от партнёра -> пополнение -> снова видим."""
        self.product.stock_quantity = Decimal('50.00')
        self.product.is_available = True
        self.product.save(update_fields=['stock_quantity', 'is_available'])

        # Партнёр запрашивает весь остаток
        req = PartnerRequest.objects.create(
            partner=self.partner,
            request_type=PartnerRequestType.REQUEST,
        )
        PartnerRequestItem.objects.create(
            request=req,
            product=self.product,
            quantity=Decimal('50.00'),
            weight=Decimal('50.00'),
            price_at_request=self.product.final_price,
        )
        PartnerRequestService.approve_request(request=req, approved_by=self.admin)

        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, Decimal('0.00'))
        self.assertFalse(self.product.is_available)

        # Партнёр больше не видит товар в каталоге
        partner_resp = self.partner_client.get('/api/products/products/')
        partner_ids = [item['id'] for item in partner_resp.data['results']]
        self.assertNotIn(self.product.id, partner_ids)

        # Админ пополняет остаток через PATCH
        patch_resp = self.admin_client.patch(
            f'/api/products/products/{self.product.id}/',
            {'stock_quantity': '1000.00'},
            format='json',
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_200_OK)

        self.product.refresh_from_db()
        self.assertTrue(self.product.is_available)

        # Партнёр снова видит товар
        partner_resp_after = self.partner_client.get('/api/products/products/')
        partner_ids_after = [item['id'] for item in partner_resp_after.data['results']]
        self.assertIn(self.product.id, partner_ids_after)
