from django.shortcuts import render
from django.http import JsonResponse
from django.views.decorators.http import require_POST, require_GET
from django.views.decorators.csrf import ensure_csrf_cookie, csrf_protect
from django.contrib.auth import authenticate, login, logout, get_user_model
from django.db import connection
import json, logging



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
