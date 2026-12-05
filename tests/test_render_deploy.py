"""Pure deployment contracts: no app.py import or formal database mutation."""
import base64
import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from flask import Flask
from deploy.web_access import configure_web_access

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'test-only-not-a-real-secret'

def make_app(environ=None):
    app=Flask('deployment-test')
    app.add_url_rule('/',endpoint='home',view_func=lambda:'home')
    app.add_url_rule('/api/runtime/health',endpoint='runtime',view_func=lambda:{'ok':True})
    app.add_url_rule('/api/native/health',endpoint='native',view_func=lambda:{'ok':True})
    app.add_url_rule('/api/compute',endpoint='compute',view_func=lambda:'calculation',methods=['POST'])
    configure_web_access(app,{'HGP_REQUIRE_AUTH':'1','HGP_WEB_USER':'researcher','HGP_WEB_PASSWORD':PASSWORD} if environ is None else environ)
    return app

def auth(user='researcher',password=PASSWORD):
    return {'Authorization':'Basic '+base64.b64encode(f'{user}:{password}'.encode()).decode()}

class RenderDeploymentTest(unittest.TestCase):
    def test_missing_credentials_fail_closed(self):
        with self.assertRaises(RuntimeError):make_app({})
        with self.assertRaises(RuntimeError):make_app({'HGP_WEB_USER':'x','HGP_WEB_PASSWORD':'short'})
    def test_only_lightweight_get_health_is_public(self):
        client=make_app().test_client()
        self.assertEqual(client.get('/api/runtime/health').status_code,200)
        self.assertEqual(client.head('/api/runtime/health').status_code,200)
        self.assertEqual(client.get('/api/native/health').status_code,401)
        self.assertEqual(client.get('/').status_code,401)
        self.assertEqual(client.post('/api/compute').status_code,401)
        self.assertEqual(client.post('/api/runtime/health').status_code,401)
    def test_authorized_team_can_read_and_compute(self):
        client=make_app().test_client()
        self.assertEqual(client.get('/',headers=auth()).status_code,200)
        self.assertEqual(client.post('/api/compute',headers=auth()).status_code,200)
        self.assertEqual(client.get('/api/native/health',headers=auth()).status_code,200)
    def test_bad_auth_never_becomes_internal_error(self):
        client=make_app().test_client()
        for headers in [auth('wrong'),auth(password='wrong'),{'Authorization':'Bearer x'},{'Authorization':'Basic !!!'},auth('','')]:
            response=client.get('/',headers=headers)
            self.assertEqual(response.status_code,401)
            self.assertEqual(response.headers['Cache-Control'],'no-store')
            self.assertIn('Basic realm=',response.headers['WWW-Authenticate'])
    def test_unicode_password_does_not_break_comparison(self):
        client=make_app({'HGP_WEB_USER':'研究','HGP_WEB_PASSWORD':'这是足够长的仅供测试的中文密码不是正式密码'}).test_client()
        self.assertEqual(client.get('/',headers=auth('研究','这是足够长的仅供测试的中文密码不是正式密码')).status_code,200)
    def test_guard_is_render_only(self):
        self.assertNotIn('configure_web_access',(ROOT/'app.py').read_text(encoding='utf-8'))
        self.assertEqual(make_app({'HGP_REQUIRE_AUTH':'0'}).test_client().get('/').status_code,200)
    def test_response_security_headers(self):
        response=make_app().test_client().get('/',headers=auth())
        self.assertEqual(response.headers['X-Content-Type-Options'],'nosniff')
        self.assertEqual(response.headers['Referrer-Policy'],'same-origin')
        self.assertEqual(response.headers['X-Frame-Options'],'SAMEORIGIN')
    def test_gunicorn_uses_single_process_and_render_port(self):
        spec=importlib.util.spec_from_file_location('gunicorn_test',ROOT/'deploy/gunicorn.conf.py')
        mod=importlib.util.module_from_spec(spec)
        with patch.dict(os.environ,{'PORT':'12345'}):spec.loader.exec_module(mod)
        self.assertEqual(mod.bind,'0.0.0.0:12345')
        self.assertEqual(mod.workers,1);self.assertGreaterEqual(mod.threads,4)
        self.assertEqual(mod.worker_class,'gthread');self.assertFalse(mod.preload_app)
    def test_image_never_contains_local_database_or_windows_environment(self):
        docker=(ROOT/'Dockerfile').read_text()
        self.assertNotIn('COPY . ',docker)
        self.assertNotIn('.exe',docker)
        self.assertIn('--self-test',docker);self.assertIn('-pthread',docker)
        self.assertIn('https://download.pytorch.org/whl/cpu',docker)
        ignored=(ROOT/'.dockerignore').read_text().splitlines()
        self.assertIn('var',ignored);self.assertIn('.venv*',ignored)
        self.assertIn('cpp_engine/bin',ignored)

if __name__=='__main__':unittest.main()
