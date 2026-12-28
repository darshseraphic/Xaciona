"""Regression tests for fixed-width navigation and vertical-only settings scrolling."""
from __future__ import annotations

from tests.helpers import TestClient, app


def test_navigation_and_settings_panes_disable_horizontal_scrolling():
    with TestClient(app) as client:
        response = client.get("/static/style-panels.css?v=sidebar-stable-2")
    assert response.status_code == 200
    css = response.text.replace("\r\n", "\n").replace("\r", "\n")
    assert ".rail {\n  overflow-x: hidden;" in css
    assert ".grouplist {\n  overflow-x: hidden;" in css
    assert ".grouplist.settings-list {\n  width: 100%;\n  overflow-x: hidden;\n  overflow-y: auto;" in css
    assert ".settings-content {\n  overflow-x: hidden;\n  overflow-y: auto;" in css


def test_settings_return_button_fits_sidebar_without_exceeding_its_content_width():
    with TestClient(app) as client:
        response = client.get("/static/style-settings.css?v=sidebar-stable-2")
    assert response.status_code == 200
    css = response.text.replace("\r\n", "\n").replace("\r", "\n")
    assert ".settings-nav-back { min-height: 42px; margin: 10px 8px 2px; font-size: 11px; }" in css


def test_workspace_navigation_has_exact_80px_rail_and_phone_layout_rules():
    with TestClient(app) as client:
        response = client.get("/static/style-workspace-responsive.css?v=media-capsule-filters-2026-12-06-r1")
        page = client.get("/").text
        shell = client.get("/static/app-shell.js?v=chat-actions-2026-12-06-r6").text
    assert response.status_code == 200
    css = response.text.replace("\r\n", "\n").replace("\r", "\n")
    assert "--xaciona-nav-rail: 80px" in css
    assert "grid-template-columns: minmax(0, 1fr) !important" in css
    assert "#nav-archive { display: none !important; }" in css
    assert "grid-template-columns: repeat(5, minmax(0, 1fr))" in css
    assert ".app > .app-nav { display: none !important; }" in css
    assert ".app > .app-mobile-nav {" in css
    assert "@keyframes media-library-enter-from-right" in css
    assert "@keyframes media-library-enter-from-left" in css
    assert "id: \"nav-archive\"" in shell
    assert 'classList.add("chat-open", "media-workspace-open")' in shell
    assert 'style-workspace-nav.css?v=media-capsule-filters-2026-12-06-r1' in page
    assert 'style-workspace-responsive.css?v=media-capsule-filters-2026-12-06-r1' in page
