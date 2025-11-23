from django.urls import path
from . import views

urlpatterns = [
    # Raw readings (existing)
    path('weather/', views.weather_api, name='weather_api'),

    # Aggregated stats: daily + hourly + raw
    path('weather/history/<str:period>/', views.weather_history_api, name='weather_history_api'),
]
