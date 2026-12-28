from django.urls import include, re_path

from mutint_search import views

__author__ = 'dgosting'

urlpatterns = [
    re_path(r'^$', views.search, name="search"),
    re_path(r'^experiment/(?P<pk>[0-9]+)/$', views.search_experiment, name="search_experiment"),
]
