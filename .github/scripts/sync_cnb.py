"""将 GitHub Release 的原包同步到 CNB，并验证插件市场使用的公开下载地址。"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPO = 'Cora093/zzz-bagel-plugin'
MIRROR = 'cora093/zzz-bagel-plugin-mirror'
RELEASES = f'https://api.cnb.cool/{MIRROR}/-/releases'
PUBLIC = f'https://cnb.cool/{MIRROR}/-/releases/download'
ASSET = 'bagel.zip'
RETRIES = 3


def github_asset(tag: str) -> tuple[bytes, str, bool]:
    command = ['gh', 'release']
    args = [tag, '--repo', REPO]
    metadata = json.loads(
        subprocess.check_output(
            [
                *command,
                'view',
                *args,
                '--json',
                'assets,isDraft,isPrerelease',
            ]
        )
    )
    if metadata['isDraft']:
        raise ValueError('不能同步 GitHub 草稿版本')
    assets = [item for item in metadata['assets'] if item['name'] == ASSET]
    if len(assets) != 1:
        raise ValueError(f'GitHub Release 缺少唯一的 {ASSET}')
    data = subprocess.check_output(
        [
            *command,
            'download',
            *args,
            '--pattern',
            ASSET,
            '--output',
            '-',
        ]
    )
    digest = hashlib.sha256(data).hexdigest()
    if not data or assets[0].get('digest') != f'sha256:{digest}':
        raise ValueError('GitHub 原包 SHA256 缺失或不匹配')
    return data, digest, metadata['isPrerelease']


def cnb(url: str, payload: dict | None = None) -> dict:
    request = Request(url, headers={'Accept': 'application/json'})
    request.add_unredirected_header(
        'Authorization', 'Bearer ' + os.environ['CNB_TOKEN']
    )
    if payload is not None:
        request.add_header('Content-Type', 'application/json')
        request.data = json.dumps(payload).encode()
    with urlopen(request, timeout=30) as response:
        return json.loads(response.read() or b'{}')


def get_or_create_release(tag: str, prerelease: bool) -> dict:
    try:
        release = cnb(f'{RELEASES}/tags/{tag}')
    except HTTPError as error:
        if error.code != 404:
            raise
        release = cnb(
            RELEASES,
            {
                'tag_name': tag,
                'target_commitish': 'main',
                'name': tag,
                'body': f'https://github.com/{REPO}/releases/tag/{tag}',
                'prerelease': prerelease,
                'make_latest': 'false',
            },
        )
    if release['tag_name'] != tag or release.get('draft'):
        raise ValueError('CNB 版本标签不匹配或仍是草稿')
    return release


def upload(release_id: str, data: bytes) -> None:
    base = f'{RELEASES}/{release_id}'
    urls = cnb(
        f'{base}/asset-upload-url',
        {
            'asset_name': ASSET,
            'size': len(data),
            'overwrite': False,
            'ttl': 0,
        },
    )
    if not urls['verify_url'].startswith(f'{base}/asset-upload-confirmation/'):
        raise ValueError('CNB 上传确认地址异常')
    if not urls['upload_url'].startswith('https://'):
        raise ValueError('CNB 上传地址必须使用 HTTPS')
    request = Request(
        urls['upload_url'],
        data=data,
        method='PUT',
        headers={'Content-Type': 'application/zip'},
    )
    with urlopen(request, timeout=90) as response:
        response.read()
    cnb(urls['verify_url'], {})


def sync(tag: str) -> None:
    data, digest, prerelease = github_asset(tag)
    release = get_or_create_release(tag, prerelease)
    assets = [item for item in release.get('assets') or [] if item['name'] == ASSET]
    if len(assets) > 1:
        raise ValueError('CNB 存在多个同名附件，停止同步')
    if assets:
        asset = assets[0]
        if asset.get('hash_algo') == 'sha256' and asset.get('hash_value') != digest:
            raise ValueError('CNB 同名附件 SHA256 冲突，拒绝覆盖')
        print('CNB 已有同名附件，跳过上传')
    else:
        upload(release['id'], data)
        print('CNB 上传完成')
    url = f'{PUBLIC}/{tag}/{ASSET}'
    with urlopen(url, timeout=90) as response:
        actual = hashlib.sha256(response.read()).hexdigest()
    if actual != digest:
        raise ValueError(f'CNB 公开下载 SHA256 不匹配，期望 {digest}，实际 {actual}')
    print(f'{url} 校验通过，{len(data)} 字节，SHA256 {digest}')


def run(tag: str) -> None:
    if not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?', tag):
        raise ValueError('请指定版本标签，例如 v1.2.0')
    if not os.environ.get('CNB_TOKEN'):
        raise ValueError('缺少 CNB_TOKEN')
    for attempt in range(RETRIES + 1):
        try:
            sync(tag)
            return
        except HTTPError as error:
            reason = f'CNB HTTP {error.code}'
            if error.code not in (404, 408, 409, 429) and error.code < 500:
                raise ValueError(reason) from None
        except (OSError, HTTPException, subprocess.CalledProcessError) as error:
            reason = type(error).__name__
        if attempt == RETRIES:
            raise ValueError(f'{reason}，已重试 {RETRIES} 次')
        print(f'{reason}，准备第 {attempt + 1} 次重试', file=sys.stderr)
        time.sleep(2 ** (attempt + 1))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag')
    try:
        run(parser.parse_args().tag)
    except ValueError as error:
        sys.exit(str(error))
