# ============================
# WOLLOYEWA STORE BOT - ADMIN TEXT/PHOTO INPUT HANDLER
# ============================
"""
State-based text and photo input handler for admin multi-step flows.
Registered in dispatcher.py *before* the general text catch-all.
State is stored in ``context.user_data["admin_state"]``.

States
------
add_product_name          → waiting for product name
add_product_price         → waiting for price in ETB
add_product_stock         → waiting for stock quantity
add_category_name         → waiting for new category name
edit_category_name        → waiting for updated category name
waiting_product_image     → waiting for a photo to attach to a product
                            (product id in user_data["admin_image_product_id"])
waiting_addphoto_pick     → admin typed /addphoto, now waiting to pick product via text search
"""

import os
import time
import uuid

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes
from telegram.helpers import escape_markdown

from apps.products.schemas import CategoryCreate, CategoryUpdate
from apps.products.services import CategoryService, ProductService
from bot.handlers.text_routing import mark_text_message_handled
from core.config import settings
from core.logger import logger
from infrastructure.database.session import transaction_session

# Directory served at /app/static/uploads/
_UPLOADS_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "web_app", "static", "uploads")
os.makedirs(_UPLOADS_DIR, exist_ok=True)


# ── helpers ───────────────────────────────────────────────────────────────────


def _is_admin(update: Update) -> bool:
    return update.effective_user.id in settings.admin_ids_list


def _cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ ሰርዝ", callback_data="admin_products")]])


def _img_done_keyboard(product_id: int, total: int) -> InlineKeyboardMarkup:
    """Keyboard shown after a successful image upload."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "📷 ሌላ ፎቶ ጨምር",
                    callback_data=f"admin_prompt_image_{product_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    f"🖼️ ሁሉንም ምስሎች ({total}) ይዩ",
                    callback_data=f"admin_add_image_{product_id}",
                )
            ],
            [InlineKeyboardButton("🔙 ምስሎች ማስተዳደር", callback_data="admin_product_images")],
        ]
    )


# ── /addphoto command ─────────────────────────────────────────────────────────


async def addphoto_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /addphoto [product_id]
    If product_id is given → immediately enter waiting_product_image state.
    Otherwise → show a searchable product list so admin can pick one.
    """
    if not _is_admin(update):
        # This handler is the first text handler in group 0. Delegate profile
        # text prompts for regular users so the catch-all cannot swallow them.
        from bot.handlers.profile import profile_text_handler

        await profile_text_handler(update, context)
        return

    args = context.args or []
    if args:
        try:
            product_id = int(args[0])
        except ValueError:
            await update.message.reply_text(
                "⚠️ ልክ ያልሆነ ID። ምሳሌ: `/addphoto 5`",
                parse_mode="Markdown",
            )
            return

        # Verify product exists
        async with transaction_session() as db:
            svc = ProductService(db)
            product = await svc.product_repo.get_by_id(product_id)

        if not product:
            await update.message.reply_text(f"❌ ምርት ID {product_id} አልተገኘም።")
            return

        context.user_data["admin_state"] = "waiting_product_image"
        context.user_data["admin_image_product_id"] = product_id
        name = product.name_am or product.name
        img_count = len(product.images or [])

        await update.message.reply_text(
            f"📷 *ፎቶ ለ: {name}*\n"
            f"_(ያሉ ምስሎች: {img_count})_\n\n"
            "አሁን ፎቶ/ፎቶዎቹን ላኩ ⬇️\n"
            "_(ሰርዝ ለማድረግ ❌ ይጫኑ)_",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("❌ ሰርዝ", callback_data=f"admin_add_image_{product_id}")]]
            ),
        )
        return

    # No ID given — show first page of products
    await _show_addphoto_picker(update, context, page=1)


async def _show_addphoto_picker(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    page: int = 1,
    q: str = "",
) -> None:
    """Show a paginated/searchable product picker for /addphoto."""
    page_size = 8

    async with transaction_session() as db:
        svc = ProductService(db)
        if q:
            products = await svc.search_products(q, limit=page_size)
            total = len(products)
        else:
            products, total = await svc.product_repo.get_all_with_count(
                limit=page_size,
                offset=(page - 1) * page_size,
                order_by="created_at",
                order_desc=True,
            )

    if not products:
        msg = f"🔍 '*{q}*' ምርት አልተገኘም።" if q else "📦 ምንም ምርቶች አልተገኙም።"
        await update.message.reply_text(msg, parse_mode="Markdown")
        return

    total_pages = max(1, (total + page_size - 1) // page_size)
    context.user_data["admin_state"] = "waiting_addphoto_pick"
    context.user_data["addphoto_page"] = page

    text = "🖼️ *ምስል የሚጨምሩለትን ምርት ይምረጡ:*\n_(ወይም ስሙን ይፈልጉ — ጽሑፍ ያስገቡ)_\n\n"

    keyboard = []
    for p in products:
        img_n = len(p.images or [])
        icon = "🖼️" if img_n else "📦"
        label = (p.name_am or p.name)[:30]
        keyboard.append(
            [
                InlineKeyboardButton(
                    f"{icon} {label}  [{img_n}📷]",
                    callback_data=f"admin_prompt_image_{p.id}",
                )
            ]
        )

    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("◀️", callback_data=f"addphoto_page_{page-1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("▶️", callback_data=f"addphoto_page_{page+1}"))
    if nav:
        keyboard.append(nav)

    keyboard.append([InlineKeyboardButton("❌ ሰርዝ", callback_data="admin_products")])

    msg = update.message or (update.callback_query.message if update.callback_query else None)
    if msg:
        await msg.reply_text(
            text,
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )


# ── main text-input entry point ───────────────────────────────────────────────


async def handle_admin_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Called by the admin MessageHandler registered in dispatcher.py.
    Only runs when context.user_data["admin_state"] is set.
    """
    if not _is_admin(update):
        # This handler is first in group 0, so delegate non-admin text states
        # before the general catch-all can consume the message.
        if context.user_data.get("awaiting_city"):
            from bot.handlers.location import city_text_handler

            await city_text_handler(update, context)
        elif context.user_data.get("updating_field") or context.user_data.get(
            "vendor_application"
        ):
            from bot.handlers.profile import profile_text_handler

            await profile_text_handler(update, context)
        elif context.user_data.get("vendor_state"):
            from bot.handlers.vendor import vendor_text_handler

            await vendor_text_handler(update, context)
        return

    state = context.user_data.get("admin_state")
    text = (update.message.text or "").strip()

    if context.user_data.get("admin_awaiting_user_search"):
        mark_text_message_handled(update, context)
        context.user_data.pop("admin_awaiting_user_search", None)
        if len(text) < 2:
            await update.message.reply_text("🔍 ቢያንስ 2 ፊደላት ወይም ቁጥሮች ያስገቡ።")
            return

        try:
            async with transaction_session() as db:
                from apps.users.services import UserService

                users = await UserService(db).user_repo.search_users(text, limit=10)
        except Exception as exc:
            logger.error("Admin user search failed: %s", exc)
            await update.message.reply_text("❌ ተጠቃሚ ለመፈለግ ስህተት ተፈጥሯል።")
            return

        if not users:
            await update.message.reply_text("🔍 የሚዛመድ ተጠቃሚ አልተገኘም።")
            return

        keyboard = []
        lines = ["🔍 *የፍለጋ ውጤት:*", ""]
        for user in users:
            full_name = escape_markdown(str(user.full_name), version=1)
            role = escape_markdown(str(user.role), version=1)
            status = escape_markdown(str(user.status), version=1)
            lines.append(
                f"• {full_name} (ID:{user.id}) — {role}, {status}"
            )
            if user.status == "suspended":
                keyboard.append(
                    [
                        InlineKeyboardButton(
                            f"✅ ክልከላ አንሳ ({user.id})",
                            callback_data=f"admin_unsuspend_user_{user.id}",
                        )
                    ]
                )
            elif user.role not in {"admin", "super_admin"}:
                keyboard.append(
                    [
                        InlineKeyboardButton(
                            f"🚫 አግድ ({user.id})",
                            callback_data=f"admin_suspend_user_{user.id}",
                        )
                    ]
                )
        keyboard.append(
            [InlineKeyboardButton("🔙 ወደ ተጠቃሚዎች", callback_data="admin_users")]
        )
        await update.message.reply_text(
            "\n".join(lines),
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        return

    if not state:
        # Broadcast input also uses group 0 and must not be swallowed here.
        from bot.handlers.broadcaster import broadcast_message_handler

        await broadcast_message_handler(update, context)
        return

    mark_text_message_handled(update, context)

    # ── Add Product flow ──────────────────────────────────────────────────────
    if state == "add_product_name":
        if not text:
            await update.message.reply_text("⚠️ ስም ባዶ መሆን አይችልም። እባክዎ ይሞክሩ።")
            return
        context.user_data["new_product_name"] = text
        context.user_data["admin_state"] = "add_product_price"
        await update.message.reply_text(
            f"✅ ስም ተቀበለ: *{text}*\n\n💰 አሁን ዋጋ (ETB) ያስገቡ:\nምሳሌ: `150.50`",
            parse_mode="Markdown",
            reply_markup=_cancel_keyboard(),
        )

    elif state == "add_product_price":
        try:
            price = float(text.replace(",", ""))
            if price <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "⚠️ ዋጋው ልክ አይደለም (ምሳሌ: `150.50`):", parse_mode="Markdown"
            )
            return
        context.user_data["new_product_price"] = price
        context.user_data["admin_state"] = "add_product_stock"
        await update.message.reply_text(
            f"✅ ዋጋ: *{price:.2f} ETB*\n\n📦 ክምችቱን ያስገቡ (ምሳሌ: `50`):",
            parse_mode="Markdown",
            reply_markup=_cancel_keyboard(),
        )

    elif state == "add_product_stock":
        try:
            stock = int(text)
            if stock < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ ክምችቱ ልክ አይደለም (ምሳሌ: `50`):", parse_mode="Markdown")
            return
        context.user_data["new_product_stock"] = stock
        context.user_data["admin_state"] = None

        try:
            async with transaction_session() as db:
                cat_service = CategoryService(db)
                categories = await cat_service.get_all_categories()
        except Exception as exc:
            logger.error("Category fetch error: %s", exc)
            categories = []

        if not categories:
            await update.message.reply_text(
                "⚠️ ምድቦች አልተገኙም። ምድብ ሳይሆን ፍጠር:",
                reply_markup=InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("📦 ምድብ ሳይሆን ፍጠር", callback_data="admin_cat_pick_0")],
                        [InlineKeyboardButton("❌ ሰርዝ", callback_data="admin_products")],
                    ]
                ),
            )
            return

        keyboard = []
        for cat in categories[:20]:
            keyboard.append(
                [InlineKeyboardButton(cat.name, callback_data=f"admin_cat_pick_{cat.id}")]
            )
        keyboard.append([InlineKeyboardButton("❌ ሰርዝ", callback_data="admin_products")])
        await update.message.reply_text(
            f"✅ ክምችት: *{stock}*\n\n📁 ምድቡን ይምረጡ:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )

    # ── Add Category flow ─────────────────────────────────────────────────────
    elif state == "add_category_name":
        if not text:
            await update.message.reply_text("⚠️ ስም ባዶ መሆን አይችልም።")
            return
        context.user_data["admin_state"] = None
        try:
            async with transaction_session() as db:
                cat_service = CategoryService(db)
                cat = await cat_service.create_category(CategoryCreate(name=text))
            await update.message.reply_text(
                f"✅ ምድቡ ተፈጠረ!\n• ስም: *{cat.name}*\n• ID: {cat.id}",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🔙 ወደ ምድቦች", callback_data="admin_categories")]]
                ),
            )
        except Exception as exc:
            logger.error("Create category error: %s", exc)
            await update.message.reply_text(
                "❌ ምድቡን ለመፍጠር ስህተት ተፈጥሯል።",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🔙 ወደ ምድቦች", callback_data="admin_categories")]]
                ),
            )

    # ── Edit Category flow ────────────────────────────────────────────────────
    elif state == "edit_category_name":
        if not text:
            await update.message.reply_text("⚠️ ስም ባዶ መሆን አይችልም።")
            return
        cat_id = context.user_data.get("admin_cat_id")
        context.user_data["admin_state"] = None
        context.user_data.pop("admin_cat_id", None)
        if not cat_id:
            await update.message.reply_text("❌ ምድቡ ID ጠፍቷል። እባክዎ ዳግም ይሞክሩ።")
            return
        try:
            async with transaction_session() as db:
                cat_service = CategoryService(db)
                cat = await cat_service.update_category(cat_id, CategoryUpdate(name=text))
            await update.message.reply_text(
                f"✅ ምድቡ ተዘምኗል!\n• አዲስ ስም: *{cat.name}*\n• ID: {cat.id}",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🔙 ወደ ምድቦች", callback_data="admin_categories")]]
                ),
            )
        except Exception as exc:
            logger.error("Update category error: %s", exc)
            await update.message.reply_text(
                "❌ ምድቡን ለማዘምን ስህተት ተፈጥሯል።",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🔙 ወደ ምድቦች", callback_data="admin_categories")]]
                ),
            )

    # ── /addphoto search ──────────────────────────────────────────────────────
    elif state == "waiting_addphoto_pick":
        # Admin typed a search term while in product picker
        context.user_data["admin_state"] = None
        await _show_addphoto_picker(update, context, page=1, q=text)

    else:
        logger.warning("Unknown admin_state: %s", state)
        context.user_data["admin_state"] = None


# ── Photo handler ─────────────────────────────────────────────────────────────


async def handle_admin_photo_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles photo messages from admins.

    Two cases:
    1. admin_state == 'waiting_product_image'  → download & attach to product
    2. No state → ask which product to attach to (show picker)
    """
    if context.user_data.get("updating_field") == "profile_picture":
        return
    if not _is_admin(update):
        return

    state = context.user_data.get("admin_state")

    # ── Case 2: no active state — show product picker ─────────────────────────
    if state != "waiting_product_image":
        # Save the photo file_id so we can reuse it after the admin picks a product
        photos = update.message.photo
        if photos:
            largest = max(photos, key=lambda p: p.file_size or 0)
            context.user_data["pending_photo_file_id"] = largest.file_id

        context.user_data["admin_state"] = "waiting_addphoto_pick"
        await update.message.reply_text(
            "📷 *ፎቶ ተቀበለ!*\n\n" "ምን ምርት ላይ ያስቀምጡት?\n" "_(ስሙን ይፈልጉ ወይም ከዚህ ይምረጡ)_",
            parse_mode="Markdown",
        )
        await _show_addphoto_picker(update, context, page=1)
        return

    # ── Case 1: waiting_product_image — download and save ────────────────────
    product_id = context.user_data.get("admin_image_product_id")
    if not product_id:
        await update.message.reply_text("❌ ምርቱ ID ጠፍቷል። /addphoto ያሂዱ።")
        context.user_data["admin_state"] = None
        return

    photos = update.message.photo
    if not photos:
        await update.message.reply_text("⚠️ ፎቶ አልተቀበለም። ዳግም ይሞክሩ።")
        return

    largest = max(photos, key=lambda p: p.file_size or 0)

    try:
        tg_file = await context.bot.get_file(largest.file_id)
        filename = f"prod_{product_id}_{int(time.time())}_{uuid.uuid4().hex[:6]}.jpg"
        save_path = os.path.join(_UPLOADS_DIR, filename)
        await tg_file.download_to_drive(save_path)
        os.chmod(save_path, 0o644)
        url = f"/app/static/uploads/{filename}"

        async with transaction_session() as db:
            svc = ProductService(db)
            product = await svc.product_repo.get_by_id(product_id)
            if not product:
                raise ValueError(f"Product {product_id} not found")
            existing = list(product.images or [])
            existing.append(url)
            await svc.product_repo.update(product_id, {"images": existing})
            prod_name = product.name_am or product.name

        # Keep state open so admin can send more photos
        # (state stays "waiting_product_image", product id stays set)

        await update.message.reply_photo(
            photo=largest.file_id,
            caption=(
                f"✅ *ምስሉ ተጨምሯል!*\n\n"
                f"🛍️ {prod_name}\n"
                f"🖼️ ጠቅላላ ምስሎች: *{len(existing)}*\n"
                f"📎 `{url}`"
            ),
            parse_mode="Markdown",
            reply_markup=_img_done_keyboard(product_id, len(existing)),
        )
        logger.info("Image saved: product=%s path=%s total=%s", product_id, url, len(existing))

    except Exception as exc:
        logger.error("Photo upload product=%s error=%s", product_id, exc)
        await update.message.reply_text(
            "❌ ምስሉን ለማስቀመጥ ስህተት ተፈጥሯል።\nዳግም ፎቶ ይሞክሩ ወይም ሰርዝ:",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("❌ ሰርዝ", callback_data="admin_product_images")]]
            ),
        )


async def addphoto_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handles addphoto_page_<N> callbacks for the product picker pagination."""
    query = update.callback_query
    await query.answer()

    if not _is_admin(update):
        return

    try:
        page = int(query.data.split("_")[-1])
    except (ValueError, IndexError):
        page = 1

    context.user_data["addphoto_page"] = page
    await _show_addphoto_picker(update, context, page=page)


__all__ = [
    "addphoto_command",
    "addphoto_page_callback",
    "handle_admin_photo_input",
    "handle_admin_text_input",
]
