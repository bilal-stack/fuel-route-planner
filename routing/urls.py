from django.urls import path

from . import views

app_name = 'routing'

urlpatterns = [
    path('api/route/', views.RoutePlanView.as_view(), name='route-plan'),
    path('', views.map_view, name='map'),
]
