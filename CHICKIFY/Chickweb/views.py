import uuid
from decimal import Decimal
from django.conf import settings
from django.core.files.storage import default_storage
from django.shortcuts import render
from django.http import JsonResponse
from django.views.decorators.http import require_POST, require_GET, require_http_methods
from django.views.decorators.csrf import ensure_csrf_cookie, csrf_protect
from django.contrib.auth import authenticate, login, logout, get_user_model
from django.db import connection, transaction
from django.utils.timezone import is_aware, make_naive
import json, logging
from uuid import uuid4



# Create your views here.
logger = logging.getLogger('Chickweb')



def index(request):
    return render(request,"coop/landing.html")

def analytics_dashboard(_req):
    data = {
        "summary": {
            "total_active_users": 21342,
            "total_sales_today": 218750,
            "total_egg_trays": 12790,
        },
        "sales_trend": [
            {"date": "2025-08-15", "value": 18200},
            {"date": "2025-08-16", "value": 19150},
            {"date": "2025-08-17", "value": 17500},
            {"date": "2025-08-18", "value": 20500},
        ],
        "customer_growth": [
            {"month": "2025-04", "value": 410},
            {"month": "2025-05", "value": 530},
            {"month": "2025-06", "value": 680},
            {"month": "2025-07", "value": 760},
        ],
        "distribution": [
            {"label": "Completed", "value": 58},
            {"label": "Pending",   "value": 27},
            {"label": "Canceled",  "value": 10},
        ],
        "price_forecast": [
            {"date": "2025-08-27", "price_per_egg": 6.18},
            {"date": "2025-08-28", "price_per_egg": 6.20},
            {"date": "2025-08-29", "price_per_egg": 6.22},
            {"date": "2025-08-30", "price_per_egg": 6.23},
        ],
        "insights": [
            {"id": 1, "title": "Peak sales on Thursdays"},
            {"id": 2, "title": "Pending orders trending down"},
            {"id": 3, "title": "Stable price outlook next 2 weeks"},
        ],
    }
    return JsonResponse(data)


# LOG IN

def dictfetchone(cur):
    row = cur.fetchone()
    if row is None: return None
    cols = [c[0] for c in cur.description]
    return {k: v for k, v in zip(cols, row)}

def get_user_profile(user_id: int) -> dict | None:
    """
    Reads a single profile row for this Django auth_user.id from public.user_profile.
    Adjust selected columns to match your schema exactly.
    """
    SQL = """
        select profile_id, user_id, first_name, middle_name, last_name,
               address_id, contact_no, created_at, updated_at
        from public.user_profile
        where user_id = %s
        limit 1
    """
    with connection.cursor() as cur:
        try:
            cur.execute(SQL, [user_id])
            return dictfetchone(cur)
        except Exception as e:
            logger.warning("get_user_profile error for user_id=%s: %s", user_id, e)
            return None

# --- endpoints -----------------------------------------------

@ensure_csrf_cookie
@require_GET
def csrf(_req):
    return JsonResponse({"ok": True})

@csrf_protect
@require_POST
def login_view(request):
    # ---- parse body (JSON or form) ----
    if request.content_type and "application/json" in (request.content_type or ""):
        try:
            body = json.loads(request.body or "{}")
        except Exception:
            body = {}
    else:
        body = request.POST.dict()

    # safe to log AFTER body exists
    logger.info(
        "login_view received keys=%s identifier=%r",
        list(body.keys()),
        body.get("email") or body.get("username")
    )

    identifier = (body.get("email") or body.get("username") or "").strip()
    password   = (body.get("password") or "").strip()

    if not identifier or not password:
        return JsonResponse({"ok": False, "error": "Email and password required"}, status=400)

    # ---- authenticate by email (preferred) then username ----
    User = get_user_model()
    user = None

    if "@" in identifier or "email" in body:
        u = User.objects.filter(email__iexact=identifier, is_active=True).first()
        if u:
            user = authenticate(request, username=u.get_username(), password=password)
    if user is None:
        user = authenticate(request, username=identifier, password=password)

    if user is None:
        return JsonResponse({"ok": False, "error": "Invalid credentials"}, status=400)
    if not user.is_active:
        return JsonResponse({"ok": False, "error": "Account inactive"}, status=403)

    login(request, user)  # sets session cookie

    return JsonResponse({
        "ok": True,
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "is_staff": user.is_staff,
            "is_superuser": getattr(user, "is_superuser", False),
        }
    })
    
@require_POST
def logout_view(request):
    logout(request)
    return JsonResponse({"ok": True})

@require_GET
def me(request):
    """Return current session user + profile."""
    if not request.user.is_authenticated:
        return JsonResponse({"authenticated": False}, status=401)

    u = request.user
    profile = get_user_profile(u.id)
    return JsonResponse({
        "authenticated": True,
        "user": {
            "id": u.id,
            "username": u.username,
            "email": u.email,
            "first_name": u.first_name,
            "last_name": u.last_name,
            "is_staff": u.is_staff,
            "is_superuser": getattr(u, "is_superuser", False),
        },
        "profile": profile,
    })

# ADD PRODUCT

def _get_or_create_category(desc: str) -> int:
    desc = (desc or "").strip()
    if not desc:
        raise ValueError("category is required")
    with connection.cursor() as cur:
        cur.execute(
            "select p_categ_id from public.product_category where p_categ_description=%s limit 1",
            [desc],
        )
        row = cur.fetchone()
        if row:
            return row[0]
        cur.execute(
            "insert into public.product_category (p_categ_description) values (%s) returning p_categ_id",
            [desc],
        )
        return cur.fetchone()[0]


@csrf_protect
@require_http_methods(["POST"])
def create_product(request):
    """
    Create product WITHOUT 'is_live'.
    Adds REQUIRED size_id (int) and optional disc_id (int).
    Resolves app_user_id (UUID) from the logged-in Django user via auth_to_app_user.
    """
    from decimal import Decimal
    from django.core.files.storage import default_storage
    from django.db import transaction

    try:
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Not authenticated"}, status=401)

        auth_id = request.user.id

        # Resolve UUID mapping (create if missing)
        with connection.cursor() as cur:
            cur.execute(
                "select app_user_id::text from public.auth_to_app_user where auth_user_id=%s",
                [auth_id],
            )
            row = cur.fetchone()

        if row:
            app_user_id = row[0]
        else:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute('create extension if not exists "pgcrypto";')
                cur.execute(
                    """
                    insert into public.app_users (user_id, role_id, is_active, created_at)
                    values (gen_random_uuid(), %s, true, now())
                    returning user_id::text
                    """,
                    [3],  # default role_id
                )
                app_user_id = cur.fetchone()[0]
                cur.execute(
                    """
                    insert into public.auth_to_app_user (auth_user_id, app_user_id)
                    values (%s, %s::uuid)
                    on conflict (auth_user_id) do update set app_user_id = excluded.app_user_id
                    """,
                    [auth_id, app_user_id],
                )

        data, files = request.POST, request.FILES

        category        = (data.get("category") or "Egg").strip()
        p_categ_id      = _get_or_create_category(category)

        prod_name       = (data.get("prod_name") or "").strip()
        if not prod_name:
            return JsonResponse({"ok": False, "error": "prod_name is required"}, status=400)

        prod_description = data.get("prod_description") or ""

        # REQUIRED size_id
        try:
            size_id = int(data.get("size_id"))
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "size_id is required and must be an integer"}, status=400)

        # OPTIONAL disc_id
        disc_raw = data.get("disc_id")
        disc_id = int(disc_raw) if (disc_raw not in (None, "", "null")) else None

        try:
            product_qty = int(data.get("product_qty") or 0)
        except ValueError:
            return JsonResponse({"ok": False, "error": "product_qty must be an integer"}, status=400)

        try:
            prod_unit_price = Decimal(str(data.get("prod_unit_price") or "0"))
        except Exception:
            return JsonResponse({"ok": False, "error": "prod_unit_price must be numeric"}, status=400)

        prod_status = (data.get("prod_status") or "active").strip()

        # optional image
        img_rel_path = None
        f = files.get("image")
        if f:
            rel = f"products/{app_user_id}_{f.name}"
            img_rel_path = default_storage.save(rel, f)

        # INSERT — include size_id and disc_id, no 'is_live'
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(
                """
                insert into public.product
                    (user_id, p_categ_id, size_id, disc_id, prod_name, prod_description,
                     product_qty, prod_unit_price, prod_status, prod_img, created_at, updated_at)
                values (%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, current_date, current_date)
                returning prod_id
                """,
                [
                    app_user_id, p_categ_id, size_id, disc_id,
                    prod_name, prod_description, product_qty,
                    prod_unit_price, prod_status, img_rel_path,
                ],
            )
            prod_id = cur.fetchone()[0]

        img_url = settings.MEDIA_URL.rstrip("/") + "/" + img_rel_path if img_rel_path else None
        return JsonResponse({"ok": True, "prod_id": prod_id, "image_url": img_url}, status=201)

    except Exception as e:
        logger.exception("create_product failed")
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


@require_http_methods(["GET"])
def product_list(_req):
    """Return products with category + derived size label (no join required)."""
    with connection.cursor() as cur:
        cur.execute(
            """
            select
                p.prod_id,
                p.user_id::text,
                p.p_categ_id,
                p.size_id,
                case p.size_id
                    when 1 then 'Small'
                    when 2 then 'Medium'
                    when 3 then 'Large'
                    when 4 then 'XL'
                    else '-' end as size_label,
                p.prod_name,
                p.prod_description,
                p.product_qty,
                p.prod_unit_price::text,
                p.prod_status,
                p.prod_img,
                pc.p_categ_description as category,
                p.created_at,
                p.updated_at
            from public.product p
            left join public.product_category pc on pc.p_categ_id = p.p_categ_id
            order by p.prod_id desc
            limit 200
            """
        )
        cols = [c[0] for c in cur.description]
        items = [dict(zip(cols, row)) for row in cur.fetchall()]
    return JsonResponse({"ok": True, "items": items})

@csrf_protect
@require_http_methods(["POST"])
def update_product(request, prod_id: int):
    """
    Update a product. Expects form-data keys:
      category (str), prod_name (str), prod_description (str|empty ok),
      size_id (int), disc_id (int|''|None), product_qty (int),
      prod_unit_price (decimal/str), prod_status (str),
      image (file, optional)
    """
    if not request.user.is_authenticated:
        return JsonResponse({"ok": False, "error": "Not authenticated"}, status=401)

    data, files = request.POST, request.FILES

    # --- category -> p_categ_id (optional, but you send it from UI) ---
    category = (data.get("category") or "").strip()
    try:
        p_categ_id = _get_or_create_category(category) if category else None
    except Exception as e:
        return JsonResponse({"ok": False, "error": f"category error: {e}"}, status=400)

    # --- required strings ---
    prod_name = (data.get("prod_name") or "").strip()
    if not prod_name:
        return JsonResponse({"ok": False, "error": "prod_name is required"}, status=400)
    prod_description = data.get("prod_description") or ""
    prod_status = (data.get("prod_status") or "active").strip()

    # --- typed fields ---
    try:
        size_id = int(data.get("size_id"))
    except Exception:
        return JsonResponse({"ok": False, "error": "size_id must be an integer"}, status=400)

    disc_raw = data.get("disc_id")
    try:
        disc_id = int(disc_raw) if disc_raw not in (None, "", "null") else None
    except Exception:
        return JsonResponse({"ok": False, "error": "disc_id must be an integer or empty"}, status=400)

    try:
        product_qty = int(data.get("product_qty"))
    except Exception:
        return JsonResponse({"ok": False, "error": "product_qty must be an integer"}, status=400)

    try:
        prod_unit_price = Decimal(str(data.get("prod_unit_price")))
    except Exception:
        return JsonResponse({"ok": False, "error": "prod_unit_price must be numeric"}, status=400)

    # --- optional image ---
    img_rel_path = None
    if files.get("image"):
        f = files["image"]
        rel = f"products/{uuid.uuid4().hex}_{f.name}"
        img_rel_path = default_storage.save(rel, f)

    # --- build UPDATE dynamically so placeholders match values ---
    sets, params = [], []

    if p_categ_id is not None:
        sets.append("p_categ_id=%s");        params.append(p_categ_id)

    sets.append("prod_name=%s");             params.append(prod_name)
    sets.append("prod_description=%s");      params.append(prod_description)
    sets.append("size_id=%s");               params.append(size_id)
    sets.append("disc_id=%s");               params.append(disc_id)  # None ok
    sets.append("product_qty=%s");           params.append(product_qty)
    sets.append("prod_unit_price=%s");       params.append(prod_unit_price)
    sets.append("prod_status=%s");           params.append(prod_status)

    if img_rel_path:
        sets.append("prod_img=%s");          params.append(img_rel_path)

    sets.append("updated_at=now()")

    params.append(prod_id)
    sql = f"""
        UPDATE public.product
        SET {', '.join(sets)}
        WHERE prod_id=%s
        RETURNING prod_id, prod_img
    """

    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            if not row:
                return JsonResponse({"ok": False, "error": "Product not found"}, status=404)
    except Exception as e:
        # This returns the real DB error to the client so you can see exactly what's wrong
        return JsonResponse({"ok": False, "error": str(e)}, status=500)

    img_url = None
    if row[1]:
        img_url = settings.MEDIA_URL.rstrip("/") + "/" + row[1]
    return JsonResponse({"ok": True, "prod_id": row[0], "image_url": img_url})
#USER
@require_GET
def users_list(request):
    """
    Return ALL users from public.app_users with role & profile details.
    Joins:
      - public.app_users (uuid user_id, role_id, is_active, created_at)
      - public.role        (role_id -> role_name)
      - public.user_profile(user_id -> first/last/sex/contact/address_id)
      - public.auth_to_app_user (auth_user_id <-> app_user_id)  [optional, if you created it]
      - public.auth_user   (id -> email)                        [optional]
    Accepts optional ?role=Admin|Farmer|Buyer (case-insensitive) for server-side filtering.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"ok": False, "error": "Unauthorized"}, status=401)

    role_filter = (request.GET.get("role") or "").strip().lower()
    try:
        sql = """
            SELECT
                au.user_id::text                AS user_id,
                au.role_id,
                au.is_active,
                au.created_at,
                rp.role_name,
                up.first_name,
                up.last_name,
                up.sex,
                up.contact_no,
                adr.address_id,
                -- email via auth mapping if present (nullable)
                u.email
            FROM public.app_users au
            LEFT JOIN public.role rp          ON rp.role_id = au.role_id
            LEFT JOIN public.user_profile up  ON up.user_id = au.user_id
            LEFT JOIN public.address adr      ON adr.address_id = up.address_id
            LEFT JOIN public.auth_to_app_user map ON map.app_user_id = au.user_id
            LEFT JOIN public.auth_user u      ON u.id = map.auth_user_id
        """

        params = []
        if role_filter in {"admin", "farmer", "buyer"}:
            sql += " WHERE LOWER(rp.role_name) = %s"
            params.append(role_filter)

        sql += " ORDER BY au.created_at DESC NULLS LAST"

        with connection.cursor() as cur:
            cur.execute(sql, params)
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        items = []
        for r in rows:
            created_at = r.get("created_at")
            if created_at:
                try:
                    if is_aware(created_at):
                        created_at = make_naive(created_at)  # convert aware -> naive (local)
                    created_at_str = created_at.isoformat()
                except Exception:
                    created_at_str = str(created_at)
            else:
                created_at_str = None
            items.append({
                "user_id": r["user_id"],
                "first_name": r.get("first_name") or "",
                "last_name": r.get("last_name") or "",
                "email": r.get("email") or "",
                "sex": r.get("sex"),
                "phone": r.get("contact_no"),
                "role": r.get("role_name") or "",     # e.g. Admin / Farmer / Buyer
                "is_active": bool(r.get("is_active")),
                "status": "Active" if r.get("is_active") else "Inactive",
                "created_at": created_at.isoformat() if created_at else None,
            })

        return JsonResponse({"ok": True, "items": items})
    except Exception as e:
        logger.exception("users_list failed")
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


@require_GET
def users_stats(_req):
    """
    Counts active users by role (using app_users.is_active when present, otherwise auth_user.is_active).
    """
    with connection.cursor() as cur:
        cur.execute("""
            select
                coalesce(r.role_name, 'Unassigned') as role_name,
                count(*) filter (where coalesce(ap.is_active, au.is_active)=true) as active_count
            from public.auth_user au
            left join public.auth_to_app_user atu on atu.auth_user_id = au.id
            left join public.app_users ap         on ap.user_id      = atu.app_user_id
            left join public.role r               on r.role_id       = ap.role_id
            group by 1
            order by 1
        """)
        rows = cur.fetchall()
    stats = {role: cnt for role, cnt in rows}
    return JsonResponse({"ok": True, "stats": stats})