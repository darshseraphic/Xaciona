"""Regression tests for fast, cacheable frontend asset delivery."""
from __future__ import annotations

import re

from tests.helpers import TestClient, app


def test_homepage_links_split_stylesheets_directly_in_cascade_order():
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200
    html = response.text
    expected = [
        "/static/style-base.css?v=poll-feature-2026-12-06-r8",
        "/static/style-theme.css?v=poll-feature-2026-12-06-r8",
        "/static/style-settings.css?v=poll-feature-2026-12-06-r8",
        "/static/style-account-controls.css?v=poll-feature-2026-12-06-r8",
        "/static/style-security.css?v=login-twofactor-centered-2026-12-06-r1",
        "/static/style-panels.css?v=identity-dialog-centered-2026-12-06-r1",
    ]
    positions = [html.index(url) for url in expected]
    assert positions == sorted(positions)
    assert "rel=\"stylesheet\" href=\"/static/style.css" not in html


def test_application_scripts_are_deferred_and_execute_in_dependency_order():
    with TestClient(app) as client:
        html = client.get("/").text
    script_tags = re.findall(r"<script\b[^>]*src=\"([^\"]+)\"[^>]*>", html)
    app_scripts = [src for src in script_tags if "/app-" in src]
    assert len(app_scripts) == 16
    for src in app_scripts:
        tag = next(tag for tag in re.findall(r"<script\b[^>]*>", html) if src in tag)
        assert re.search(r"\bdefer\b", tag), f"script is not deferred: {src}"
    assert app_scripts[0].startswith("/static/app-foundation.js")
    assert any(src.startswith("/static/app-media-library.js") for src in app_scripts)
    assert next(i for i, src in enumerate(app_scripts) if src.startswith("/static/app-shell.js")) < next(i for i, src in enumerate(app_scripts) if src.startswith("/static/app-media-library.js"))
    assert next(i for i, src in enumerate(app_scripts) if src.startswith("/static/app-media-library.js")) < next(i for i, src in enumerate(app_scripts) if src.startswith("/static/app-conversation.js"))
    assert any(src.startswith("/static/app-server-audit.js") for src in app_scripts)
    assert next(i for i, src in enumerate(app_scripts) if src.startswith("/static/app-server-audit.js")) < next(i for i, src in enumerate(app_scripts) if src.startswith("/static/app-user-settings.js"))
    assert app_scripts[-1].startswith("/static/app-admin-dialogs.js")


def test_versioned_css_and_javascript_assets_have_immutable_cache_headers():
    with TestClient(app) as client:
        for path in (
            "/static/style-base.css?v=poll-feature-2026-12-06-r8",
            "/static/style-theme.css?v=poll-feature-2026-12-06-r8",
            "/static/app-foundation.js?v=workspace-nav-responsive-2026-12-06-r2",
            "/static/app-shell.js?v=workspace-nav-responsive-2026-12-06-r2",
            "/static/app-conversation.js?v=workspace-nav-responsive-2026-12-06-r2",
            "/static/app-message-rendering.js?v=workspace-nav-responsive-2026-12-06-r2",
            "/static/app-user-settings.js?v=workspace-nav-responsive-2026-12-06-r2",
            "/static/app-deactivation-calendar.js?v=poll-feature-2026-12-06-r8",
            "/static/app-server-audit.js?v=security-layer-6-2026-12-06-r1",
            "/static/app-auth.js?v=workspace-nav-responsive-2026-12-06-r2",
            "/static/app-media-library.js?v=workspace-nav-responsive-2026-12-06-r2",
            "/static/style-workspace-nav.css?v=workspace-nav-responsive-2026-12-06-r2",
            "/static/style-workspace-responsive.css?v=workspace-nav-responsive-2026-12-06-r2",
            "/static/style-security.css?v=login-twofactor-centered-2026-12-06-r1",
        ):
            response = client.get(path)
            assert response.status_code == 200, (path, response.text[:200])
            assert response.headers.get("cache-control") == "public, max-age=31536000, immutable"
            assert response.content


def test_unversioned_static_assets_receive_short_cache_policy():
    with TestClient(app) as client:
        response = client.get("/static/theme-init.js")
    assert response.status_code == 200
    assert response.headers.get("cache-control") == "public, max-age=3600"


def test_login_twofactor_view_has_centered_layout_hooks():
    with TestClient(app) as client:
        page = client.get("/").text
        script = client.get("/static/app-auth.js?v=workspace-nav-responsive-2026-12-06-r2").text
        styles = client.get("/static/style-security.css?v=login-twofactor-centered-2026-12-06-r1").text
    assert 'class: "auth-twofactor-form"' in script
    assert 'auth-twofactor-title' in script
    for selector in (
        ".auth-twofactor-title",
        ".auth-twofactor-form .auth-helper",
        ".auth-twofactor-form .auth-twofactor-field > span",
        ".auth-twofactor-form .auth-twofactor-field input",
        ".auth-twofactor-form .auth-recovery-toggle",
        ".auth-twofactor-form .auth-back",
    ):
        assert selector in styles
    assert "login-twofactor-centered-2026-12-06-r1" in page
