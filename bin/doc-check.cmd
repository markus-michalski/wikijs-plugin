@echo off
call "%~dp0run-server.cmd" "%~dp0..\servers\wikijs-mcp-server\doc_check.py" %*
exit /b %ERRORLEVEL%
