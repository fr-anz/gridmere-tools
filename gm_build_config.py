"""Build-time configuration for Gridmere Fisher.

In source/dev mode, licensing is off unless GMF_LICENSE_API_URL is set.
build_windows.py injects your Cloudflare Worker URL and Ed25519 public key
with LICENSE_REQUIRED = True when compiling the release .exe.
"""
APP_VERSION = '1.0.0'
LICENSE_REQUIRED = False
LICENSE_API_URL = ''
LICENSE_PUBLIC_KEY = ''
