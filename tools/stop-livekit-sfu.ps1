# Stop the optional SPECRI LiveKit SFU without deleting its configuration.
# Copyright (C) 2026 darshseraphic — SPDX-License-Identifier: AGPL-3.0-only
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
docker compose -f (Join-Path $projectRoot 'docker-compose.sfu.yml') stop
