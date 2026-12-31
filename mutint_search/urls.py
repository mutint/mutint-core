from django.urls import include, re_path

from mutint_search import views
from mutint_common.guard_registry import costly

__author__ = 'dgosting'

urlpatterns = [
    re_path(r'^$', costly(views.search), name="search"),
    re_path(r'^experiment/(?P<pk>[0-9]+)/$', costly(views.search_experiment), name="search_experiment"),
]
