from django.urls import path
from .views import CustomLoginView, CustomLogoutView, ForcePasswordChangeView, ProfileView

app_name = 'accounts'

urlpatterns = [
    path('login/', CustomLoginView.as_view(), name='login'),
    path('logout/', CustomLogoutView.as_view(), name='logout'),
    path('force-password-change/', ForcePasswordChangeView.as_view(), name='force_password_change'),
    path('profile/', ProfileView.as_view(), name='profile'),
]
