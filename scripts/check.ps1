# Run every quality gate: formatting, lint (PEP 8 + docstrings), strict typing, tests.
# Usage: .\scripts\check.ps1     (exits non-zero on the first failure)
$ErrorActionPreference = "Stop"
$py = Join-Path $PSScriptRoot "..\.venv\Scripts"

& "$py\ruff.exe" format --check hotel tests; if ($LASTEXITCODE) { exit $LASTEXITCODE }
& "$py\ruff.exe" check hotel tests;          if ($LASTEXITCODE) { exit $LASTEXITCODE }
& "$py\mypy.exe";                            if ($LASTEXITCODE) { exit $LASTEXITCODE }
& "$py\python.exe" -m pytest -q;             if ($LASTEXITCODE) { exit $LASTEXITCODE }
Write-Host "all checks passed" -ForegroundColor Green
