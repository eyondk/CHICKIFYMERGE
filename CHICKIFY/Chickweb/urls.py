from django.urls import path
from . import views
urlpatterns = [
    path("member/", views.index, name="index"),
    # EXACT path your React app calls:
    path("api/analytics/dashboard", views.analytics_dashboard, name="analytics-dashboard"),
    #LOG IN
    path("api/auth/csrf/",  views.csrf,       name="auth-csrf"),
    path("api/auth/login/", views.login_view, name="auth-login"),
    path("api/auth/logout/",views.logout_view,name="auth-logout"),
    path("api/auth/me/",    views.me,         name="auth-me"),
    #ADD/UPDATE/LIST PRODUCT
    path("api/products/create/", views.create_product, name="product-create"),
    path("api/products/list/", views.product_list, name="product-list"),
    path("api/products/update/<int:prod_id>/", views.update_product, name="product-update"),
    #USER
    path("api/users/list/", views.users_list, name="users-list"),
    path("api/users/stats/", views.users_stats, name="users-stats"),
    #DISCOUNT
    path("api/discounts/create/", views.create_discount, name="discount-create"),
    path("api/discounts/list/", views.discount_list, name="discount-list"),
    path("api/discounts/update/<int:disc_id>/", views.update_discount, name="discount-update"),
    path("api/discounts/archive/<int:disc_id>/", views.archive_discount, name="discount-archive"),
    path("api/discounts/eligible/", views.eligible_products_for_discount, name="eligible_products_for_discount"),
    path("api/discounts/create_apply/", views.create_discount_and_apply, name="create_discount_and_apply"),
]