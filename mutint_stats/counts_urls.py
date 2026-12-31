from django.urls import re_path

from . import views
from mutint_common.guard_registry import costly

# Mounted at ^counts/ (mutint_common/urls.py). The sidebar's entry is a literal path, as
# every core entry is.
urlpatterns = [
    re_path(r'^$', costly(views.counts), name='counts'),
]
