from django.urls import re_path

from mutint_import import import_views, staging, upload_session, views
from mutint_common.guard_registry import costly

urlpatterns = [
    re_path(r'^gd/(?P<sample_id>\d+)/export$', costly('download')(views.gd_export_view), name='gd_export'),
    re_path(r'^vcf/(?P<sample_id>\d+)/export$', costly('download')(views.vcf_export_view), name='vcf_export'),
    # The whole experiment as one zip, re-importable on the MutInt Archive tab.
    re_path(r'^archive/(?P<experiment_id>\d+)/export$', costly('download')(views.archive_export_view),
            name='archive_export'),

    # One place to import anything into an experiment: a strip of tabs from the import tab
    # registry, one per type, and the page itself for `?type=`. A plugin's tab is reachable
    # here without touching this file.
    re_path(r'^$', import_views.import_view, name='import_data'),
    re_path(r'^types/$', import_views.import_types_view, name='import_types'),
    # Run the registered reference annotators against the stored reference, with nothing
    # uploaded: the Update Annotation tab's other button.
    re_path(r'^annotate$', import_views.annotate_view, name='import_annotate'),
    # What the annotation panel under the tab strip polls while a job is in flight. GET, and
    # on every import tab page including plugins' -- see `mutint_import.annotation_status`.
    re_path(r'^annotators/status$', import_views.annotator_status_view,
            name='import_annotator_status'),

    # Chunked upload of breseq result folders. Split into three short requests so a
    # multi-GB drop never depends on a single long-lived POST.
    re_path(r'^uploads/$',
            upload_session.create_upload_session, name='upload_create'),
    # The same staging area opened for a component instead of for the import registry. The
    # chunk endpoint below serves both; there is deliberately no `staging/<id>/finalize`,
    # because what happens next is exactly what core does not know. See mutint_import/staging.py.
    re_path(r'^staging/$',
            staging.create_staging_session, name='staging_create'),
    re_path(r'^uploads/(?P<upload_id>[0-9a-fA-F-]{36})/chunk$',
            costly('free')(upload_session.upload_chunk), name='upload_chunk'),
    re_path(r'^uploads/(?P<upload_id>[0-9a-fA-F-]{36})/finalize$',
            upload_session.finalize_upload, name='upload_finalize'),
    # Polled while finalize runs. A GET, and the only one of these that is: it reads a
    # snapshot the finalize request is writing as it goes.
    re_path(r'^uploads/(?P<upload_id>[0-9a-fA-F-]{36})/progress$',
            upload_session.upload_progress, name='upload_progress'),
    # Abandoning a staged drop -- a declined rename, most often -- rather than leaving it
    # for the TTL reaper.
    re_path(r'^uploads/(?P<upload_id>[0-9a-fA-F-]{36})/cancel$',
            upload_session.cancel_upload, name='upload_cancel'),
]
