# ============================
# WOLLOYEWA STORE BOT - CELERY TASKS
# ============================
"""Background task definitions for Celery workers."""

import asyncio
from datetime import datetime
from typing import Any

from core.logger import logger
from infrastructure.workers.celery_app import celery_app


def _run_async(coroutine):
    """Run an asynchronous notification inside a synchronous worker task."""
    return asyncio.run(coroutine)


async def _with_task_dedup(task_name: str, data: dict[str, Any], operation):
    """Prevent repeated execution of the same task for a short retention window."""
    from infrastructure.queues.task_deduplicator import TaskDeduplicator

    deduplicator = TaskDeduplicator(retention_hours=24)
    if await deduplicator.is_duplicate(task_name, data):
        return {"deduplicated": True}

    await deduplicator.register_task(task_name, data)
    try:
        result = await operation()
        await deduplicator.complete_task(task_name, data, {"status": "completed"})
        return result
    except Exception:
        await deduplicator.complete_task(task_name, data, {"status": "failed"})
        raise


async def _add_dead_letter(task_name: str, data: dict[str, Any], error: Exception) -> None:
    """Persist exhausted task failures when Redis is available."""
    try:
        from infrastructure.queues.dead_letter_handler import DeadLetterHandler

        await DeadLetterHandler().add(
            item_id=self_task_id(task_name, data),
            task=task_name,
            data=data,
            error=str(error),
            queue_name="default",
            original_priority=5,
            retry_count=0,
        )
    except Exception as dead_letter_error:
        logger.warning(
            "Could not add failed task %s to dead letter queue (%s)",
            task_name,
            type(dead_letter_error).__name__,
        )


def self_task_id(task_name: str, data: dict[str, Any]) -> str:
    """Build a stable best-effort identifier for a dead-letter entry."""
    import hashlib
    import json

    payload = json.dumps({"task": task_name, "data": data}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


# ============================
# Order Tasks
# ============================


@celery_app.task(name="process_order", bind=True, max_retries=3)
def process_order_task(self, order_id: int) -> dict[str, Any]:
    """
    Process an order after creation.

    Args:
        order_id: Order ID

    Returns:
        Processing result
    """
    logger.info(f"Processing order {order_id}")

    try:
        async def process() -> dict[str, Any]:
            from apps.orders.schemas import OrderStatusUpdate
            from apps.orders.services import OrderService
            from core.constants import OrderStatus
            from infrastructure.database.session import transaction_session

            async with transaction_session() as db:
                order_service = OrderService(db)
                order = await order_service.get_order(order_id)
                if order.status == OrderStatus.PENDING.value:
                    order = await order_service.update_order_status(
                        order_id,
                        OrderStatusUpdate(status=OrderStatus.CONFIRMED.value),
                        user_id=None,
                    )
                return {
                    "order_id": order_id,
                    "status": str(order.status),
                    "processed_at": datetime.utcnow().isoformat(),
                }

        return _run_async(
            _with_task_dedup("process_order", {"order_id": order_id}, process)
        )

    except Exception as e:
        logger.error(f"Failed to process order {order_id}: {e}")
        _run_async(_add_dead_letter("process_order", {"order_id": order_id}, e))
        # Retry with exponential backoff
        self.retry(exc=e, countdown=60 * (2**self.request.retries))
        raise


@celery_app.task(name="send_order_confirmation", bind=True, max_retries=3)
def send_order_confirmation_task(self, order_id: int, user_id: int) -> bool:
    """
    Send order confirmation notification.

    Args:
        order_id: Order ID
        user_id: User ID

    Returns:
        True if sent successfully
    """
    logger.info(f"Sending order confirmation for order {order_id} to user {user_id}")

    try:
        async def send_confirmation() -> bool:
            from apps.orders.models import Order
            from apps.users.models import User
            from infrastructure.database.session import get_db_session

            async for db in get_db_session():
                order = await db.get(Order, order_id)
                user = await db.get(User, user_id)
                break
            else:
                raise LookupError("Database session unavailable")

            if order is None:
                raise LookupError(f"Order {order_id} is not available")
            if user is None:
                raise LookupError(f"User {user_id} is not available")

            delivered = False
            if user.email:
                from infrastructure.notifications.email_service import send_email

                delivered = await send_email(
                    user.email,
                    f"Order #{order.order_number} confirmed",
                    template="order_confirmation",
                    template_data={
                        "name": user.full_name,
                        "order_number": order.order_number,
                        "total": str(order.total),
                    },
                ) or delivered
            if user.telegram_id:
                from infrastructure.notifications.telegram_notifier import send_telegram_message

                delivered = await send_telegram_message(
                    user.telegram_id,
                    f"Order #{order.order_number} confirmed. Total: {order.total} ETB.",
                ) or delivered
            return delivered

        return _run_async(send_confirmation())

    except Exception as e:
        logger.error(f"Failed to send order confirmation: {e}")
        self.retry(exc=e, countdown=60)
        return False


@celery_app.task(name="update_order_status", bind=True, max_retries=3)
def update_order_status_task(
    self, order_id: int, new_status: str, reason: str | None = None
) -> bool:
    """
    Update order status.

    Args:
        order_id: Order ID
        new_status: New order status
        reason: Status change reason

    Returns:
        True if updated successfully
    """
    logger.info(f"Updating order {order_id} status to {new_status}")

    try:
        async def update_status() -> bool:
            from apps.orders.schemas import OrderStatusUpdate
            from apps.orders.services import OrderService
            from infrastructure.database.session import transaction_session

            async with transaction_session() as db:
                await OrderService(db).update_order_status(
                    order_id,
                    OrderStatusUpdate(status=new_status, reason=reason),
                    user_id=None,
                )
            return True

        return _run_async(update_status())

    except Exception as e:
        logger.error(f"Failed to update order status: {e}")
        self.retry(exc=e, countdown=30)
        return False


# ============================
# Notification Tasks
# ============================


@celery_app.task(name="send_email", bind=True, max_retries=3)
def send_email_task(
    self,
    to: str,
    subject: str,
    content: str,
    template: str | None = None,
    template_data: dict | None = None,
) -> bool:
    """
    Send email asynchronously.

    Args:
        to: Recipient email
        subject: Email subject
        content: Email content
        template: Template name
        template_data: Template data

    Returns:
        True if sent successfully
    """
    logger.info(f"Sending email to {to}")

    try:
        from infrastructure.notifications.email_service import send_email

        return _run_async(send_email(to, subject, content, template, template_data))

    except Exception as e:
        logger.error(f"Failed to send email: {e}")
        self.retry(exc=e, countdown=60)
        return False


@celery_app.task(name="send_sms", bind=True, max_retries=3)
def send_sms_task(self, to: str, message: str) -> bool:
    """
    Send SMS asynchronously.

    Args:
        to: Recipient phone number
        message: SMS content

    Returns:
        True if sent successfully
    """
    logger.info(f"Sending SMS to {to}")

    try:
        from infrastructure.notifications.sms_gateway import send_sms

        return _run_async(send_sms(to, message))

    except Exception as e:
        logger.error(f"Failed to send SMS: {e}")
        self.retry(exc=e, countdown=30)
        return False


@celery_app.task(name="send_telegram", bind=True, max_retries=3)
def send_telegram_task(self, chat_id: int, message: str) -> bool:
    """
    Send Telegram message asynchronously.

    Args:
        chat_id: Telegram chat ID
        message: Message content

    Returns:
        True if sent successfully
    """
    logger.info(f"Sending Telegram message to {chat_id}")

    try:
        from infrastructure.notifications.telegram_notifier import send_telegram_message

        return _run_async(send_telegram_message(chat_id, message))

    except Exception as e:
        logger.error(f"Failed to send Telegram message: {e}")
        self.retry(exc=e, countdown=30)
        return False


@celery_app.task(name="send_lifecycle_notification", bind=True, max_retries=5)
def send_lifecycle_notification_task(
    self,
    event_name: str,
    event_data: dict[str, Any],
) -> bool:
    """Deliver a domain-event notification after its transaction has committed."""
    try:
        from infrastructure.notifications.lifecycle import dispatch_lifecycle_notification

        _run_async(dispatch_lifecycle_notification(event_name, event_data))
        return True
    except Exception as exc:
        logger.exception("Lifecycle notification task failed for %s", event_name)
        raise self.retry(
            exc=exc,
            countdown=min(300, 15 * (2**self.request.retries)),
        ) from exc


@celery_app.task(name="send_user_broadcast", bind=True, max_retries=3)
def send_user_broadcast_task(self, broadcast_type: str, message: str) -> dict[str, int]:
    """Deliver an approved user broadcast outside the Telegram update handler."""
    try:
        return _run_async(_dispatch_user_broadcast(broadcast_type, message))
    except Exception as exc:
        logger.exception("Broadcast delivery failed")
        raise self.retry(exc=exc, countdown=30) from exc


@celery_app.task(name="send_vendor_application_review", bind=True, max_retries=5)
def send_vendor_application_review_task(self, vendor_id: int) -> bool:
    """Send the vendor application and license document to admins asynchronously."""
    try:
        return _run_async(_dispatch_vendor_application_review(vendor_id))
    except Exception as exc:
        logger.exception("Vendor application notification failed for vendor %s", vendor_id)
        raise self.retry(exc=exc, countdown=min(300, 15 * (2**self.request.retries))) from exc


async def _dispatch_vendor_application_review(vendor_id: int) -> bool:
    from telegram import Bot

    from apps.users.models import User, Vendor
    from bot.handlers.vendor_registration import notify_admins
    from core.config import settings
    from infrastructure.database.session import transaction_session

    async with transaction_session() as db:
        vendor = await db.get(Vendor, vendor_id)
        if vendor is None:
            raise LookupError(f"Vendor application {vendor_id} is not available")
        user = await db.get(User, vendor.user_id)
        if user is None:
            raise LookupError(f"Vendor applicant for application {vendor_id} is not available")
        applicant = user.full_name
        username = user.username
        telegram_id = user.telegram_id
        application = {
            "business_name": vendor.business_name,
            "business_license": vendor.business_license or "",
            "tin_number": vendor.tin_number or "",
            "license_document_type": vendor.license_document_type or "document",
            "license_document_file_id": vendor.license_document_file_id,
            "business_category": vendor.business_category or "",
            "business_address": vendor.business_address or "",
            "region": vendor.region or "",
            "city": vendor.city or "",
            "subcity": vendor.subcity or "",
            "specific_location": vendor.specific_location or "",
            "maps_link": vendor.maps_link,
            "business_phone": vendor.business_phone or "",
            "bank_name": vendor.bank_name or "",
            "bank_account_name": vendor.bank_account_name or "",
            "bank_account_number": vendor.bank_account_number or "",
        }
    async with Bot(token=settings.TELEGRAM_BOT_TOKEN) as bot:
        delivered = await notify_admins(
            bot,
            vendor_id=vendor_id,
            applicant=applicant,
            telegram_username=username,
            telegram_id=telegram_id,
            application=application,
        )
    if not delivered:
        raise RuntimeError("No administrators received the vendor application")
    return True


async def _dispatch_user_broadcast(broadcast_type: str, message: str) -> dict[str, int]:
    """Resolve eligible users and send a rate-limited Telegram broadcast."""
    from datetime import datetime, timedelta

    from apps.users.services import UserService
    from infrastructure.database.session import get_db_session
    from infrastructure.notifications.telegram_notifier import TelegramNotifier

    users = []
    async for db in get_db_session():
        user_service = UserService(db)
        if broadcast_type == "all":
            users = await user_service.user_repo.get_all(filters={"is_active": True})
        elif broadcast_type == "active":
            users = await user_service.user_repo.get_active_users(limit=10000)
        elif broadcast_type == "new":
            cutoff = datetime.utcnow() - timedelta(days=30)
            users = await user_service.user_repo.get_all(filters={"created_at__gte": cutoff})
        elif broadcast_type == "vendors":
            users = await user_service.user_repo.get_all(
                filters={"role": "vendor", "is_active": True}
            )
        break

    telegram_ids = list(
        dict.fromkeys(user.telegram_id for user in users if getattr(user, "telegram_id", None))
    )
    result = await TelegramNotifier().broadcast_to_users(telegram_ids, message)
    logger.info(
        "User broadcast completed: type=%s sent=%s failed=%s",
        broadcast_type,
        result["success"],
        result["failed"],
    )
    return result


# ============================
# Payment Tasks
# ============================


@celery_app.task(name="process_payment", bind=True, max_retries=3)
def process_payment_task(
    self,
    order_id: int,
    payment_method: str,
    amount: float,
) -> dict[str, Any]:
    """
    Process payment asynchronously.

    Args:
        order_id: Order ID
        payment_method: Payment method
        amount: Payment amount

    Returns:
        Payment result
    """
    logger.info(f"Processing payment for order {order_id}: {amount} ETB via {payment_method}")

    try:
        async def process() -> dict[str, Any]:
            from apps.orders.repository import OrderRepository
            from apps.orders.services import OrderService
            from infrastructure.database.session import transaction_session
            from infrastructure.payments.factory import process_payment

            async with transaction_session() as db:
                order = await OrderRepository(db).get_by_id(order_id)
                if order is None:
                    raise LookupError(f"Order {order_id} is not available")
                if str(order.total) != str(amount):
                    raise ValueError("Payment amount does not match the order total")

                response = await process_payment(
                    method=payment_method,
                    amount=order.total,
                    order_id=order.id,
                    order_number=order.order_number,
                    customer_name="",
                    customer_email="",
                    customer_phone=order.shipping_phone,
                )
                if not response.success or not response.transaction_id:
                    raise RuntimeError(response.message or "Payment gateway rejected initiation")

                await OrderService(db).update_payment_status(
                    order_id,
                    "pending",
                    response.transaction_id,
                )
                return {
                    "order_id": order_id,
                    "success": True,
                    "transaction_id": response.transaction_id,
                    "processed_at": datetime.utcnow().isoformat(),
                }

        return _run_async(
            _with_task_dedup(
                "process_payment",
                {
                    "order_id": order_id,
                    "payment_method": payment_method,
                    "amount": amount,
                },
                process,
            )
        )

    except Exception as e:
        logger.error(f"Payment processing failed for order {order_id}: {e}")
        self.retry(exc=e, countdown=120)
        raise


@celery_app.task(name="verify_payment", bind=True, max_retries=3)
def verify_payment_task(self, transaction_id: str) -> dict[str, Any]:
    """
    Verify payment status.

    Args:
        transaction_id: Payment transaction ID

    Returns:
        Verification result
    """
    logger.info(f"Verifying payment {transaction_id}")

    try:
        async def verify() -> dict[str, Any]:
            from apps.orders.repository import OrderRepository
            from apps.orders.services import OrderService
            from infrastructure.database.session import transaction_session
            from infrastructure.payments.factory import get_payment_provider

            async with transaction_session() as db:
                order = await OrderRepository(db).get_by_payment_transaction_id(transaction_id)
                if order is None:
                    raise LookupError("Payment transaction is not associated with an order")

                provider = await get_payment_provider(str(order.payment_method).lower())
                verification = await provider.verify_payment(transaction_id)
                verified = (
                    verification.verified
                    and verification.transaction_id == transaction_id
                    and verification.amount is not None
                    and str(verification.amount) == str(order.total)
                )
                if verified:
                    await OrderService(db).update_payment_status(
                        order.id,
                        "paid",
                        transaction_id,
                    )
                return {
                    "transaction_id": transaction_id,
                    "verified": verified,
                    "status": verification.status.value,
                }

        return _run_async(
            _with_task_dedup("verify_payment", {"transaction_id": transaction_id}, verify)
        )

    except Exception as e:
        logger.error(f"Payment verification failed: {e}")
        self.retry(exc=e, countdown=60)
        raise


# ============================
# Analytics Tasks
# ============================


@celery_app.task(name="update_analytics", bind=True)
def update_analytics_task(self) -> bool:
    """
    Update analytics data.
    """
    logger.info("Updating analytics data")

    try:
        async def update() -> bool:
            from apps.analytics.services import SalesAnalyticsService, UserAnalyticsService
            from infrastructure.database.session import get_db_session

            async for db in get_db_session():
                await SalesAnalyticsService(db).get_daily_sales(days=1)
                await UserAnalyticsService(db).get_active_users(days=1)
                break
            return True

        return _run_async(update())

    except Exception as e:
        logger.error(f"Failed to update analytics: {e}")
        return False


@celery_app.task(name="generate_report", bind=True)
def generate_report_task(
    self,
    report_type: str,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """
    Generate report asynchronously.

    Args:
        report_type: Type of report (sales, users, products)
        start_date: Start date
        end_date: End date

    Returns:
        Report data
    """
    logger.info(f"Generating {report_type} report from {start_date} to {end_date}")

    try:
        async def generate() -> dict[str, Any]:
            from datetime import timedelta

            from apps.analytics.services import SalesAnalyticsService
            from infrastructure.database.session import get_db_session

            end = datetime.fromisoformat(end_date) if end_date else datetime.utcnow()
            start = datetime.fromisoformat(start_date) if start_date else end - timedelta(days=1)

            async for db in get_db_session():
                service = SalesAnalyticsService(db)
                summary = await service.get_sales_summary(start, end)
                break
            else:
                raise RuntimeError("Database session unavailable")

            return {
                "report_type": report_type,
                "generated_at": datetime.utcnow().isoformat(),
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "summary": summary,
                "status": "completed",
            }

        return _run_async(generate())

    except Exception as e:
        logger.error(f"Failed to generate report: {e}")
        return {
            "report_type": report_type,
            "status": "failed",
            "error": str(e),
        }


# ============================
# Inventory Tasks
# ============================


@celery_app.task(name="update_inventory", bind=True)
def update_inventory_task(self, product_id: int, quantity_change: int) -> bool:
    """
    Update inventory asynchronously.

    Args:
        product_id: Product ID
        quantity_change: Change in quantity (positive or negative)

    Returns:
        True if updated successfully
    """
    logger.info(f"Updating inventory for product {product_id}: {quantity_change}")

    try:
        async def update() -> bool:
            from apps.inventory.services import InventoryService
            from infrastructure.database.session import transaction_session

            async with transaction_session() as db:
                service = InventoryService(db)
                if quantity_change > 0:
                    await service.add_stock(
                        product_id,
                        quantity_change,
                        reason="Celery inventory sync",
                    )
                elif quantity_change < 0:
                    await service.remove_stock(
                        product_id,
                        abs(quantity_change),
                        reason="Celery inventory sync",
                    )
                else:
                    return True
            return True

        return _run_async(
            _with_task_dedup(
                "update_inventory",
                {"product_id": product_id, "quantity_change": quantity_change},
                update,
            )
        )

    except Exception as e:
        logger.error(f"Failed to update inventory: {e}")
        return False


@celery_app.task(name="check_low_stock", bind=True)
def check_low_stock_task(self) -> dict[str, Any]:
    """
    Check for low stock products and send alerts.

    Returns:
        Alert results
    """
    logger.info("Checking low stock products")

    try:
        async def check() -> dict[str, Any]:
            from apps.inventory.services import InventoryService
            from infrastructure.database.session import get_db_session

            async for db in get_db_session():
                low_stock = await InventoryService(db).get_low_stock_products(limit=100)
                break
            else:
                raise RuntimeError("Database session unavailable")

            return {
                "checked_at": datetime.utcnow().isoformat(),
                "low_stock_count": len(low_stock),
                "alerts_sent": 0,
                "product_ids": [item.product_id for item in low_stock],
            }

        return _run_async(check())

    except Exception as e:
        logger.error(f"Low stock check failed: {e}")
        return {
            "error": str(e),
            "checked_at": datetime.utcnow().isoformat(),
        }


# ============================
# Maintenance Tasks
# ============================


@celery_app.task(name="cleanup_expired_reservations")
def cleanup_expired_reservations_task(self) -> int:
    """
    Clean up expired stock reservations.

    Returns:
        Number of cleaned reservations
    """
    logger.info("Cleaning up expired reservations")

    try:
        async def cleanup() -> int:
            from apps.inventory.services import InventoryService
            from infrastructure.database.session import transaction_session

            async with transaction_session() as db:
                return await InventoryService(db).expire_old_reservations()

        return _run_async(cleanup())

    except Exception as e:
        logger.error(f"Failed to clean up reservations: {e}")
        return 0


@celery_app.task(name="backup_database")
def backup_database_task(self) -> bool:
    """
    Create database backup.

    Returns:
        True if backup successful
    """
    logger.info("Creating database backup")

    try:
        async def backup() -> bool:
            from infrastructure.backup.automated_backup import AutomatedBackup

            result = await AutomatedBackup().create_backup()
            if result.status.value != "success":
                raise RuntimeError(result.error_message or "Database backup failed")
            return True

        return _run_async(backup())

    except Exception as e:
        logger.error(f"Database backup failed: {e}")
        return False


@celery_app.task(name="send_health_report")
def send_health_report_task(self) -> bool:
    """
    Send system health report to admins.

    Returns:
        True if sent successfully
    """
    logger.info("Sending health report")

    try:
        async def send_report() -> bool:
            from core.monitoring.health_checks import health_checker
            from infrastructure.notifications.telegram_notifier import TelegramNotifier

            health = await health_checker.check_all()
            message = (
                f"System health report: {health.get('status', 'unknown')}\n"
                f"Timestamp: {health.get('timestamp', datetime.utcnow().isoformat())}"
            )
            return await TelegramNotifier().send_to_admin(message, priority="normal")

        return _run_async(send_report())

    except Exception as e:
        logger.error(f"Failed to send health report: {e}")
        return False


__all__ = [
    "backup_database_task",
    "check_low_stock_task",
    "cleanup_expired_reservations_task",
    "generate_report_task",
    "process_order_task",
    "process_payment_task",
    "send_email_task",
    "send_health_report_task",
    "send_order_confirmation_task",
    "send_sms_task",
    "send_telegram_task",
    "update_analytics_task",
    "update_inventory_task",
    "update_order_status_task",
    "verify_payment_task",
]
