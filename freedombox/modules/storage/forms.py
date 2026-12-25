# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forms for directory selection."""

import os

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _

from freedombox import app as app_module
from freedombox.modules import storage
from freedombox.modules.samba import privileged as samba_privileged

from . import privileged, udisks2


def get_available_samba_shares():
    """Get available samba shares."""
    available_shares = []
    if _is_app_enabled('samba'):
        samba_shares = samba_privileged.get_shares()
        if samba_shares:
            disks = storage.get_mounts()
            for share in samba_shares:
                for disk in disks:
                    if share['mount_point'] == disk['mount_point']:
                        available_shares.append(share)
                        break
    return available_shares


def _is_app_enabled(app_id):
    """Check whether a module is enabled."""
    app = app_module.App.get(app_id)
    if not app.needs_setup() and app.is_enabled():
        return True

    return False


class DirectoryValidator:
    """Validation helper to check a directory."""

    username = None
    check_writable = False
    check_creatable = False
    add_user_to_share_group = False
    service_to_restart = None

    def __init__(self, username=None, check_writable=None,
                 check_creatable=None):
        """Initialize the validator."""
        if username is not None:
            self.username = username
        if check_writable is not None:
            self.check_writable = check_writable
        if check_creatable is not None:
            self.check_creatable = check_creatable

    def __call__(self, value):
        """Validate a directory."""
        if not value.startswith('/'):
            raise ValidationError(_('Invalid directory name.'), 'invalid')

        try:
            if not self.username:
                raise ValueError('Invalid username for directory validator')

            privileged.validate_directory(value, self.check_creatable,
                                          self.check_writable,
                                          for_user=self.username)
        except FileNotFoundError:
            raise ValidationError(_('Directory does not exist.'), 'invalid')
        except NotADirectoryError:
            raise ValidationError(_('Path is not a directory.'), 'invalid')
        except PermissionError as exception:
            if exception.args[0] == 'read':
                raise ValidationError(
                    _('Directory is not readable by the user.'), 'invalid')
            else:
                raise ValidationError(
                    _('Directory is not writable by the user.'), 'invalid')


class DirectorySelectForm(forms.Form):
    """Directory selection form."""
    storage_dir = forms.ChoiceField(choices=[], label=_('Directory'),
                                    required=True)
    storage_subdir = forms.CharField(label=_('Subdirectory (optional)'),
                                     required=False)

    def __init__(self, title=None, help_text='', default='/',
                 validator=DirectoryValidator, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['storage_dir'].label = title
        self.fields['storage_dir'].help_text = help_text
        self.validator = validator
        self.default = default
        self.set_form_data()

    def clean(self):
        """Clean and validate form data."""
        storage_dir = self.cleaned_data['storage_dir']
        storage_subdir = self.cleaned_data['storage_subdir']
        if storage_dir != '/':
            storage_subdir = storage_subdir.lstrip('/')
        storage_path = os.path.realpath(
            os.path.join(storage_dir, storage_subdir))
        if self.validator:
            self.validator(storage_path)
        self.cleaned_data.update({'storage_path': storage_path})

    def get_initial(self, choices):
        """Get initial form data."""
        initial_selection = ()
        subdir = ''
        storage_path = self.initial['storage_path']
        for choice in choices:
            if storage_path.startswith(choice[0]):
                initial_selection = choice
                subdir = storage_path.split(choice[0], 1)[1].strip('/')
                if choice[0] == '/':
                    subdir = '/' + subdir
                break
        return (initial_selection, subdir)

    def set_form_data(self):
        """Set initial form data."""
        choices = []
        if self.default:
            choices = choices + [(self.default, '{0}: {1}'.format(
                _('Default'), self.default))]
        available_shares = get_available_samba_shares()
        for share in available_shares:
            if share['share_type'] != 'home':
                share_type = _('Share')
                if share['share_type'] == 'group':
                    share_type = _('Group Share')
                elif share['share_type'] == 'open':
                    share_type = _('Open Share')
                selection_text = 'Samba {0} ({1}): {2}'.format(
                    share_type, share['name'], share['path'])
                choices = choices + [(share['path'], selection_text)]
        choices = choices + [('/', _('Other directory (specify below)'))]

        initial_value, subdir = self.get_initial(choices)

        self.fields['storage_dir'].choices = choices
        self.initial['storage_dir'] = initial_value
        self.initial['storage_subdir'] = subdir


def _get_addable_device_choices() -> list[tuple[str, str]]:
    """Return choices for devices that can be added to disk arrays."""
    return [(device.to_string(), device.label_verbose)
            for device in udisks2.MDRaid.get_addable_devices()]


class RaidCreateForm(forms.Form):
    """Form to create a new disk array (RAID)."""

    name = forms.CharField(
        label=_('Name of the disk array'), max_length=32, required=True,
        validators=[RegexValidator(r'^[a-zA-Z0-9_][a-zA-Z0-9\-_.]{,31}$')],
        help_text=_('Must use English alphabets, numbers, dot, hyphen, '
                    'or underscore.'))

    level = forms.ChoiceField(
        label=_('Level'), help_text=_(
            'This decides how many devices may fail before data loss occurs.'),
        required=True, initial='raid5')

    devices_to_add = forms.MultipleChoiceField(
        label=_('Member devices'),
        help_text=_('Select the devices to create disk array with.'),
        widget=forms.CheckboxSelectMultiple, required=True)

    def __init__(self, *args, **kwargs):
        """Populate initial values and choices for form fields."""
        super().__init__(*args, **kwargs)

        # Determine an unused RAID name
        raid_devices = udisks2.get_raid_devices()
        raid_names = {device.simple_name for device in raid_devices.values()}
        for index in range(1024):
            name = f'raid{index}'
            if name not in raid_names:
                self.fields['name'].initial = name
                break
        else:
            raise Exception('Could not find a free disk array name.')

        # RAID Level
        self.fields['level'].choices = []
        for level, (verbose, description) in udisks2.raid_get_levels().items():
            self.fields['level'].choices.append(
                (level, f'{verbose} ({description})'))

        # Devices to add
        self.fields['devices_to_add'].choices = _get_addable_device_choices()

    def clean(self):
        """Check the number of devices selected."""
        cleaned_data = super().clean()
        minimum_devices = 2
        if cleaned_data['level'] == 'raid6':
            minimum_devices = 4

        if len(cleaned_data.get('devices_to_add', [])) < minimum_devices:
            raise ValidationError(
                _('At least {no_of_devices} devices are required '
                  'for this level.').format(no_of_devices=minimum_devices))

        # Multiple devices from the same drive.
        if cleaned_data['level'] != 'raid0':
            devices_to_add = [
                udisks2.RaidAddableDevice.new_from_string(device)
                for device in cleaned_data['devices_to_add']
            ]
            if udisks2.raid_has_duplicate_drives(devices_to_add):
                raise ValidationError(
                    _('At least two of the devices are from the same disk '
                      'drive. The disk array will not be able to tolerate '
                      'that disk drive\'s failure.'))

        return cleaned_data


class RaidAddMemberForm(forms.Form):
    """Form to add a member device to disk array (RAID)."""

    device_to_add = forms.ChoiceField(
        label=_('Select the device to add to the disk array'),
        widget=forms.RadioSelect, required=True)

    def __init__(self, *args, **kwargs):
        """Receive and store the raid device to work on."""
        super().__init__(*args, **kwargs)

        self.fields['device_to_add'].choices = _get_addable_device_choices()
