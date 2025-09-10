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
from django.views.decorators.csrf import csrf_protect
from django.utils.dateparse import parse_datetime
from django.utils import timezone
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

def _json(req):
    return json.loads(req.body or "{}")

def _ok(data=None, status=200):
    out = {"ok": True}
    if data is not None:
        out.update(data)
    return JsonResponse(out, status=status)

def _err(e, status=400):
    return JsonResponse({"ok": False, "error": str(e)}, status=status)


#view_discount
@require_http_methods(["GET"])
def discount_list(_req):
    """
    Query params (all optional):
      disc_id: int
      disc_code: str (case-insensitive exact)
      only_current: bool
      limit: int (default 100)
      offset: int (default 0)
    """
       # local helpers
    def _b(s, default=False):
        if s is None:
            return default
        return str(s).strip().lower() in ("1", "true", "t", "yes", "y", "on")

    def _i(s, default=None):
        try:
            return int(s)
        except Exception:
            return default


    disc_id = _i(_req.GET.get("disc_id"))
    disc_code = _req.GET.get("disc_code") or None
    only_current = _b(_req.GET.get("only_current"), False)
    limit = max(0, _i(_req.GET.get("limit"), 100) or 100)
    offset = max(0, _i(_req.GET.get("offset"), 0) or 0)
    p_now = timezone.now()

    with connection.cursor() as cur:
        # page totals (mirror function’s filters, no limit/offset)
        cur.execute(
            """
            SELECT COUNT(*)::int
            FROM public.discount d
            WHERE
              (%s IS NULL OR d.disc_id = %s)
              AND (%s IS NULL OR lower(d.disc_code) = lower(%s))
              AND (
                NOT %s OR (
                  d.is_active
                  AND (d.valid_from IS NULL OR d.valid_from <= %s)
                  AND (d.valid_until IS NULL OR d.valid_until >  %s)
                )
              );
            """,
            [disc_id, disc_id, disc_code, disc_code, only_current, p_now, p_now],
        )
        total = cur.fetchone()[0]

        # rows via your function + product_count (no extra filtering here—function already handles it)
        cur.execute(
            """
            WITH vd AS (
              SELECT *
              FROM public.view_discount(%s, %s, %s, %s, %s, %s)
            )
            SELECT
              vd.disc_id,
              vd.disc_code,
              vd.disc_value,
              vd.disc_method,
              vd.min_qty,
              vd.min_ord_total,
              vd.max_uses,
              vd.valid_from,
              vd.valid_until,
              vd.is_active,
              vd.created_at,
              vd.is_current,
              COALESCE(pc.cnt, 0) AS product_count
            FROM vd
            LEFT JOIN LATERAL (
              SELECT COUNT(*)::int AS cnt
              FROM public.product p
              WHERE p.disc_id = vd.disc_id
            ) pc ON TRUE
            ORDER BY vd.created_at DESC, vd.disc_id DESC;
            """,
            [disc_id, disc_code, only_current, p_now, limit, offset],
        )
        cols = [c[0] for c in cur.description]
        items = [dict(zip(cols, row)) for row in cur.fetchall()]

    return JsonResponse(
        {"ok": True, "items": items, "page": {"limit": limit, "offset": offset, "total": total}}
    )

#add_discount
@csrf_protect
@require_http_methods(["POST"])
def create_discount(request):
    """
    Calls public.add_discount(...) and returns {"ok": True, "disc_id": <int>}.
    Accepts JSON or form-data.

    """
    def get_data(req):
        if req.content_type and "application/json" in req.content_type:
            try:
                return json.loads(req.body or "{}")
            except json.JSONDecodeError:
                return {}
        return req.POST

    def to_bool(v, default=None):
        if v is None or v == "":
            return default
        if isinstance(v, bool):
            return v
        s = str(v).strip().lower()
        if s in ("1", "true", "t", "yes", "y", "on"):
            return True
        if s in ("0", "false", "f", "no", "n", "off"):
            return False
        return default

    data = get_data(request)

    # Basic presence checks
    disc_code   = (data.get("disc_code") or "").strip()
    disc_method = (data.get("disc_method") or "").strip().lower()
    if not disc_code:
        return JsonResponse({"ok": False, "error": "disc_code is required"}, status=400)
    if disc_method not in ("fixed", "percentage"):
        return JsonResponse({"ok": False, "error": "disc_method must be 'fixed' or 'percentage'"}, status=400)

    # Type conversions
    try:
        disc_value = Decimal(str(data.get("disc_value")))
    except Exception:
        return JsonResponse({"ok": False, "error": "disc_value must be numeric"}, status=400)

    try:
        min_qty = int(data.get("min_qty"))
    except Exception:
        return JsonResponse({"ok": False, "error": "min_qty must be an integer"}, status=400)

    # Optional fields
    min_ord_total = data.get("min_ord_total")
    min_ord_total = Decimal(str(min_ord_total)) if min_ord_total not in (None, "", "null") else None

    max_uses = data.get("max_uses")
    try:
        max_uses = int(max_uses) if max_uses not in (None, "", "null") else None
    except Exception:
        return JsonResponse({"ok": False, "error": "max_uses must be an integer when provided"}, status=400)

    valid_from = data.get("valid_from")
    valid_from = parse_datetime(valid_from) if valid_from else None

    valid_until = data.get("valid_until")
    valid_until = parse_datetime(valid_until) if valid_until else None

    is_active = to_bool(data.get("is_active"), True)

    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(
                """
                SELECT public.add_discount(
                    %s,  -- p_disc_code
                    %s,  -- p_disc_value
                    %s,  -- p_disc_method
                    %s,  -- p_min_qty
                    %s,  -- p_min_ord_total
                    %s,  -- p_max_uses
                    %s,  -- p_valid_from
                    %s,  -- p_valid_until
                    %s   -- p_is_active
                )
                """,
                [
                    disc_code,
                    disc_value,
                    disc_method,
                    min_qty,
                    min_ord_total,
                    max_uses,
                    valid_from,
                    valid_until,
                    is_active,
                ],
            )
            disc_id = cur.fetchone()[0]

        return JsonResponse({"ok": True, "disc_id": disc_id}, status=201)

    except Exception as e:
        # Log server-side; keep response generic or pass message as you prefer
        # logger.exception("create_discount failed")
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


#archive discount
@csrf_protect
@require_http_methods(["POST"])
def archive_discount(request, disc_id: int = None):
    """
    Archive (deactivate) a discount via public.archive_discount(...).

    Identify the target with either:
      - URL param: disc_id
      - body form-data: disc_id
      - body form-data: ident_disc_code (case-insensitive)

    Optional:
      - end_now (bool-ish): if true, sets valid_until = now() in DB (default True)
    """
    if not request.user.is_authenticated:
        return JsonResponse({"ok": False, "error": "Not authenticated"}, status=401)

    data = request.POST

    # helpers
    def _strip(v):
        return (v or "").strip()

    def _to_bool(v, default=None):
        if v is None or v == "":
            return default
        if isinstance(v, bool):
            return v
        s = str(v).strip().lower()
        if s in ("1", "true", "t", "yes", "y", "on"):
            return True
        if s in ("0", "false", "f", "no", "n", "off"):
            return False
        return default

    def _to_int(v, name):
        if v in (None, "", "null"):
            return None
        try:
            return int(v)
        except Exception:
            raise ValueError(f"{name} must be an integer")

    # identify target
    try:
        if disc_id is None:
            disc_id = _to_int(data.get("disc_id"), "disc_id")
    except ValueError as ve:
        return JsonResponse({"ok": False, "error": str(ve)}, status=400)

    ident_disc_code = _strip(data.get("ident_disc_code")) or None
    if disc_id is None and not ident_disc_code:
        return JsonResponse(
            {"ok": False, "error": "Provide disc_id or ident_disc_code"},
            status=400,
        )

    end_now = _to_bool(data.get("end_now"), True)  # default TRUE

    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(
                """
                SELECT public.archive_discount(
                  %s,  -- p_disc_id
                  %s,  -- p_ident_disc_code
                  %s   -- p_end_now
                )
                """,
                [disc_id, ident_disc_code, end_now],
            )
            archived_id = cur.fetchone()[0]

        return JsonResponse({"ok": True, "disc_id": archived_id}, status=200)

    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


    """
    GET /api/discounts/eligible/?disc_id=...&q=...&only_unlinked=true&limit=20&offset=0
    Calls public.eligible_products_for_discount(...)
    """
    def _b(v, default=False):
        if v is None: return default
        return str(v).strip().lower() in ("1","true","t","yes","y","on")
    def _i(v, default=None):
        try: return int(v)
        except Exception: return default

    disc_id = _i(request.GET.get("disc_id"))
    if disc_id is None:
        return JsonResponse({"ok": False, "error": "disc_id required"}, status=400)

    q = (request.GET.get("q") or "").strip() or None
    only_unlinked = _b(request.GET.get("only_unlinked"), True)
    limit  = max(0, _i(request.GET.get("limit"), 20) or 20)
    offset = max(0, _i(request.GET.get("offset"), 0) or 0)

    with connection.cursor() as cur:
        cur.execute("""
          SELECT prod_id, prod_name, prod_unit_price, size_id, p_categ_id, has_discount, total_count
          FROM public.eligible_products_for_discount(%s, %s, %s, %s, %s)
        """, [disc_id, q, only_unlinked, limit, offset])
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        total = rows[0]["total_count"] if rows else 0
        for r in rows:  # drop repeated total_count field from items
            r.pop("total_count", None)

    return JsonResponse({"ok": True, "total": total, "items": rows})
@csrf_protect
@require_http_methods(["GET"])
def eligible_products_for_discount(request):
    """
    GET /api/discounts/eligible/?disc_id=...&q=...&only_unlinked=true&limit=20&offset=0
    Calls public.eligible_products_for_discount(...)
    """

    # --- inline helpers ---
    def to_bool(v, default=False):
        if v is None:
            return default
        return str(v).strip().lower() in ("1", "true", "t", "yes", "y", "on")

    def to_int(v, default, min_val=None, max_val=None):
        try:
            n = int(v) if v is not None and v != "" else default
        except (TypeError, ValueError):
            n = default
        if min_val is not None and n < min_val:
            n = min_val
        if max_val is not None and n > max_val:
            n = max_val
        return n

    def to_num(x):
        if isinstance(x, Decimal):
            return float(x)
        return x
    # ----------------------

    raw_disc_id   = request.GET.get("disc_id")
    q             = request.GET.get("q")
    only_unlinked = to_bool(request.GET.get("only_unlinked"), True)
    limit         = to_int(request.GET.get("limit"), 20, min_val=0, max_val=200)
    offset        = to_int(request.GET.get("offset"), 0,  min_val=0)

    if raw_disc_id is None or str(raw_disc_id).strip().lower() in ("", "null"):
        disc_id = None
    else:
        try:
            disc_id = int(raw_disc_id)
        except ValueError:
            return JsonResponse({"error": "disc_id must be an integer or null"}, status=400)

    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT
                  prod_id, prod_name, prod_unit_price,
                  size_id, size_description,
                  p_categ_id, product_qty,
                  has_discount, total_count
                FROM public.eligible_products_for_discount(%s, %s, %s, %s, %s)
                """,
                [disc_id, q, only_unlinked, limit, offset],
            )
            rows = cur.fetchall()
    except Exception as e:
        logger.exception("eligible_products_for_discount failed")
        return JsonResponse({"error": str(e)}, status=500)

    items = [{
        "prod_id":         r[0],
        "prod_name":       r[1],
        "prod_unit_price": float(r[2]) if r[2] is not None else None,
        "size_id":         r[3],
        "size_description": r[4],
        "p_categ_id":      r[5],
        "product_qty":     r[6],
        "has_discount":    r[7],
    } for r in rows]

    total_count = rows[0][8] if rows else 0
    has_more = (offset + len(items)) < total_count

    return JsonResponse({
        "results": items,
        "meta": {
            "total": total_count,
            "limit": limit,
            "offset": offset,
            "has_more": has_more,
            "q": q,
            "only_unlinked": only_unlinked,
            "disc_id": disc_id,
        }
    })

@csrf_protect
@require_http_methods(["POST"])
def create_discount_and_apply(request):
    """
    POST /api/discounts/create_apply/
    JSON body:
    {
      "disc_code": "...", "disc_value": <number>, "disc_method": "fixed"|"percentage",
      "min_qty": <int>, "min_ord_total": <number|null>, "max_uses": <int|null>,
      "valid_from": <iso|null>, "valid_until": <iso|null>, "is_active": <bool>,
      "product_ids": [int, ...],             # optional
      "require_unlinked": true               # optional; default true
    }
    """

    def to_bool(v, default=False):
        if v is None:
            return default
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in ("1", "true", "t", "yes", "y", "on")

    # Parse JSON
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)

    # Required strings
    disc_code = (data.get("disc_code") or "").strip()
    disc_method = (data.get("disc_method") or "").strip()
    if not disc_code:
        return JsonResponse({"ok": False, "error": "disc_code is required"}, status=400)
    if disc_method not in ("fixed", "percentage"):
        return JsonResponse({"ok": False, "error": "disc_method must be 'fixed' or 'percentage'"}, status=400)

    # Numbers
    try:
        disc_value = Decimal(str(data.get("disc_value")))
    except Exception:
        return JsonResponse({"ok": False, "error": "disc_value must be numeric"}, status=400)

    try:
        min_qty = int(data.get("min_qty"))
    except Exception:
        return JsonResponse({"ok": False, "error": "min_qty must be an integer"}, status=400)

    # Optional numerics
    min_ord_total_raw = data.get("min_ord_total")
    min_ord_total = (
        Decimal(str(min_ord_total_raw))
        if min_ord_total_raw not in (None, "", "null")
        else None
    )

    max_uses_raw = data.get("max_uses")
    try:
        max_uses = int(max_uses_raw) if max_uses_raw not in (None, "", "null") else None
    except Exception:
        return JsonResponse({"ok": False, "error": "max_uses must be an integer"}, status=400)

    # Dates
    valid_from = parse_datetime(data.get("valid_from")) if data.get("valid_from") else None
    valid_until = parse_datetime(data.get("valid_until")) if data.get("valid_until") else None

    # Booleans
    is_active = to_bool(data.get("is_active"), True)

    # Product ids (optional)
    product_ids = data.get("product_ids") or []
    if not isinstance(product_ids, list):
        return JsonResponse({"ok": False, "error": "product_ids must be an array"}, status=400)
    try:
        product_ids = [int(x) for x in product_ids]
    except Exception:
        return JsonResponse({"ok": False, "error": "product_ids must be integers"}, status=400)
    requested_count = len(product_ids)

    require_unlinked = to_bool(data.get("require_unlinked"), True)

    # Friendly early validations (DB has checks too via add_discount)
    if disc_method == "percentage":
        if disc_value <= 0:
            return JsonResponse({"ok": False, "error": "percentage must be > 0"}, status=400)
        if disc_value > 100:
            return JsonResponse({"ok": False, "error": "percentage must be ≤ 100"}, status=400)
    else:  # fixed
        if disc_value <= 0:
            return JsonResponse({"ok": False, "error": "fixed discount value must be > 0"}, status=400)

    if min_qty < 0:
        return JsonResponse({"ok": False, "error": "min_qty must be ≥ 0"}, status=400)

    if min_ord_total is not None and min_ord_total < 0:
        return JsonResponse({"ok": False, "error": "min_ord_total must be ≥ 0"}, status=400)

    if max_uses is not None and max_uses < 0:
        return JsonResponse({"ok": False, "error": "max_uses must be ≥ 0"}, status=400)

    # Call SQL
    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(
                """
                SELECT disc_id, updated_count
                FROM public.create_and_apply_discount(
                    %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s::int[], %s
                )
                """,
                [
                    disc_code, disc_value, disc_method, min_qty,
                    min_ord_total, max_uses, valid_from, valid_until, is_active,
                    product_ids if product_ids else None,  # None -> SQL NULL
                    require_unlinked,
                ],
            )
            row = cur.fetchone()
            if not row:
                return JsonResponse({"ok": False, "error": "No result from create_and_apply_discount"}, status=500)
            disc_id, updated_count = row

        # Best-effort skipped count (some may be excluded by unlinked rule or stock/price guards)
        skipped_count = max(0, requested_count - (updated_count or 0))

        return JsonResponse({
            "ok": True,
            "disc_id": disc_id,
            "updated_count": updated_count,
            "requested_count": requested_count,
            "skipped_count": skipped_count,
        })
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


@csrf_protect
@require_http_methods(["POST"])
def update_discount(request, disc_id: int):
    """
    POST /api/discounts/update/<disc_id>/
    Partial update, but ONLY if no product references this discount.
    Returns 409 if linked.
    """
    # parse (JSON or form-data), build getters
    if request.content_type and "application/json" in request.content_type:
        try:
            data = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)
        getv = data.get
    else:
        getv = request.POST.get

    # reject if linked
    with connection.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM public.product WHERE disc_id = %s", [disc_id])
        linked_count = cur.fetchone()[0] or 0
    if linked_count > 0:
        return JsonResponse(
            {
                "ok": False,
                "error": "Cannot edit this discount: it is linked to products. Archive it and create a new one.",
                "linked_product_count": linked_count,
            },
            status=409,
        )

    # helpers
    def as_decimal(k):
        v = getv(k)
        if v in (None, "", "null"): return None
        from decimal import Decimal
        try: return Decimal(str(v))
        except Exception: raise ValueError(f"{k} must be numeric")

    def as_int(k):
        v = getv(k)
        if v in (None, "", "null"): return None
        try: return int(v)
        except Exception: raise ValueError(f"{k} must be an integer")

    def as_bool(k):
        v = getv(k)
        if v is None: return None
        if isinstance(v, bool): return v
        return str(v).strip().lower() in ("1","true","t","yes","y","on")

    from django.utils.dateparse import parse_datetime
    # gather fields (partial)
    new_disc_code = (getv("new_disc_code") or "").strip() if getv("new_disc_code") is not None else None
    disc_method   = (getv("disc_method") or "").strip() if getv("disc_method") is not None else None

    try:
        disc_value    = as_decimal("disc_value")
        min_qty       = as_int("min_qty")
        min_ord_total = as_decimal("min_ord_total")
        max_uses      = as_int("max_uses")
    except ValueError as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=400)

    valid_from = parse_datetime(getv("valid_from")) if getv("valid_from") is not None and getv("valid_from") != "" else None if getv("valid_from") is not None else None
    valid_until = parse_datetime(getv("valid_until")) if getv("valid_until") is not None and getv("valid_until") != "" else None if getv("valid_until") is not None else None
    is_active  = as_bool("is_active")

    # validations for provided fields
    if disc_method is not None and disc_method not in ("fixed","percentage"):
        return JsonResponse({"ok": False, "error": "disc_method must be 'fixed' or 'percentage'"}, status=400)
    if disc_method == "percentage" and disc_value is not None:
        if disc_value <= 0 or disc_value > 100:
            return JsonResponse({"ok": False, "error": "percentage must be between 1 and 100"}, status=400)
    if disc_method == "fixed" and disc_value is not None and disc_value <= 0:
        return JsonResponse({"ok": False, "error": "fixed discount value must be > 0"}, status=400)
    if min_qty is not None and min_qty < 0:
        return JsonResponse({"ok": False, "error": "min_qty must be ≥ 0"}, status=400)
    if min_ord_total is not None and min_ord_total < 0:
        return JsonResponse({"ok": False, "error": "min_ord_total must be ≥ 0"}, status=400)
    if max_uses is not None and max_uses < 0:
        return JsonResponse({"ok": False, "error": "max_uses must be ≥ 0"}, status=400)
    if valid_from and valid_until and valid_until <= valid_from:
        return JsonResponse({"ok": False, "error": "valid_until must be after valid_from"}, status=400)

    # dynamic UPDATE
    sets, params = [], []
    if new_disc_code is not None: sets += ["disc_code = %s"]; params += [new_disc_code]
    if disc_value is not None:    sets += ["disc_value = %s"]; params += [disc_value]
    if disc_method is not None:   sets += ["disc_method = %s"]; params += [disc_method]
    if min_qty is not None:       sets += ["min_qty = %s"]; params += [min_qty]
    if min_ord_total is not None or getv("min_ord_total") is not None:
        sets += ["min_ord_total = %s"]; params += [min_ord_total]
    if max_uses is not None or getv("max_uses") is not None:
        sets += ["max_uses = %s"]; params += [max_uses]
    if getv("valid_from") is not None:
        sets += ["valid_from = %s"]; params += [valid_from]
    if getv("valid_until") is not None:
        sets += ["valid_until = %s"]; params += [valid_until]
    if is_active is not None:
        sets += ["is_active = %s"]; params += [is_active]

    if not sets:
        return JsonResponse({"ok": True, "disc_id": disc_id, "updated": 0})

    params.append(disc_id)

    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(f"UPDATE public.discount SET {', '.join(sets)} WHERE disc_id = %s", params)
            updated = cur.rowcount
        return JsonResponse({"ok": True, "disc_id": disc_id, "updated": updated})
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)

ALLOWED_STATUS = {"all", "current", "active", "inactive"}
ALLOWED_LINKED = {"any", "linked", "unlinked"}

@require_http_methods(["GET"])
def discount_list(request):
    """
    GET /api/discounts/list/?disc_id=...&disc_code=...&only_current=...&status=...&linked=...&now=...&limit=...&offset=...

    Query params (all optional):
      disc_id: int
      disc_code: str (case-insensitive exact)
      only_current: bool  (legacy, honored only when status='all')
      status: 'all' | 'current' | 'active' | 'inactive'   (default 'all')
      linked: 'any' | 'linked' | 'unlinked'               (default 'any')
      now: ISO datetime; defaults to server now()
      limit: int (default 100)
      offset: int (default 0)

    Response:
      {
        ok: true,
        items: [...],
        page: { limit, offset, total },
        params: { ...echo... }
      }
    """

    # helpers
    def _b(s, default=False):
        if s is None:
            return default
        return str(s).strip().lower() in ("1", "true", "t", "yes", "y", "on")

    def _i(s, default=None):
        try:
            return int(s)
        except Exception:
            return default

    def _norm_status(s):
        if not s:
            return "all"
        s = str(s).strip().lower()
        return s if s in ALLOWED_STATUS else "all"

    def _norm_linked(s):
        if not s:
            return "any"
        s = str(s).strip().lower()
        return s if s in ALLOWED_LINKED else "any"

    # read query params
    q_disc_id     = _i(request.GET.get("disc_id"))
    q_disc_code   = request.GET.get("disc_code") or None
    q_only_curr   = _b(request.GET.get("only_current"), False)
    q_status      = _norm_status(request.GET.get("status"))
    q_linked      = _norm_linked(request.GET.get("linked"))
    q_limit       = _i(request.GET.get("limit"), 100)
    q_offset      = _i(request.GET.get("offset"), 0)

    # "now" for window eval
    q_now_param = request.GET.get("now")
    q_now = parse_datetime(q_now_param) if q_now_param else None
    if q_now is None:
        q_now = timezone.now()

    # pagination safety
    if q_limit is None or q_limit < 0:
        q_limit = 100
    if q_offset is None or q_offset < 0:
        q_offset = 0

    def _to_iso(dt):
        try:
            return dt.isoformat() if dt is not None else None
        except Exception:
            return dt

    try:
        # 1) Page items
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM public.view_discount(%s,%s,%s,%s,%s,%s,%s,%s);
                """,
                [
                    q_disc_id,      # p_disc_id
                    q_disc_code,    # p_disc_code
                    q_only_curr,    # p_only_current
                    q_now,          # p_now
                    q_status,       # p_status
                    q_linked,       # p_linked
                    q_limit,        # p_limit
                    q_offset,       # p_offset
                ],
            )
            rows = cur.fetchall()

        # 2) Total (same filters, but no pagination)
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FROM public.view_discount(%s,%s,%s,%s,%s,%s,%s,%s);
                """,
                [
                    q_disc_id,
                    q_disc_code,
                    q_only_curr,
                    q_now,
                    q_status,
                    q_linked,
                    2147483647,  # effectively "no" limit
                    0,
                ],
            )
            total = cur.fetchone()[0]

        cols = [
            "disc_id",
            "disc_code",
            "disc_value",
            "disc_method",
            "min_qty",
            "min_ord_total",
            "max_uses",
            "valid_from",
            "valid_until",
            "is_active",
            "created_at",
            "is_current",
            "product_count",
            "is_linked",     # extra field; frontend may ignore safely
        ]

        items = []
        for r in rows:
            obj = dict(zip(cols, r))
            # normalize datetimes to ISO strings
            obj["valid_from"] = _to_iso(obj["valid_from"])
            obj["valid_until"] = _to_iso(obj["valid_until"])
            obj["created_at"] = _to_iso(obj["created_at"])
            items.append(obj)

        return JsonResponse(
            {
                "ok": True,
                "items": items,
                "page": {
                    "limit": q_limit,
                    "offset": q_offset,
                    "total": total,
                },
                "params": {
                    "disc_id": q_disc_id,
                    "disc_code": q_disc_code,
                    "only_current": q_only_curr,
                    "status": q_status,
                    "linked": q_linked,
                    "now": _to_iso(q_now),
                },
            },
            status=200,
        )

    except Exception as e:
        return JsonResponse(
            {"ok": False, "error": str(e)},
            status=400,
        )