from django.urls import path
from . import views
urlpatterns = [
    path("member/", views.index, name="index"),
    # EXACT path your React app calls:
    path("api/analytics/dashboard", views.analytics_dashboard, name="analytics-dashboard"),
    
    
]