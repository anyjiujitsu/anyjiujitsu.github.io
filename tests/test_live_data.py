"""Offline R2, atomicity and pipeline tests with an in-memory S3 substitute."""
import copy
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'opens'))
from live_data import R2Store, json_bytes, read_json
import refresh_pipeline


class FakeS3:
    def __init__(self):
        self.data = {}
        self.counter = 0
        self.fail_manifest = False
    def put_object(self, Bucket, Key, Body, **kw):
        if Key == 'manifest.json' and self.fail_manifest:
            raise RuntimeError('simulated manifest write failure')
        if kw.get('IfNoneMatch') == '*' and Key in self.data:
            raise RuntimeError('already exists')
        if 'IfMatch' in kw and self.data.get(Key, (None,None))[1] != kw['IfMatch']:
            raise RuntimeError('stale writer')
        self.counter += 1
        tag = f'"{self.counter}"'
        self.data[Key] = (Body, tag)
        return {'ETag': tag}
    def get_object(self, Bucket, Key):
        body, tag = self.data[Key]
        return {'Body': io.BytesIO(body), 'ETag': tag}
    def get_paginator(self, name): return self
    def paginate(self, **kw):
        return [{'Contents': [{'Key': k, 'LastModified': datetime.now(timezone.utc)} for k in self.data if k.startswith('rosters/')]}]
    def delete_object(self, Bucket, Key): del self.data[Key]


class TestSnapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.s3 = FakeS3()
        self.cfg = {'enabled':False,'refresh_minutes':5,'competitions':[{'id':'1','name':'Test'}]}
        self.roster = {'athletes':[{'competition_id':'1','name':'Test Athlete','result':''}], 'published_competitions':self.cfg['competitions'],'updated_at':'initial'}
        self.write('config.json',self.cfg)
        self.write('athletes.json',self.roster)
        self.write('refresh-state.json',{})
        self.store().publish(seed=True)
    def write(self,name,value): (self.root/name).write_bytes(json_bytes(value))
    def store(self): return R2Store(self.s3,'test',self.root)
    def manifest(self): return json.loads(self.s3.data['manifest.json'][0])
    def test_seed_is_not_overwrite(self):
        before = self.manifest()
        with self.assertRaises(RuntimeError): self.store().publish(seed=True)
        self.assertEqual(before,self.manifest())
    def test_unchanged_roster_reused(self):
        s=self.store(); s.restore()
        old=self.manifest()['roster_key']
        self.roster['updated_at']='new'
        self.write('athletes.json',self.roster)
        self.write('refresh-state.json',{'last_success_at':'new'})
        s.publish()
        self.assertEqual(old,self.manifest()['roster_key'])
        self.assertEqual('new',self.manifest()['refresh_state']['last_success_at'])
    def test_failed_manifest_keeps_snapshot(self):
        s=self.store(); s.restore()
        before=self.manifest()
        self.roster['athletes'][0]['result']='WIN'
        self.write('athletes.json',self.roster)
        self.s3.fail_manifest=True
        with self.assertRaises(RuntimeError): s.publish()
        self.assertEqual(before,self.manifest())
        self.store().restore()
        self.assertEqual('',read_json(self.root/'athletes.json')['athletes'][0]['result'])
    def test_stale_writer_rejected(self):
        first=self.store(); second=self.store()
        first.restore(); second.restore()
        self.cfg['enabled']=True; self.write('config.json',self.cfg); first.publish()
        self.cfg['enabled']=False; self.cfg['request_id']='stale';self.write('config.json',self.cfg)
        with self.assertRaises(RuntimeError): second.publish()
        self.assertTrue(self.manifest()['config']['enabled'])
    def test_invalid_competition_rejected(self):
        s=self.store(); s.restore()
        self.cfg['competitions']=[{'id':'2','name':'Bad'}]; self.write('config.json',self.cfg)
        with self.assertRaises(ValueError): s.publish()
        self.assertEqual('1',self.manifest()['config']['competitions'][0]['id'])
    def test_successful_update_is_visible(self):
        s=self.store(); s.restore()
        old=self.manifest()['roster_key']
        self.roster['athletes'][0]['result']='WIN'
        self.write('athletes.json',self.roster); s.publish()
        self.assertNotEqual(old,self.manifest()['roster_key'])
        self.store().restore()
        self.assertEqual('WIN',read_json(self.root/'athletes.json')['athletes'][0]['result'])
    def test_pipeline_pause_resume_without_scrape(self):
        with patch.object(refresh_pipeline,'ROOT',self.root), patch.object(refresh_pipeline,'configured_url',return_value='https://example.test'), patch.object(refresh_pipeline,'connection',return_value=(self.s3,'test')), patch.object(refresh_pipeline,'R2Store',side_effect=lambda *args:self.store()), patch.object(refresh_pipeline.subprocess,'run') as run:
            for mode, enabled in [('resume',True),('pause',False)]:
                with patch.dict(os.environ,{'OPENS_MODE':mode,'OPENS_REQUEST_ID':mode}):
                    refresh_pipeline.main()
                self.assertEqual(enabled,self.manifest()['config']['enabled'])
                self.assertEqual(mode,self.manifest()['config']['request_id'])
            run.assert_not_called()
    def test_pipeline_failure_does_not_publish(self):
        before=self.manifest()
        with patch.object(refresh_pipeline,'ROOT',self.root), patch.object(refresh_pipeline,'configured_url',return_value='https://example.test'), patch.object(refresh_pipeline,'connection',return_value=(self.s3,'test')), patch.object(refresh_pipeline,'R2Store',side_effect=lambda *args:self.store()), patch.object(refresh_pipeline.subprocess,'run',side_effect=RuntimeError('scrape failed')), patch.dict(os.environ,{'OPENS_MODE':'refresh'}):
            with self.assertRaises(RuntimeError): refresh_pipeline.main()
        self.assertEqual(before,self.manifest())


if __name__=='__main__': unittest.main()
