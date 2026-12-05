"""Optional shared-password access for single-team demonstrations over HTTPS.

This is not multi-tenant authorization. No secrets are included in the image.
Local app.py startup is unchanged; only the Render WSGI entry uses this guard.
"""
import hmac
import os
from flask import request, Response


def configure_web_access(app, environ=None):
    env = os.environ if environ is None else environ
    required = str(env.get('HGP_REQUIRE_AUTH', '1')) == '1'
    username = str(env.get('HGP_WEB_USER', '')).strip()
    password = str(env.get('HGP_WEB_PASSWORD', ''))
    if required and (not username or len(password) < 16):
        raise RuntimeError('Set HGP_WEB_USER and HGP_WEB_PASSWORD (at least 16 characters) before exposing this service.')
    if not required:
        return

    @app.before_request
    def restrict_demo_access():
        if request.path == '/api/runtime/health' and request.method in {'GET', 'HEAD'}:
            return None
        auth = request.authorization
        valid_user = hmac.compare_digest(((auth.username or '') if auth and auth.type == 'basic' else '').encode('utf-8'), username.encode('utf-8'))
        valid_password = hmac.compare_digest(((auth.password or '') if auth and auth.type == 'basic' else '').encode('utf-8'), password.encode('utf-8'))
        if valid_user and valid_password:
            return None
        return Response('Authentication required.', 401, headers={
            'WWW-Authenticate': 'Basic realm="Hydrogen Workbench", charset="UTF-8"',
            'Cache-Control': 'no-store',
        })

    @app.after_request
    def protect_headers(response):
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('Referrer-Policy', 'same-origin')
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        return response
