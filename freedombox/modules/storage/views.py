# SPDX-License-Identifier: AGPL-3.0-or-later
"""Views for storage module."""

import logging
import urllib.parse

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from django.views.generic import FormView, TemplateView

from freedombox import utils, views
from freedombox.modules import storage

from . import forms, privileged, udisks2

logger = logging.getLogger(__name__)


class StorageAppView(views.AppView):
    """Show storage information."""

    app_id = 'storage'
    template_name = 'storage.html'

    def get_context_data(self, *args, **kwargs):
        """Return template context data."""
        context = super().get_context_data(*args, **kwargs)

        disks = storage.get_disks()
        root_device = storage.get_root_device(disks)
        expandable_root_size = storage.is_expandable(root_device)
        expandable_root_size = utils.format_bytes(expandable_root_size)

        context['disks'] = disks
        context['expandable_root_size'] = expandable_root_size
        context['raid_devices'] = udisks2.get_raid_devices()
        return context


def expand(request):
    """Warn and expand the root partition."""
    disks = storage.get_disks()
    root_device = storage.get_root_device(disks)

    if request.method == 'POST':
        expand_partition(request, root_device)
        return redirect(reverse('storage:index'))

    expandable_root_size = storage.is_expandable(root_device)
    expandable_root_size = utils.format_bytes(expandable_root_size)
    return TemplateResponse(
        request, 'storage_expand.html', {
            'title': _('Expand Root Partition'),
            'expandable_root_size': expandable_root_size
        })


def expand_partition(request, device):
    """Expand the partition."""
    try:
        privileged.expand_partition(device)
    except Exception as exception:
        messages.error(
            request,
            _('Error expanding partition: {exception}').format(
                exception=exception))
    else:
        messages.success(request, _('Partition expanded successfully.'))


@require_POST
def eject(request, device_path):
    """Eject a device, given its path.

    Device path is quoted with slashes written as %2F.

    """
    device_path = urllib.parse.unquote(device_path)

    try:
        drive = privileged.eject(device_path)
        if drive:
            messages.success(
                request,
                _('{drive_vendor} {drive_model} can be safely unplugged.').
                format(drive_vendor=drive['vendor'],
                       drive_model=drive['model']))
        else:
            messages.success(request, _('Device can be safely unplugged.'))
    except Exception as exception:
        views.messages_error(request, _('Error ejecting device.'), exception)

    return redirect(reverse('storage:index'))


def _get_raid_device(uuid: str) -> udisks2.MDRaid:
    """Find a RAID device to work on or raise Http404 exception."""
    raid_devices = udisks2.get_raid_devices()
    for device in raid_devices.values():
        if device.uuid == uuid:
            return device
    else:
        raise Http404()


def raid_device(request, uuid):
    """View details of a RAID device."""
    device = _get_raid_device(uuid)
    title = _('Disk Array (RAID): {name}')
    refresh_page_sec = None
    if device.sync_action and device.sync_action != 'idle':
        refresh_page_sec = 3

    return TemplateResponse(
        request, 'storage_raid_device.html', {
            'title': title.format(name=device.simple_name),
            'device': device,
            'refresh_page_sec': refresh_page_sec,
        })


class RaidCreateView(FormView):
    """Create a new RAID device."""
    template_name = 'storage_raid_create.html'
    form_class = forms.RaidCreateForm

    def get_context_data(self, **kwargs):
        """Add context related to the disk array."""
        context = super().get_context_data(**kwargs)
        context['title'] = _('Create a disk array (RAID)')
        return context

    def form_valid(self, form):
        """Create a disk array from selected devices."""
        level = form.cleaned_data['level']
        name = form.cleaned_data['name']
        try:
            devices_to_add = [
                udisks2.RaidAddableDevice.new_from_string(device).prepare()
                for device in form.cleaned_data['devices_to_add']
            ]
            raid_device = udisks2.raid_create(devices_to_add, level, name)
            messages.success(
                self.request,
                _('Disk array created. It may take time to syncronize and '
                  'will be in degraded state until then.'))
            return redirect(
                reverse('storage:raid-device',
                        kwargs={'uuid': raid_device.uuid}))
        except udisks2.Error as exception:
            messages.error(
                self.request,
                _('Could not create disk array: {error}').format(
                    error=exception))

        return redirect(reverse('storage:index'))


class RaidDeleteView(TemplateView):
    """Delete a RAID device and perform clean up on all members."""
    template_name = 'storage_raid_delete.html'

    def get_context_data(self, **kwargs):
        """Return additional context for rendering the template."""
        context = super().get_context_data(**kwargs)
        context['title'] = _('Delete disk array (RAID)?')
        context['device'] = _get_raid_device(self.kwargs['uuid'])
        return context

    def post(self, request, uuid):
        """Delete the disk array."""
        raid_device = _get_raid_device(uuid)

        try:
            # 'tear-down' all children will be cleaned up.
            raid_device.delete({'tear-down': udisks2.glib.Variant('b', True)})
            messages.success(request, _('Disk array deleted.'))
        except udisks2.Error as exception:
            messages.error(
                request,
                _('Could not delete disk array: {error}').format(
                    error=exception))

        return redirect(reverse('storage:index'))


class RaidAddMemberView(FormView):
    """Add a RAID member from a RAID device."""
    template_name = 'storage_raid_add_member.html'
    form_class = forms.RaidAddMemberForm

    def get_success_url(self):
        """Return the URL to redirect to after processing a valid form."""
        return reverse('storage:raid-device',
                       kwargs={'uuid': self.raid_device.uuid})

    def dispatch(self, request, *args, **kwargs):
        """Dispatch request to one of methods of the class."""
        self.raid_device = _get_raid_device(self.kwargs['uuid'])
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        """Add context related to the disk array."""
        context = super().get_context_data(**kwargs)
        context['title'] = _('Add member device')
        context['device'] = self.raid_device
        return context

    def form_valid(self, form):
        """Add the selected device to RAID array."""
        addable_device_string = form.cleaned_data['device_to_add']
        try:
            addable_device = udisks2.RaidAddableDevice.new_from_string(
                addable_device_string)
            device_to_add = addable_device.prepare()
            self.raid_device.add_device(device_to_add, {})
            messages.success(self.request,
                             _('Member device added to disk array.'))
        except udisks2.Error as exception:
            messages.error(
                self.request,
                _('Could not add member device to disk array: {error}').format(
                    error=exception))

        return super().form_valid(form)


class RaidRemoveMemberView(TemplateView):
    """Remove a RAID member from a RAID device."""
    template_name = 'storage_raid_remove_member.html'

    def setup(self, *args, **kwargs):
        """Unquote the 'member' argument to the view."""
        super().setup(*args, **kwargs)
        self.kwargs['member'] = urllib.parse.unquote(self.kwargs['member'])

    def _get_raid_member(self, raid_device: udisks2.MDRaid,
                         member: str) -> udisks2.ActiveDevice:
        """Find and return an active member of RAID device."""
        for active_device in raid_device.active_devices:
            if active_device.block.preferred_device == self.kwargs['member']:
                return active_device
        else:
            raise Http404()

    def get_context_data(self, **kwargs):
        """Return additional context for rendering the template."""
        context = super().get_context_data(**kwargs)
        context['title'] = _('Remove member device')
        context['device'] = _get_raid_device(self.kwargs['uuid'])
        context['member_device'] = self._get_raid_member(
            context['device'], self.kwargs['member'])
        return context

    def post(self, request, uuid, member):
        """Remove a member from disk array."""
        raid_device = _get_raid_device(uuid)
        member_device = self._get_raid_member(raid_device,
                                              self.kwargs['member'])

        try:
            # 'wipe' will remove RAID device signature from the removed device.
            # After that it can be added back again if needed.
            raid_device.remove_device(
                member_device.block.object_path,
                {'wipe': udisks2.glib.Variant('b', True)})
            messages.success(request,
                             _('Member device removed from disk array.'))
        except udisks2.Error as exception:
            messages.error(
                request,
                _('Could not remove member device from disk array: {error}').
                format(error=exception))

        return redirect(reverse('storage:raid-device', kwargs={'uuid': uuid}))
