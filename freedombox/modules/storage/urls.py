# SPDX-License-Identifier: AGPL-3.0-or-later
"""
URLs for the disks module.
"""

from django.urls import re_path

from . import views

urlpatterns = [
    re_path(r'^sys/storage/$', views.StorageAppView.as_view(), name='index'),
    re_path(r'^sys/storage/expand$', views.expand, name='expand'),
    re_path(r'^sys/storage/eject/(?P<device_path>[A-Za-z0-9%_.\-~]+)/$',
            views.eject, name='eject'),
    re_path(r'^sys/storage/raid/(?P<uuid>[a-f0-9:]+)/$', views.raid_device,
            name='raid-device'),
    re_path(r'^sys/storage/raid/create/$', views.RaidCreateView.as_view(),
            name='raid-create'),
    re_path(r'^sys/storage/raid/(?P<uuid>[a-f0-9:]+)/delete/$',
            views.RaidDeleteView.as_view(), name='raid-delete'),
    re_path(r'^sys/storage/raid/(?P<uuid>[a-f0-9:]+)/add/$',
            views.RaidAddMemberView.as_view(), name='raid-add-member'),
    re_path(
        r'^sys/storage/raid/(?P<uuid>[a-f0-9:]+)/remove/(?P<member>[^/]+)/$',
        views.RaidRemoveMemberView.as_view(), name='raid-remove-member'),
]
