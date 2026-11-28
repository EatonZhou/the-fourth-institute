@echo off
if not defined PORTAL_TOOLING_PYTHON set "PORTAL_TOOLING_PYTHON=python"
"%PORTAL_TOOLING_PYTHON%" "%~dp0portal_uv.py" %*
