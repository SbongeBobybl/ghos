"""Render production entry. Persistent disk is mounted at /app/var."""
from app import app as application
from deploy.web_access import configure_web_access

#configure_web_access(application)
