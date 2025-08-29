from django.shortcuts import render
from django.http import JsonResponse
import logging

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