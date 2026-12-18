"""验证 CNB 发布、重试和冲突保护，全程不访问真实仓库。"""

import hashlib
import importlib.util
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, call
from urllib.error import HTTPError

import pytest

TAG = 'v1.2.0'
DATA = b'unchanged zip bytes'
DIGEST = hashlib.sha256(DATA).hexdigest()
ASSET = {'name': 'bagel.zip', 'hash_algo': 'sha256', 'hash_value': DIGEST}


@pytest.fixture
def mirror(monkeypatch):
    path = Path(__file__).resolve().parents[1] / '.github/scripts/sync_cnb.py'
    spec = importlib.util.spec_from_file_location('sync_cnb', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv('CNB_TOKEN', 'test-only')
    metadata = {
        'assets': [{'name': 'bagel.zip', 'digest': f'sha256:{DIGEST}'}],
        'isDraft': False,
        'isPrerelease': False,
    }
    monkeypatch.setattr(
        module.subprocess,
        'check_output',
        Mock(
            side_effect=lambda args: json.dumps(metadata) if 'view' in args else DATA,
        ),
    )
    monkeypatch.setattr(module.time, 'sleep', Mock())
    module.urlopen = Mock()
    return module


def response(**values):
    return BytesIO(json.dumps(values).encode())


def http_error(status):
    return HTTPError('https://api.cnb.cool', status, 'test', {}, None)


def test_create_upload_and_verify(mirror):
    base = f'{mirror.RELEASES}/42'
    verify = f'{base}/asset-upload-confirmation/ticket/bagel.zip'
    signed = 'https://asset.cnb.cool/upload'
    mirror.urlopen.side_effect = [
        http_error(404),
        response(tag_name=TAG, id='42', assets=None),
        response(upload_url=signed, verify_url=verify),
        BytesIO(),
        BytesIO(),
        BytesIO(DATA),
    ]
    mirror.run(TAG)
    lookup, create, prepare, upload, confirm, public = [
        item.args[0] for item in mirror.urlopen.call_args_list
    ]
    assert lookup.full_url == f'{mirror.RELEASES}/tags/{TAG}'
    assert create.full_url == mirror.RELEASES
    assert json.loads(create.data)['tag_name'] == TAG
    assert json.loads(create.data)['target_commitish'] == 'main'
    assert prepare.full_url == f'{base}/asset-upload-url'
    assert json.loads(prepare.data) == {
        'asset_name': 'bagel.zip',
        'size': len(DATA),
        'overwrite': False,
        'ttl': 0,
    }
    assert (upload.full_url, upload.get_method(), upload.data) == (signed, 'PUT', DATA)
    assert not upload.has_header('Authorization')
    assert confirm.full_url == verify and confirm.get_method() == 'POST'
    assert confirm.get_header('Authorization') == 'Bearer test-only'
    assert public == f'{mirror.PUBLIC}/{TAG}/bagel.zip'


def test_retry_after_timeout_rechecks_existing_asset(mirror):
    mirror.urlopen.side_effect = [
        response(tag_name=TAG, id='42', assets=[]),
        response(
            upload_url='https://asset.cnb.cool/upload',
            verify_url=f'{mirror.RELEASES}/42/asset-upload-confirmation/upload/bagel.zip',
        ),
        BytesIO(),
        TimeoutError(),
        response(tag_name=TAG, assets=[ASSET]),
        BytesIO(DATA),
    ]
    mirror.run(TAG)
    mirror.time.sleep.assert_called_once_with(2)
    assert mirror.urlopen.call_count == 6


@pytest.mark.parametrize('conflict', [True, False])
def test_no_overwrite_or_retry_on_hash_mismatch(mirror, conflict):
    asset = dict(ASSET, hash_value='different') if conflict else ASSET
    mirror.urlopen.side_effect = [
        response(tag_name=TAG, assets=[asset]),
        BytesIO(b'bad download'),
    ]
    with pytest.raises(ValueError, match='SHA256'):
        mirror.run(TAG)
    assert mirror.urlopen.call_count == (1 if conflict else 2)
    mirror.time.sleep.assert_not_called()


def test_bad_github_package_never_touches_cnb(mirror):
    mirror.subprocess.check_output.side_effect = [
        json.dumps(
            {
                'assets': [{'name': 'bagel.zip', 'digest': 'invalid'}],
                'isDraft': False,
                'isPrerelease': False,
            }
        ),
        DATA,
    ]
    with pytest.raises(ValueError, match='GitHub 原包'):
        mirror.run(TAG)
    mirror.urlopen.assert_not_called()


def test_bounded_retries(mirror):
    mirror.urlopen.side_effect = http_error(503)
    with pytest.raises(ValueError, match='503'):
        mirror.run(TAG)
    assert mirror.time.sleep.call_args_list == [call(2), call(4), call(8)]
    assert mirror.urlopen.call_count == 4


def test_untrusted_confirmation_url(mirror):
    mirror.urlopen.side_effect = [
        response(tag_name=TAG, id='42', assets=[]),
        response(
            upload_url='https://asset.cnb.cool/upload',
            verify_url='https://example.com/confirm',
        ),
    ]
    with pytest.raises(ValueError, match='确认地址'):
        mirror.run(TAG)
    assert mirror.urlopen.call_count == 2
