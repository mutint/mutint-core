from django.urls import re_path

from . import views

# Mounted at ^counts/ (mutint_common/urls.py). The sidebar's entry is a literal path, as
# every core entry is.
urlpatterns = [
    re_path(r'^$', views.counts, name='counts'),
]
