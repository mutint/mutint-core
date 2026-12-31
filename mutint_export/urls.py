from django.urls import re_path

from mutint_export import views
from mutint_common.guard_registry import costly

__author__ = 'dgosting'

# Mounted at ^export/ (mutint_common/urls.py). It used to be ^export with no slash,
# which forced this file to spell the separator itself as '^/experiment_index$' --
# a route beginning with a slash, which is what urls.W002 was reporting on every
# management command. The paths served are unchanged: /export/ and
# /export/experiment_index.
urlpatterns = [
    re_path(r'^$', costly('download')(views.export), name="export"),
    re_path(r'^experiment_index$', costly('download')(views.export_experiment_index),
            name="export_experiment_index"),
]
