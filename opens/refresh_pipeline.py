#!/usr/bin/env python3
"""Orchestrate legacy or R2-backed OPENS refreshes without touching scraper logic."""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from live_data import ROOT, R2Store, configured_url, connection, read_json, json_bytes


def main():
    mode = os.getenv('OPENS_MODE', 'refresh') or 'refresh'
    if mode not in ('refresh', 'seed', 'export', 'pause', 'resume'):
        raise ValueError('Invalid operation')
    live = bool(configured_url())
    if mode == 'seed':
        if live:
            raise RuntimeError('Seed only before activation; never replace a live manifest.')
        if read_json(ROOT / 'config.json')['enabled']:
            raise RuntimeError('Pause monitoring before seeding R2.')
        R2Store(*connection()).publish(seed=True)
        return
    if mode == 'export' and not live:
        raise RuntimeError('Export requires R2 mode.')
    store = R2Store(*connection()) if live else None
    if store:
        store.restore()  # Do not fall back to old GitHub files on any R2 failure.
    if mode == 'export':
        print('Latest snapshot restored for workflow artifact.')
        return
    if mode in ('pause', 'resume'):
        config = read_json(ROOT / 'config.json')
        if not config['competitions']:
            raise RuntimeError('No active competitions configured.')
        config['enabled'] = mode == 'resume'
        config['updated_at'] = datetime.now(timezone.utc).isoformat()
        config['request_id'] = os.getenv('OPENS_REQUEST_ID', '')
        (ROOT / 'config.json').write_bytes(json_bytes(config))
    else:
        before = (ROOT / 'config.json').read_bytes()
        subprocess.run([sys.executable, str(ROOT / 'run_if_due.py')], check=True)
        if os.getenv('OPENS_CANDIDATE_B64') and (ROOT / 'config.json').read_bytes() != before:
            config = read_json(ROOT / 'config.json')
            config['request_id'] = os.getenv('OPENS_REQUEST_ID', '')
            (ROOT / 'config.json').write_bytes(json_bytes(config))
    if store:
        store.publish()  # only reached after a successful, validated scrape/control change


if __name__ == '__main__':
    main()
