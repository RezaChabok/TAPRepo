"""API URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import include, path
from rest_framework.schemas import get_schema_view
from rest_framework.throttling import AnonRateThrottle
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView


class ThrottledTokenObtainPairView(TokenObtainPairView):
    throttle_classes = (AnonRateThrottle,)


api_patterns = [
    path('api/v1/', include('Workspace.urls')),
    path('api/v1/', include('Target.engagement_urls')),
    path('api/v1/', include(('Target.urls', 'target-v1'), namespace='target-v1')),
    path('api/v1/', include(('Parameter.urls', 'parameter-v1'), namespace='parameter-v1')),
    path('api/v1/knowledge/', include('Knowledge.urls')),
    path('api/v1/vih/', include('VihIntegration.api_urls')),
    path('api/token/', ThrottledTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
]


urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('Target.urls')),
    path('', include('Parameter.urls')),
    *api_patterns,
    path('api/schema/', get_schema_view(title='Pentest Workbench API', version='1.0.0', patterns=api_patterns), name='openapi-schema'),
    path('dashboard/login/', LoginView.as_view(template_name='dashboard/login.html'), name='dashboard-login'),
    path('dashboard/logout/', LogoutView.as_view(), name='dashboard-logout'),
    path('dashboard/', include('Dashboard.urls')),
]
