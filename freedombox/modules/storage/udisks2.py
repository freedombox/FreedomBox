# SPDX-License-Identifier: AGPL-3.0-or-later
"""Handle disk operations using UDisk2 DBus API."""

import functools
import json
import logging
import sys
import threading
from dataclasses import dataclass
from typing import Any

from freedombox import cfg, utils
from freedombox.utils import import_from_gi

from . import privileged

glib = import_from_gi('GLib', '2.0')
gio = import_from_gi('Gio', '2.0')

_DBUS_NAME = 'org.freedesktop.UDisks2'

_INTERFACES: dict[str, str] = {
    'Ata': 'org.freedesktop.UDisks2.Drive.Ata',
    'Block': 'org.freedesktop.UDisks2.Block',
    'Drive': 'org.freedesktop.UDisks2.Drive',
    'Encrypted': 'org.freedesktop.UDisks2.Encrypted',
    'Filesystem': 'org.freedesktop.UDisks2.Filesystem',
    'Job': 'org.freedesktop.UDisks2.Job',
    'LogicalVolume': 'org.freedesktop.UDisks2.LogicalVolume',
    'Loop': 'org.freedesktop.UDisks2.Loop',
    'Manager': 'org.freedesktop.UDisks2.Manager',
    'MDRaid': 'org.freedesktop.UDisks2.MDRaid',
    'ObjectManager': 'org.freedesktop.DBus.ObjectManager',
    'Partition': 'org.freedesktop.UDisks2.Partition',
    'PartitionTable': 'org.freedesktop.UDisks2.PartitionTable',
    'PhysicalVolume': 'org.freedesktop.UDisks2.PhysicalVolume',
    'Properties': 'org.freedesktop.DBus.Properties',
    'Swapspace': 'org.freedesktop.UDisks2.Swapspace',
    'UDisks2': 'org.freedesktop.UDisks2',
    'VolumeGroup': 'org.freedesktop.UDisks2.VolumeGroup',
}

_OBJECTS: dict[str, str] = {
    'drives': '/org/freedesktop/UDisks2/drives/',
    'jobs': '/org/freedesktop/UDisks2/jobs/',
    'Manager': '/org/freedesktop/UDisks2/Manager',
    'UDisks2': '/org/freedesktop/UDisks2',
}

_ERRORS: dict[str, str] = {
    'AlreadyMounted': 'org.freedesktop.UDisks2.Error.AlreadyMounted',
    'Failed': 'org.freedesktop.UDisks2.Error.Failed',
}

_jobs: dict[str, Any] = {}

logger = logging.getLogger(__name__)


def _get_dbus_proxy(object_, interface):
    """Return a DBusProxy for a given UDisks2 object and interface."""
    connection = gio.bus_get_sync(gio.BusType.SYSTEM)
    return gio.DBusProxy.new_sync(connection, gio.DBusProxyFlags.NONE, None,
                                  _DBUS_NAME, object_, interface)


def _get_objects():
    """Return a list of all UDisks2 objects."""
    manager = _get_dbus_proxy(_OBJECTS['UDisks2'],
                              _INTERFACES['ObjectManager'])
    return manager.GetManagedObjects()


class Error(Exception):
    """Base for exceptions raised during Udisks2 operations."""

    @staticmethod
    def create_from_dbus_message(error_message: str):
        """Raise an exception object based on a generic error."""
        error_message_parts = error_message.split(':')
        try:
            error_code = error_message_parts[1]
            final_part = error_code.rpartition('.')[2]
            class_name = f'Error{final_part}'
            cls = getattr(sys.modules[__name__], class_name)
            return cls(error_message_parts[2])
        except (IndexError, AttributeError):
            return Error(error_message_parts[2])


class ErrorFailed(Error):
    """The operation failed."""


class ErrorCancelled(Error):
    """The operation was cancelled."""


class ErrorAlreadyCancelled(Error):
    """The operation has already been cancelled."""


class ErrorNotAuthorized(Error):
    """Not authorized to perform the requested operation."""


class ErrorNotAuthorizedCanObtain(ErrorNotAuthorized):
    """Not authorized to perform the requested operation.

    But authorization can be obtained through e.g. authentication.
    """


class ErrorNotAuthorizedDismissed(ErrorNotAuthorized):
    """Not authorized to perform the requested operation.

    An authentication dialog was shown and the user dismissed it.
    """


class ErrorAlreadyMounted(Error):
    """The device is already mounted."""


class ErrorNotMounted(Error):
    """The device is not mounted."""


class ErrorOptionNotPermitted(Error):
    """Not permitted to use the requested option."""


class ErrorMountedByOtherUser(Error):
    """The device is mounted by another user."""


class ErrorMountedAlreadyUnmounted(Error):
    """The device is already unmounting."""


class ErrorNotSupported(Error):
    """The operation is not supported due to missing driver/tool support."""


class ErrorTimedOut(Error):
    """The operation timed out."""


class ErrorWouldWakeup(Error):
    """The operation would wake up a disk that is in a deep-sleep state."""


class ErrorDeviceBusy(Error):
    """Attempting to unmount a device that is busy."""


class Proxy:
    """Base methods for abstraction over UDisks2 DBus proxy objects."""
    interface: str | None = None
    properties: dict[str, tuple[str, str]] = {}
    methods: dict[str, tuple[str, str]] = {}

    def __init__(self, object_path):
        """Return an object instance."""
        self.object_path = object_path
        self._proxy = _get_dbus_proxy(object_path, self.interface)

    def __getattr__(self, name):
        """Retrieve a property from underlying proxy or delegate."""
        if name not in self.properties:
            return functools.partial(self.call, name)

        signature, original_name = self.properties[name]
        value = self._proxy.get_cached_property(original_name)

        if value is None:
            return value

        if signature.startswith('a(') or signature == 'ao':
            return value

        if signature == 'ay':
            return bytes(value)[:-1].decode()

        if signature == 'aay':
            return [bytes(value_item).decode()[:-1] for value_item in value]

        if signature in ('s', 'b', 'o', 'u', 't', 'd'):
            return glib.Variant.unpack(value)

        raise ValueError('Unhandled type')

    def call(self, method_name, *args, **kwargs):
        """Call a method in proxy object and handle errors."""
        signature, original_name = self.methods[method_name]
        try:
            return getattr(self._proxy, original_name)(signature, *args,
                                                       **kwargs)
        except glib.GError as exception:
            raise Error.create_from_dbus_message(exception.message)

    @classmethod
    def object_has_interface(cls, obj) -> bool:
        """Return whether the object implements this interface."""
        objects = _get_objects()
        try:
            interfaces = objects[obj.object_path]
        except KeyError:
            return False

        return cls.interface in interfaces


class Manager(Proxy):
    """Abstration for UDisks2 Manager."""
    interface = _INTERFACES['Manager']
    methods = {
        'mdraid_create': ('(aossta{sv})', 'MDRaidCreate'),
    }


class Drive(Proxy):
    """Abstraction for UDisks2 Drive."""
    interface = _INTERFACES['Drive']
    properties = {
        'id': ('s', 'Id'),
        'model': ('s', 'Model'),
        'serial': ('s', 'Serial'),
        'size': ('t', 'Size'),
        'vendor': ('s', 'Vendor'),
    }

    @property
    def easy_id(self):
        """Return a user visible string that can be used to identification."""
        parts = filter(bool, [self.vendor, self.model, self.serial])
        return ' '.join(parts) or self.serial


class BlockDevice(Proxy):
    """Abstraction for UDisks2 Block device."""
    interface = _INTERFACES['Block']
    properties = {
        'configuration': ('a(sa{sv})', 'Configuration'),
        'crypto_backing_device': ('o', 'CryptoBackingDevice'),
        'device': ('ay', 'Device'),
        'drive': ('o', 'Drive'),
        'hint_ignore': ('b', 'HintIgnore'),
        'hint_system': ('b', 'HintSystem'),
        'id': ('s', 'Id'),
        'id_label': ('s', 'IdLabel'),
        'id_type': ('s', 'IdType'),
        'id_usage': ('s', 'IdUsage'),
        'md_raid': ('o', 'MDRaid'),
        'md_raid_member': ('o', 'MDRaidMember'),
        'preferred_device': ('ay', 'PreferredDevice'),
        'size': ('t', 'Size'),
        'symlinks': ('aay', 'Symlinks'),
    }
    methods = {
        'format': ('(sa{sv})', 'Format'),
    }

    @property
    def drive(self) -> Drive | None:
        """Return the Drive object associated with the block device."""
        object_path = self.__getattr__('drive')
        return Drive(object_path) if object_path != '/' else None

    @property
    def easy_id(self):
        """Return a simplified identifier for the user."""
        from django.utils.translation import gettext as _

        ids = []
        if Partition.object_has_interface(self):
            ids.append(_('Partition'))

        drive = self.drive
        if drive and drive.model:
            ids.append(drive.model)
        else:
            ids.append(_('Drive'))

        id_ = ' - '.join(ids)
        if drive and drive.serial:
            id_ += ' ' + _('(Serial: {drive_serial_number})').format(
                drive_serial_number=drive.serial)

        return id_

    def is_filesystem(self) -> bool:
        """Return if the block device has a Filesystem."""
        return Filesystem.object_has_interface(self)

    @property
    def filesystem(self) -> 'Filesystem':
        """Return the object cast as Filesystem."""
        return Filesystem(self.object_path)

    def is_partition_table(self) -> bool:
        """Return if the block device has a partition table."""
        return PartitionTable.object_has_interface(self)

    @property
    def partition_table(self) -> 'PartitionTable':
        """Return the object cast as PartitionTable."""
        return PartitionTable(self.object_path)


class Partition(Proxy):
    """Abstraction for UDisks2 Partition."""
    interface = _INTERFACES['Partition']
    properties = {
        'is_container': ('b', 'IsContainer'),
        'name': ('s', 'Name'),
        'number': ('u', 'Number'),
        'offset': ('t', 'Offset'),
        'size': ('t', 'Size'),
        'table': ('o', 'Table'),
        'type': ('s', 'Type'),
    }

    @property
    def block(self):
        """Return the object cast as BlockDevice."""
        return BlockDevice(self.object_path)

    @property
    def partition_table(self):
        """Return the partition table as PartitionTable object."""
        return PartitionTable(self.table)

    @property
    def type_verbose(self):
        """Return partition type as a user visible string."""
        from django.utils.translation import gettext as _

        if self.partition_table.type == 'dos' and self.type:
            type_map = {
                '0x05': _('Extended'),
                '0x07': _('NTFS'),
                '0x0b': _('FAT32'),
                '0x0c': _('FAT32'),
                '0x0f': _('Extended'),
                '0x82': _('Linux swap'),
                '0x83': _('Linux filesystem'),
                '0x8e': _('Logical Volume Manager (LVM)'),
            }
            return type_map.get(self.type.lower(), _('Other'))

        if self.partition_table.type == 'gpt' and self.type:
            type_map = {
                '0fc63daf-8483-4772-8e79-3d69d8477de4':
                    _('Linux filesystem'),
                '0657fd6d-a4ab-43c4-84e5-0933c84b4f4f':
                    _('Linux swap'),
                '933ac7e1-2eb4-4f13-b844-0e14e2aef915':
                    _('Linux home'),
                '773f91ef-66d4-49b5-bd83-d683bf40ad16':
                    _('Linux home'),
                'ca7d7ccb-63ed-4c53-861c-1742536059cc':
                    _('Linux encrypted'),
                'e6d6d379-f507-44c2-a23c-238f2a3df928':
                    _('Logical Volume Manager (LVM)'),
            }
            return type_map.get(self.type.lower(), _('Other'))

        return _('Other')


class PartitionTable(Proxy):
    """Abstraction for UDisks2 PartitionTable."""
    interface = _INTERFACES['PartitionTable']
    properties = {
        'partitions': ('ao', 'Partitions'),
        'type': ('s', 'Type'),
    }
    methods = {
        'create_partition': ('(ttssa{sv})', 'CreatePartition'),
        'create_partition_and_format':
            ('(ttssa{sv}sa{sv})', 'CreatePartitionAndFormat'),
    }

    @property
    def partitions(self):
        """Return a list of Partition objects."""
        parts = self.__getattr__('partitions')
        return sorted([Partition(part) for part in parts],
                      key=lambda item: item.number)


class Filesystem(Proxy):
    """Abstraction for UDisks2 Filesystem."""
    interface = _INTERFACES['Filesystem']
    properties = {
        'mount_points': ('aay', 'MountPoints'),
        'size': ('t', 'Size'),
    }


class Loop(Proxy):
    """Abstraction for UDisks2 Loop."""
    interface = _INTERFACES['Loop']
    properties = {'backing_file': ('ay', 'BackingFile')}


class Swapspace(Proxy):
    """Abstraction for UDisks2 Swapspace."""
    interface = _INTERFACES['Swapspace']
    properties = {'active': ('b', 'Active')}


class Encrypted(Proxy):
    """Abstraction for UDisks2 Encrypted."""
    interface = _INTERFACES['Encrypted']
    properties = {'active': ('b', 'Active')}


@dataclass
class ActiveDevice:
    """Information about a device that is a member of RAID device."""
    block: BlockDevice
    slot: int
    state: list[str]
    num_read_errors: int
    expansion: object

    @property
    def state_verbose(self) -> list[str]:
        """Return a description of state of the device."""
        from django.utils.translation import gettext as _

        state_map = {
            'faulty': _('Faulty'),
            'in_sync': _('In sync'),
            'write_mostly': _('Write mostly'),
            'blocked': _('Blocked'),
            'spare': _('Spare'),
        }
        return [state_map.get(state, _('Unknown')) for state in self.state]


@dataclass
class RaidAddableDevice:
    """Information about a device that can be added to the disk array."""
    block_device: BlockDevice
    is_free_space: bool = False
    offset: None | int = None
    size: None | int = None

    @staticmethod
    def new_from_string(string: str) -> 'RaidAddableDevice':
        """Return an object create from de-serialized string."""
        values = json.loads(string)
        values['block_device'] = BlockDevice(values['block_device'])
        return RaidAddableDevice(**values)

    def to_string(self) -> str:
        """Return a string representing the object."""
        return json.dumps({
            'block_device': self.block_device.object_path,
            'is_free_space': self.is_free_space,
            'offset': self.offset,
            'size': self.size
        })

    def prepare(self) -> str:
        """Create a partition for free space if needed."""
        if not self.is_free_space:
            return self.block_device.object_path

        partition_table = PartitionTable(self.block_device.object_path)
        return partition_table.create_partition(self.offset, self.size, '', '',
                                                {})

    @property
    def label_verbose(self) -> str:
        """Return a label that can be present to the user."""
        from django.utils.translation import gettext_lazy as _
        if not self.is_free_space:
            label = _('{size} - {drive_id} - {device_path}')
            size = self.block_device.size
        else:
            label = _('{size} - Free space on {drive_id} - {device_path}')
            size = self.size

        drive_id = self.block_device.easy_id
        device_path = self.block_device.preferred_device
        size_string = utils.format_bytes(size)
        return label.format(size=size_string, drive_id=drive_id,
                            device_path=device_path)


def raid_get_levels() -> dict[str, tuple[object, object]]:
    """Return a dict of RAID levels and their user visible strings."""
    from django.utils.translation import gettext_lazy as _

    return {
        'raid0': (_('RAID 0'), _('devices combined without redundancy')),
        'raid1':
            (_('RAID 1'), _('devices are redundant copies of each other')),
        'raid4': (_('RAID 4'), _('tolerates one device failure')),
        'raid5': (_('RAID 5'), _('tolerates one device failure')),
        'raid6': (_('RAID 6'), _('tolerates two device failures')),
        'raid10': (_('RAID 10'),
                   _('combination of devices that are redundant copies')),
    }


class MDRaid(Proxy):
    """Abstraction for Udisks2 MDRaid."""
    interface = _INTERFACES['MDRaid']
    properties = {
        'active_devices': ('a(oiasta{sv})', 'ActiveDevices'),
        'degraded': ('u', 'Degraded'),
        'level': ('s', 'Level'),
        'name': ('s', 'Name'),
        'num_devices': ('u', 'NumDevices'),
        'running': ('b', 'Running'),
        'size': ('t', 'Size'),
        'sync_action': ('s', 'SyncAction'),
        'sync_completed': ('d', 'SyncCompleted'),
        'sync_rate': ('t', 'SyncRate'),
        'sync_remaining_time': ('t', 'SyncRemainingTime'),
        'uuid': ('s', 'UUID'),
    }
    methods = {
        'add_device': ('(oa{sv})', 'AddDevice'),
        'delete': ('(a{sv})', 'Delete'),
        'remove_device': ('(oa{sv})', 'RemoveDevice'),
    }

    block_device: BlockDevice | None = None

    @property
    def simple_name(self):
        """Return a name of the RAID device without the hostname part."""
        return self.name.rpartition(':')[2]

    @property
    def active_devices(self):
        """Return active devices in a structure format"""
        devices = self.__getattr__('active_devices')
        return sorted([
            ActiveDevice(BlockDevice(device[0]), *device[1:])
            for device in devices
        ], key=lambda item: item.slot)
        return devices

    @property
    def level_verbose(self):
        """Return the RAID level as a verbose user visible string."""
        from django.utils.translation import gettext_lazy as _

        unknown = (_('Unknown'), _('Unknown'))
        return raid_get_levels().get(self.level, unknown)[0]

    @property
    def level_description(self):
        """Return the description of RAID level as user visible string."""
        from django.utils.translation import gettext_lazy as _

        unknown = (_('Unknown'), _('Unknown'))
        return raid_get_levels().get(self.level, unknown)[1]

    @property
    def sync_percentage(self) -> int:
        """Return the sync process in percentage value."""
        return int(self.sync_completed * 100)

    def sync_remaining_time_verbose(self) -> str:
        """Return time remaining in verbose format."""
        return utils.format_duration(seconds=int(self.sync_remaining_time /
                                                 1_000_000))

    def __str__(self):
        """Return a string representation of the object."""
        block = (f'block device - {self.block_device.device}'
                 if self.block_device else '(not started)')
        members = 'members - ' + ', '.join(
            (f'device={device.block.device}:slot={device.slot}:'
             f'state={device.state[0]}' for device in self.active_devices))
        return f'MD Raid: {self.name} - {block} - {members}'

    @staticmethod
    def _get_empty_spaces(block: BlockDevice) -> list[RaidAddableDevice]:
        """Return the list of empty spaces in a partition table."""
        partition_table = PartitionTable(block.object_path)
        free_spaces: list[RaidAddableDevice] = []

        def _add(start, end):
            if end - start < 100 * 1024 * 1024:
                # 100 MiB minimum. The size limit avoids tiny free spaces left
                # between partitions due to alignment to 1MiB boundaries (to
                # improve performance). It also avoids spaces that are
                # impractically small to create filesystem inside. Btrfs seems
                # to need around 100 MiB at least.
                return

            free_space = RaidAddableDevice(is_free_space=True,
                                           block_device=block, offset=start,
                                           size=end - start)
            free_spaces.append(free_space)

        partitions = sorted(partition_table.partitions,
                            key=lambda partition: partition.offset)
        last_end = 0
        for index, partition in enumerate(partitions):
            # Free space before the current partition
            _add(last_end, partition.offset)

            last_end = partition.offset + partition.size

        # Free space at the end
        _add(last_end, block.size)

        return free_spaces

    @staticmethod
    def get_addable_devices() -> list[RaidAddableDevice]:
        """Return the list of devices that may be added to this array."""
        addable_devices = []

        objects = _get_objects()
        for object_, interface_and_properties in objects.items():
            if _INTERFACES['Block'] not in interface_and_properties:
                continue

            block = BlockDevice(object_)

            # Asked to be ignored
            if block.hint_ignore:
                logger.debug('Device %s has ignore hint',
                             block.preferred_device)
                continue

            # Zero sized
            if block.size == 0:
                logger.debug('Device %s is zero sized', block.preferred_device)
                continue

            # Disk array or a member of it
            if block.md_raid != '/' or block.md_raid_member != '/':
                logger.debug('Device %s is part of RAID',
                             block.preferred_device)
                continue

            # Partition inside a disk array
            if _INTERFACES['Partition'] in interface_and_properties:
                partition = Partition(block.object_path)
                table_block = BlockDevice(partition.table)
                if table_block.md_raid != '/':
                    logger.debug('Device %s is a partition in RAID',
                                 block.preferred_device)
                    continue

            # Active swapspace
            if _INTERFACES['Swapspace'] in interface_and_properties:
                swap = Swapspace(block.object_path)
                if swap.active:
                    logger.debug('Device %s is an active swap',
                                 block.preferred_device)
                    continue

            # Part of LVM
            if (block.id_usage == 'raid' and block.id_type == 'LVM2_member'):
                logger.debug('Device %s is an LVM2 member',
                             block.preferred_device)
                continue

            if (_INTERFACES['PhysicalVolume'] in interface_and_properties
                    or _INTERFACES['VolumeGroup'] in interface_and_properties
                    or _INTERFACES['LogicalVolume']
                    in interface_and_properties):
                logger.debug('Device %s is an LVM2 member',
                             block.preferred_device)
                continue

            # Encrypted device
            if _INTERFACES['Encrypted'] in interface_and_properties:
                logger.debug('Device %s is an encrypted drive',
                             block.preferred_device)
                continue

            # Extended partition
            if _INTERFACES['Partition'] in interface_and_properties:
                partition = Partition(block.object_path)
                if partition.is_container:
                    logger.debug('Device %s is an extended partition',
                                 block.preferred_device)
                    continue

            # Mounted filesystem
            if _INTERFACES['Filesystem'] in interface_and_properties:
                filesystem = Filesystem(block.object_path)
                if filesystem.mount_points:
                    logger.debug('Device %s is a mounted filesystem',
                                 block.preferred_device)
                    continue

            if _INTERFACES['PartitionTable'] not in interface_and_properties:
                addable_devices.append(RaidAddableDevice(block_device=block))
            else:
                # Partition table
                free_spaces = MDRaid._get_empty_spaces(block)
                addable_devices.extend(free_spaces)
                if not free_spaces:
                    logger.debug('Device %s has a full partition table',
                                 block.preferred_device)
                    continue

        return addable_devices


class PhysicalVolume(Proxy):
    """Abstraction for UDisks2 PhysicalVolume of LVM."""
    interface = _INTERFACES['PhysicalVolume']
    properties = {}


class VolumeGroup(Proxy):
    """Abstraction for UDisks2 VolumeGroup of LVM."""
    interface = _INTERFACES['VolumeGroup']
    properties = {}


class LogicalVolume(Proxy):
    """Abstraction for UDisks2 LogicalVolume of LVM."""
    interface = _INTERFACES['LogicalVolume']
    properties = {}


def raid_create(devices_to_add: list[str], level: str, name: str) -> MDRaid:
    """Create a new RAID device and return a corresponding MDRaid object.

    chunk_size is set to 0. It has to be zero for RAID1. For other levels, if
    the chunk_size is zero --chunk option is not passed to mdadm by
    libblockdev. mdadm's default of 512KiB will be used.

    'version' is not set. Udisks2 will send NULL value to libblockdev's
    bd_md_create(). This in turn skips setting --metadata argument to mdadm.
    mdadm's default of '1.2' will be used.

    'bitmap' is set. Udisks will send NULL value to libblockdev's
    bd_md_create(). This in turn skips setting the --bitmap argument to mdadm.
    mdadm's (>4.4) default of 'none' applies and bitmap is created and used.
    This results in higher resync times but improves random write performance.
    It is possible to enable bitmap later.
    """
    manager = Manager(_OBJECTS['Manager'])
    new_object_path = manager.mdraid_create(devices_to_add, level, name, 0, {})
    raid_device = MDRaid(new_object_path)
    if not raid_device.running:
        # Newly created arrays are usually running
        return raid_device

    # Create a partition table
    raid_devices = get_raid_devices()
    block_device = raid_devices[new_object_path].block_device
    if not block_device:
        return raid_device

    block_device.format('gpt', {})
    partition_table = PartitionTable(block_device.object_path)

    # Create a partition and format it with BTRFS filesystem
    partition_table.create_partition_and_format(
        0, 0, '', name, {
            'partition-uuid':
                glib.Variant('s', '0fc63daf-8483-4772-8e79-3d69d8477de4')
        }, 'btrfs', {'label': glib.Variant('s', name)})

    return raid_device


def raid_has_duplicate_drives(devices_to_add: list[RaidAddableDevice]) -> bool:
    """Return whether there are any devices that belong to the same drive."""
    drives: set[str] = set()

    for device_to_add in devices_to_add:
        drive = device_to_add.block_device.drive
        if not drive:
            continue

        if drive.object_path in drives:
            return True

        drives.add(drive.object_path)

    return False


def _is_removable(object_path):
    """Return True if the device is not part of fstab or crypttab."""
    block = BlockDevice(object_path)
    for type_, _details in block.configuration:
        if type_ in ('fstab', 'crypttab'):
            return False

    return True


def get_raid_devices() -> dict[str, MDRaid]:
    """List all the RAID devices and their details."""
    devices = {}

    objects = _get_objects()
    for object_, interface_and_properties in objects.items():
        if _INTERFACES['MDRaid'] not in interface_and_properties:
            continue

        mdraid = MDRaid(object_)
        devices[object_] = mdraid

    for object_, interface_and_properties in objects.items():
        if _INTERFACES['Block'] not in interface_and_properties:
            continue

        block = BlockDevice(object_)
        if block.md_raid != '/' and block.md_raid in devices:
            devices[block.md_raid].block_device = block

    return devices


def get_disks():
    """List devices that can be ejected."""
    devices = []

    objects = _get_objects()
    for object_, interface_and_properties in objects.items():
        if _INTERFACES['Block'] not in interface_and_properties:
            continue

        block = BlockDevice(object_)
        if block.id_usage != 'filesystem':
            continue

        device = {
            'device': block.device,
            'label': block.id_label,
            'size': block.size,
            'filesystem_type': block.id_type,
            'is_removable': _is_removable(object_),
            'mount_points': [],
        }
        try:
            file_system = Filesystem(object_)
            device['mount_points'] = file_system.mount_points or []
        except Exception:
            continue

        devices.append(device)

    return devices


def _mount(object_path):
    """Start the mount operation on an block device.

    Runs in a separate thread from glib due to blocking operations.

    """
    filesystem = Filesystem(object_path)
    block_device = BlockDevice(object_path)
    if filesystem.mount_points:
        logger.info('Ignoring auto-mount on already mounted device: %s %s',
                    block_device.id, block_device.preferred_device)
        return

    logger.info('Auto-mounting device: %s %s', block_device.id,
                block_device.preferred_device)
    try:
        privileged.mount(block_device.preferred_device, _log_error=False)
    except Exception as exception:
        stderr = getattr(exception, 'stderr', b'').decode()
        if 'GDBus.Error' not in stderr:
            raise

        if _ERRORS['AlreadyMounted'] in stderr:
            logger.warning('Device is already mounted: %s %s', block_device.id,
                           block_device.preferred_device)
        elif _ERRORS['Failed'] in stderr:
            logger.warning('Mount operation failed: %s %s: %s',
                           block_device.id, block_device.preferred_device,
                           exception)
        else:
            raise


def _on_job_created(object_path, interfaces_created):
    """Called when a job is created.

    Runs in glib thread. No blocking operations.

    """
    job = interfaces_created[_INTERFACES['Job']]
    if job['Operation'] == 'filesystem-mount':
        logger.info('Mounting operation started on disk: %s',
                    ', '.join(job['Objects']))
        _jobs[object_path] = job


def _on_job_removed(object_path):
    """Called when a job is completed.

    Runs in glib thread. No blocking operations.

    """
    if object_path in _jobs:
        logger.info('Mounting operation completed on disk: %s',
                    ', '.join(_jobs[object_path]['Objects']))


def _on_filesystem_added(object_path, _interfaces):
    """Called when a filesystem is added.

    Runs in glib thread. No blocking operations.

    """
    threading.Thread(target=_consider_for_mounting, args=[object_path]).start()


def _is_loop_device(object_path):
    """Return if the block device is a loop device backed by a file."""
    loop = Loop(object_path)
    if loop.backing_file:
        return True

    partition_table = Partition(object_path).table
    if partition_table:
        return _is_loop_device(partition_table)

    return False


def _consider_for_mounting(object_path):
    """Check if the block device needs mounting and mount it."""
    block_device = BlockDevice(object_path)

    # Ignore non-block devices.
    if not block_device.device:
        logger.info('Ignoring non-block device, not auto-mounting %s',
                    object_path)
        return

    logger.info('New filesystem found: %s %s', block_device.id,
                block_device.preferred_device)

    # Ignore devices that are hinted by udev to ignore.
    if block_device.hint_ignore:
        logger.info(
            'Ignoring auto-mount of device due to udev ignore hint: %s %s',
            block_device.id, block_device.preferred_device)
        return

    # Ignore docker devices.
    for symlink in block_device.symlinks:
        if symlink.startswith('/dev/mapper/docker-') or \
           symlink.startswith('/dev/disk/by-id/dm-name-docker-'):
            logger.info('Ignoring auto-mount of docker device: %s %s',
                        block_device.id, block_device.preferred_device)
            return

    # Ignore loopback devices except in development mode.
    if _is_loop_device(object_path) and not cfg.develop:
        logger.info('Ignoring loop device in production mode: %s %s',
                    block_device.id, block_device.preferred_device)
        return

    _mount(object_path)


def _on_interfaces_added(_connection, _sender_name, _object_path,
                         _interface_name, _signal_name, parameters, _user_data,
                         _unknown):
    """Called when objects/interfaces have been added.

    Runs in glib thread. No blocking operations.

    """
    object_path, interfaces = parameters
    if object_path.startswith(_OBJECTS['jobs']):
        _on_job_created(object_path, interfaces)

    if _INTERFACES['Filesystem'] in interfaces:
        _on_filesystem_added(object_path, interfaces)

    if _INTERFACES['Drive'] in interfaces:
        thread = threading.Thread(target=_check_raid_creation)
        thread.start()


def _on_interfaces_removed(_connection, _sender_name, _object_path,
                           _interface_name, _signal_name, parameters,
                           _user_data, _unknown):
    """Called when objects/interfaces have been removed.

    Runs in glib thread. No blocking operations.

    """
    object_path, _interfaces = parameters
    if object_path.startswith(_OBJECTS['jobs']):
        _on_job_removed(object_path)


def _on_properties_changed(_connection, _sender_name, object_path,
                           _interface_name, _signal_name, parameters,
                           _user_data, _unknown):
    """Called when properties change on matching objects.

    Runs in glib thread. No blocking operations.

    """
    interface_changed, properties_changed, _properties_invalided = parameters
    if (interface_changed == _INTERFACES['Ata']
            and 'SmartFailing' in properties_changed):
        drive = Drive(object_path)
        thread = threading.Thread(
            target=_report_failing_drive,
            args=[drive.id, properties_changed['SmartFailing']])
        thread.start()

    if (interface_changed == _INTERFACES['MDRaid']
            and 'Degraded' in properties_changed):
        raid_device = MDRaid(object_path)
        thread = threading.Thread(
            target=_report_degraded_raid,
            args=[raid_device, properties_changed['Degraded']])
        thread.start()


def _report_failing_drive(id_, is_failing):
    """Show or withdraw notification about failing drive."""
    if is_failing:
        logger.info('Drive %s is failing', id_)
    else:
        logger.info('Drive %s appears healthy', id_)

    from . import report_failing_drive
    report_failing_drive(id_, is_failing)


def _report_degraded_raid(raid_device: MDRaid, degraded: int):
    """Show or withdraw notification about failing RAID device."""
    if degraded:
        logger.warning(
            'Disk array %s (%s members, %s) has %s degraded members.',
            raid_device.simple_name, raid_device.num_devices,
            raid_device.level_verbose, degraded)
    else:
        logger.info('Disk array %s (%s members, %s) is healthy.',
                    raid_device.simple_name, raid_device.num_devices,
                    raid_device.level_verbose)

    from . import report_degraded_raid
    report_degraded_raid(raid_device, degraded)


def _report_raid_creation(drives: dict[str, Drive]):
    """."""
    logger.info('Reporting capacity for creating disk arrays - %s',
                [drive.easy_id for drive in drives.values()])

    from . import report_raid_creation
    report_raid_creation(drives)


def _connect():
    """Connect to all necessary signals from UDisks2."""
    udisks = _get_dbus_proxy(_OBJECTS['UDisks2'], _INTERFACES['UDisks2'])
    connection = udisks.get_connection()

    connection.signal_subscribe(None, _INTERFACES['ObjectManager'],
                                'InterfacesAdded', _OBJECTS['UDisks2'], None,
                                gio.DBusSignalFlags.NONE, _on_interfaces_added,
                                None, None)
    connection.signal_subscribe(None, _INTERFACES['ObjectManager'],
                                'InterfacesRemoved', _OBJECTS['UDisks2'], None,
                                gio.DBusSignalFlags.NONE,
                                _on_interfaces_removed, None, None)
    connection.signal_subscribe(udisks.get_name(), _INTERFACES['Properties'],
                                'PropertiesChanged', None, None,
                                gio.DBusSignalFlags.NONE,
                                _on_properties_changed, None, None)


def _check_failing_drives():
    """Check if any of the drives are failing and report."""
    objects = _get_objects()
    for _, interface_and_properties in objects.items():
        if _INTERFACES['Drive'] in interface_and_properties and \
           _INTERFACES['Ata'] in interface_and_properties:
            _report_failing_drive(
                interface_and_properties[_INTERFACES['Drive']]['Id'],
                interface_and_properties[_INTERFACES['Ata']]['SmartFailing'])


def _check_degraded_raid() -> None:
    """Check if any of the RAID drives have degraded members."""
    raid_devices = get_raid_devices()
    for device in raid_devices.values():
        _report_degraded_raid(device, device.degraded)


def _check_raid_creation() -> None:
    """Check if any RAID arrays can be created."""
    addable_devices = MDRaid.get_addable_devices()
    drives = {}
    for addable_device in addable_devices:
        drive = addable_device.block_device.drive
        if drive:
            drives[drive.object_path] = drive

    objects = _get_objects()
    for object_, interface_and_properties in objects.items():
        if _INTERFACES['Filesystem'] not in interface_and_properties:
            continue

        filesystem = Filesystem(object_)
        if '/' in filesystem.mount_points:
            root_drive = BlockDevice(object_).drive
            if root_drive:
                drives.pop(root_drive.object_path, None)

    _report_raid_creation(drives)


def _mount_initial_devices():
    """Check if any of the block devices need mounting."""
    manager = _get_dbus_proxy(_OBJECTS['UDisks2'],
                              _INTERFACES['ObjectManager'])
    objects = manager.GetManagedObjects()
    for object_, interface_and_properties in objects.items():
        if _INTERFACES['Filesystem'] in interface_and_properties:
            _consider_for_mounting(object_)


def init(_data):
    """Subscribe to signals from UDisks2 and check for failing drives.

    Runs in a separate thread from glib thread due to blocking operations.

    """
    _connect()
    _check_failing_drives()
    _check_degraded_raid()
    _check_raid_creation()
    _mount_initial_devices()
