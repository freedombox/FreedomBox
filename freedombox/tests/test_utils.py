# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Test module for utilities.
"""

import tempfile
from unittest.mock import MagicMock, Mock

import pytest
import ruamel.yaml
from django.test.client import RequestFactory
from ruamel.yaml.compat import StringIO

from freedombox.utils import (SafeFormatter, YAMLFile, format_bytes,
                              format_bytes_si, format_duration, format_speed,
                              is_user_admin, is_valid_user_name)


def test_is_valid_user_name():
    """Test valid user names in Debian."""
    f = is_valid_user_name
    assert not f('this_user_name_is_too_long_to_be_valid')
    assert not f('-invalid')
    assert not f('not\tvalid')
    assert not f('not\nvalid')
    assert not f('not valid')
    assert not f('not:valid')
    assert not f('not/valid')
    assert not f('not\\valid')
    assert f('€.;#@|')


class TestIsAdminUser:
    """Test class for is_user_admin utility."""

    @staticmethod
    @pytest.fixture(name='web_request')
    def fixture_web_request():
        """Setup each test case before execution."""
        web_request = RequestFactory().get('/freedombox/mockapp')
        web_request.user = Mock()
        web_request.session = MagicMock()
        return web_request

    @staticmethod
    def test_is_false_for_anonymous_user(web_request):
        """Test anonymous user is reported as non-admin."""
        web_request.user = Mock()
        web_request.user.is_authenticated = False
        assert not is_user_admin(web_request)
        assert not is_user_admin(web_request, cached=True)

    @staticmethod
    def test_values_for_authenticated_users(web_request):
        """Test correct return values for authenticated users."""
        web_request.user.groups.filter().exists = Mock(return_value=False)
        assert not is_user_admin(web_request)
        web_request.user.groups.filter().exists = Mock(return_value=True)
        assert is_user_admin(web_request)

    @staticmethod
    def test_caching_of_values(web_request):
        """Test that caching of values for authenticate users."""
        session_mock = MagicMock()
        session_dict = {}
        session_mock.__setitem__.side_effect = session_dict.__setitem__
        session_mock.__getitem__.side_effect = session_dict.__getitem__
        session_mock.__contains__.side_effect = session_dict.__contains__
        web_request.session = session_mock

        mock = Mock(return_value=False)
        web_request.user.groups.filter().exists = mock
        assert not is_user_admin(web_request)
        mock.assert_called_once_with()
        session_mock.__setitem__.assert_called_once_with(
            'cache_user_is_admin', False)

        mock = Mock(return_value=False)
        web_request.user.groups.filter().exists = mock
        assert not is_user_admin(web_request, cached=True)
        mock.assert_not_called()
        session_mock.__getitem__.assert_called_once_with('cache_user_is_admin')

        mock = Mock(return_value=False)
        web_request.user.groups.filter().exists = mock
        assert not is_user_admin(web_request, cached=False)
        mock.assert_called_once_with()
        session_mock.__getitem__.assert_called_once_with('cache_user_is_admin')


class TestYAMLFileUtil:
    """Check updating YAML files"""

    kv_pair = {'key': 'value'}

    yaml = ruamel.yaml.YAML()
    yaml.preserve_quotes = True  # type: ignore [assignment]

    def test_update_empty_yaml_file(self):
        """
        Update an empty YAML file with content.
        """
        test_file = tempfile.NamedTemporaryFile()
        conf = {'property1': self.kv_pair}

        with YAMLFile(test_file.name) as file_conf:
            for key in conf:
                file_conf[key] = conf[key]

        with open(test_file.name, 'r', encoding='utf-8') as retrieved_conf:
            buffer = StringIO()
            self.yaml.dump(conf, buffer)
            assert retrieved_conf.read() == buffer.getvalue()

    def test_update_non_empty_yaml_file(self):
        """
        Update a non-empty YAML file with modifications
        """
        test_file = tempfile.NamedTemporaryFile()

        with open(test_file.name, 'w', encoding='utf-8') as conf_file:
            self.yaml.dump({'property1': self.kv_pair}, conf_file)

        with YAMLFile(test_file.name) as file_conf:
            file_conf['property2'] = self.kv_pair

        with open(test_file.name, 'r', encoding='utf-8') as retrieved_conf:
            file_conf = self.yaml.load(retrieved_conf)
            assert file_conf == {
                'property1': self.kv_pair,
                'property2': self.kv_pair
            }

    @staticmethod
    def test_context_exception():
        """Test that exception during update does not update file."""
        test_file = tempfile.NamedTemporaryFile()
        with pytest.raises(ValueError):
            with YAMLFile(test_file.name) as yaml_file:
                yaml_file['property1'] = 'value1'
                raise ValueError('Test')

        assert open(test_file.name, 'r', encoding='utf-8').read() == ''


@pytest.mark.parametrize('input_, output', (
    (('', [], {}), ''),
    (('{} {}', [10, 20], {}), '10 20'),
    (('{1} {0} {key1}', [10, 20], {
        'key1': 'value1'
    }), '20 10 value1'),
    (('{2} {1} {key1}', [10, 20], {}), '?2? 20 ?key1?'),
    (('{a[2]}', [], {
        'a': [1, 2, 3]
    }), '3'),
    (('{a[b]}', [], {
        'a': []
    }), '?a[b]?'),
    (('{a["b"]}', [], {}), '?a["b"]?'),
    (('{a.b}', [], {}), '?a.b?'),
))
def test_safe_string_formatter(input_, output):
    """Test the safe string formatter."""
    formatter = SafeFormatter()
    assert output == formatter.vformat(*input_)


@pytest.mark.parametrize('input_, output', (
    (0, '0'),
    (256, '256 bytes'),
    (1023, '1023 bytes'),
    (1024, '1.0 KiB'),
    (1124, '1.1 KiB'),
    (1124 * 3, '3.3 KiB'),
    (1024**2 - 100, '1023.9 KiB'),
    (1024**2 - 1, '1024.0 KiB'),
    (1024**2, '1.0 MiB'),
    (1024**3 - 1, '1024.0 MiB'),
    (1024**3, '1.0 GiB'),
    (1024**4 - 1, '1024.0 GiB'),
    (1024**4, '1.0 TiB'),
    (1024**5, '1024.0 TiB'),
))
def test_format_bytes(input_, output):
    """Test formatting bytes into human readable units (IEC)."""
    assert output == format_bytes(input_)


@pytest.mark.parametrize('input_, output', (
    (0, '0'),
    (256, '256 bytes'),
    (999, '999 bytes'),
    (1000, '1.0 KB'),
    (1100, '1.1 KB'),
    (1100 * 3, '3.3 KB'),
    (1000**2 - 100, '999.9 KB'),
    (1000**2 - 1, '1000.0 KB'),
    (1000**2, '1.0 MB'),
    (1000**3 - 1, '1000.0 MB'),
    (1000**3, '1.0 GB'),
    (1000**4 - 1, '1000.0 GB'),
    (1000**4, '1.0 TB'),
    (1000**5, '1000.0 TB'),
))
def test_format_bytes_si(input_, output):
    """Test formatting bytes into human readable units (SI)."""
    assert output == format_bytes_si(input_)


@pytest.mark.parametrize('input_, output', (
    (0, 'stalled'),
    (10, '10 bytes/s'),
    (1023, '1023 bytes/s'),
    (1024, '1.0 KiB/s'),
    (1124, '1.1 KiB/s'),
    (1024**2 - 1, '1024.0 KiB/s'),
    (1024**2, '1.0 MiB/s'),
    (1024**3 - 1, '1024.0 MiB/s'),
    (1024**3, '1.0 GiB/s'),
    (1024**4 - 1, '1024.0 GiB/s'),
    (1024**4, '1.0 TiB/s'),
))
def test_format_speed(input_, output):
    """Test formatting bytes/s into human readable disk op. speed (KiB/s)."""
    assert output == format_speed(input_)


@pytest.mark.parametrize('input_, output', (
    (0, '0 sec'),
    (10, '10 sec'),
    (59, '59 sec'),
    (60, '1 min 0 sec'),
    (66, '1 min 6 sec'),
    (60 * 60 - 1, '59 min 59 sec'),
    (60 * 60, '1 hr 0 min'),
    (60 * 60 + 60, '1 hr 1 min'),
    (60 * 60 + 61, '1 hr 1 min'),
    (2 * 60 * 60 + 61, '2 hr 1 min'),
    (24 * 60 * 60, '1 days 0 hr'),
    (25 * 60 * 60, '1 days 1 hr'),
    (25 * 60 * 60 + 10, '1 days 1 hr'),
    (49 * 60 * 60, '2 days 1 hr'),
))
def test_format_duration(input_, output):
    """Test formatting human readable duration from seconds."""
    assert output == format_duration(input_)
