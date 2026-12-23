#!/usr/bin/env python3
"""R2 snapshot transport. The manifest is the single atomic publication point."""
import hashlib
import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANIFEST = 'manifest.json'
FILES = ('athletes.json', 'config.json', 'refresh-state.json')
KEY_RE = re.compile(r'rosters/[a-f0-9]{64}\.json\Z')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode()


def configured_url():
    value = read_json(ROOT / 'live-data.json')['url'].strip()
    if value and not re.fullmatch(r'https://[a-zA-Z0-9.-]+(?::[0-9]+)?/?', value):
        raise ValueError('live-data.json url must be a bare HTTPS Worker origin')
    return value.rstrip('/')


def connection():
    import boto3
    from botocore.config import Config
    names = ('R2_ACCOUNT_ID', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_BUCKET')
    if any(not os.environ.get(n) for n in names):
        raise RuntimeError('Missing R2 account, bucket or access credentials; refusing to fall back to GitHub.')
    return boto3.client('s3',
                        endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
                        aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'],
                        aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'],
                        region_name='auto',
                        config=Config(signature_version='s3v4', retries={'mode': 'standard', 'max_attempts': 3},
                                      request_checksum_calculation='when_required',
                                      response_checksum_validation='when_required')), os.environ['R2_BUCKET']


def validate(config, state, roster):
    if not isinstance(config, dict) or type(config.get('enabled')) is not bool:
        raise ValueError('Invalid monitoring configuration')
    if config.get('refresh_minutes') not in (5, 10, 15, 20) or not isinstance(config.get('competitions'), list):
        raise ValueError('Invalid configured competitions or refresh interval')
    if not isinstance(state, dict) or not isinstance(roster, dict) or not isinstance(roster.get('athletes'), list):
        raise ValueError('Invalid refresh state or roster')
    if any(not isinstance(row, dict) for row in roster['athletes']):
        raise ValueError('Invalid athlete row')
    configured = {str(c['id']) for c in config['competitions']}
    published = {str(c['id']) for c in roster.get('published_competitions', [])}
    if published != configured or any(str(r.get('competition_id')) not in configured for r in roster['athletes']):
        raise ValueError('Configured and published competitions do not match')
    if configured and not roster['athletes']:
        raise ValueError('Configured competitions have no published athlete rows')


class R2Store:
    def __init__(self, client, bucket, root=ROOT):
        self.client, self.bucket, self.root = client, bucket, root
        self.previous = None
        self.etag = None
        self.previous_roster = None

    def _get(self, key):
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        body = response['Body']
        try:
            return body.read(), response['ETag']
        finally:
            body.close()

    def restore(self):
        body, self.etag = self._get(MANIFEST)
        manifest = json.loads(body)
        if manifest.get('schema') != 1 or not KEY_RE.fullmatch(manifest.get('roster_key', '')):
            raise ValueError('Invalid R2 manifest')
        roster_bytes, _ = self._get(manifest['roster_key'])
        if hashlib.sha256(roster_bytes).hexdigest() != manifest['roster_key'].split('/')[1][:-5]:
            raise ValueError('R2 roster integrity check failed')
        roster = json.loads(roster_bytes)
        validate(manifest['config'], manifest['refresh_state'], roster)
        self.previous, self.previous_roster = manifest, roster
        for name, value in zip(FILES, (roster, manifest['config'], manifest['refresh_state'])):
            (self.root / name).write_bytes(json_bytes(value))
        return manifest

    def publish(self, seed=False):
        roster, config, state = (read_json(self.root / name) for name in FILES)
        validate(config, state, roster)
        # A new timestamp alone does not require browsers to re-download the roster.
        same_roster = self.previous_roster is not None and (
            {k:v for k,v in roster.items() if k != 'updated_at'} ==
            {k:v for k,v in self.previous_roster.items() if k != 'updated_at'})
        if same_roster:
            key = self.previous['roster_key']
        else:
            body = json_bytes(roster)
            key = 'rosters/' + hashlib.sha256(body).hexdigest() + '.json'
            self.client.put_object(Bucket=self.bucket, Key=key, Body=body, ContentType='application/json')
        if self.previous and same_roster and config == self.previous['config'] and state == self.previous['refresh_state']:
            print('No new live data to publish.')
            return self.previous
        manifest = {'schema': 1, 'roster_key': key, 'config': config, 'refresh_state': state,
                    'published_at': datetime.now(timezone.utc).isoformat()}
        # Never replace a manifest which changed after our download, even if another
        # writer accidentally targets this bucket. Seed must not replace existing data.
        if not seed and not self.etag:
            raise RuntimeError('Cannot publish without restoring the current manifest')
        condition = {'IfNoneMatch': '*'} if seed else {'IfMatch': self.etag}
        response = self.client.put_object(Bucket=self.bucket, Key=MANIFEST, Body=json_bytes(manifest),
                                          ContentType='application/json', **condition)
        self.etag = response['ETag']
        self.previous = manifest
        if not same_roster:
            self.previous_roster = roster
        print(f'R2 manifest published: {key}; {len(roster["athletes"])} athlete rows.', flush=True)
        # Keep the active roster and the last five versions, plus any <1 hour old
        # (in-flight readers). Never expire the current snapshot while paused.
        try:
            # Cleanup is safe under the workflow's single-writer lock; skip on
            # any publication failure and never delete the manifest.
            objects = []
            for page in self.client.get_paginator('list_objects_v2').paginate(Bucket=self.bucket, Prefix='rosters/'):
                objects.extend(o for o in page.get('Contents', []) if KEY_RE.fullmatch(o['Key']))
            objects.sort(key=lambda o:o['LastModified'], reverse=True)
            cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
            retired = [o['Key'] for o in objects[5:] if o['Key'] != key and o['LastModified'] < cutoff]
            for old in retired:
                self.client.delete_object(Bucket=self.bucket, Key=old)
        except Exception as exc:
            print(f'Warning: roster cleanup deferred ({type(exc).__name__}).')
        return manifest


if __name__ == '__main__':
    # Read-only helper for bracket diagnostics.
    if configured_url():
        R2Store(*connection()).restore()
        print('Restored current R2 snapshot.')
    else:
        print('Legacy GitHub snapshot selected.')
