"""Release packaging guards.

Auto-update silently broke because the installer's filename contained
spaces: GitHub rewrites those to dots when it stores the asset, while
electron-builder writes them as hyphens into latest.yml. The updater then
requested a file that did not exist and every update failed with a generic
"update failed". These assertions keep that from coming back.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

DESKTOP_PKG = (Path(__file__).resolve().parents[3]
               / "apps" / "desktop" / "package.json")


@pytest.fixture(scope="module")
def build_cfg() -> dict:
    if not DESKTOP_PKG.exists():
        pytest.skip("desktop package.json not present")
    return json.loads(DESKTOP_PKG.read_text(encoding="utf-8"))["build"]


def test_installer_filename_has_no_spaces(build_cfg):
    """A space anywhere in artifactName desynchronises latest.yml from the
    uploaded asset name, which 404s every auto-update."""
    names = [build_cfg.get("artifactName"),
             build_cfg.get("nsis", {}).get("artifactName")]
    assert any(names), "artifactName must be set explicitly — the " \
        "electron-builder default contains spaces"
    for n in filter(None, names):
        assert " " not in n, f"artifactName {n!r} contains a space"
        assert "${version}" in n and "${ext}" in n, \
            f"artifactName {n!r} must stay version/extension templated"
    # both places must agree, or which one wins depends on the target
    set_names = {n for n in names if n}
    assert len(set_names) == 1, f"conflicting artifactName values: {set_names}"


def test_publishes_to_github_so_latest_yml_is_generated(build_cfg):
    publish = build_cfg.get("publish")
    provider = (publish or {}).get("provider") if isinstance(publish, dict) \
        else (publish or [{}])[0].get("provider")
    assert provider == "github"


def test_updates_preserve_the_workspace(build_cfg):
    """In-place updates must never wipe the user's projects/assets."""
    assert build_cfg.get("nsis", {}).get("deleteAppDataOnUninstall") is False


def test_start_page_is_never_served_from_cache(workspace, tmp_path, monkeypatch):
    """v1.2.23: after updating, the cached start page of the old build pointed
    at screens that no longer existed, so the nav buttons did nothing."""
    from fastapi.testclient import TestClient
    from app.main import create_app
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("<html></html>")
    monkeypatch.setenv("MITY_UI_DIST", str(ui))
    with TestClient(create_app()) as c:
        for path in ("/", "/settings", "/index.html"):
            assert c.get(path).headers["cache-control"] == "no-cache"
    main_js = Path(__file__).resolve().parents[3] / "apps/desktop/electron/main.js"
    text = main_js.read_text(encoding="utf-8")
    assert text.index("clearCache()") < text.index("await mainWin.loadURL(")


def test_the_interface_server_stays_inside_its_folder(workspace, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("start", encoding="utf-8")
    (ui / "favicon.svg").write_text("icon", encoding="utf-8")
    secret = tmp_path / "local_settings.json"
    secret.write_text("SECRET", encoding="utf-8")
    monkeypatch.setenv("MITY_UI_DIST", str(ui))
    client = TestClient(create_app())
    assert client.get("/favicon.svg").text == "icon"
    for path in ("/%2e%2e/local_settings.json", "/..%5clocal_settings.json",
                 "/" + secret.as_posix(), "/%2f" + secret.as_posix()):
        assert "SECRET" not in client.get(path).text, path
    # a website that points its own domain at this computer
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400


def test_every_source_file_can_reach_the_release():
    """The release is built from git: a file hidden by .gitignore works here
    and is missing there."""
    import shutil
    import subprocess
    root = Path(__file__).resolve().parents[3]
    if not shutil.which("git") or not (root / ".git").exists():
        pytest.skip("not a git checkout")
    hidden = subprocess.run(
        ["git", "ls-files", "--others", "--ignored", "--exclude-standard", "--",
         "apps/studio-api/app", "apps/studio-ui/src", "apps/desktop/src"],
        cwd=root, capture_output=True, text=True, check=True).stdout.split()
    assert [f for f in hidden if "__pycache__" not in f] == []


def test_dev_install_has_everything_the_app_install_has():
    import re
    api = Path(__file__).resolve().parents[1]

    def names(file):
        return {re.split(r"[<>=\[]", line)[0].strip().lower()
                for line in (api / file).read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")}
    assert names("requirements-core.txt") <= names("requirements.txt")


def test_everything_the_installer_copies_exists(build_cfg):
    """A renamed requirements file would only fail while building a release.
    The interface, Python and the starter sounds are added by that build."""
    built = {"../studio-ui/dist", "runtime", "seed"}
    sources = {r["from"] for r in build_cfg["extraResources"]} - built
    assert all((DESKTOP_PKG.parent / s).exists() for s in sources), sources
    # the singing voice is installed later, from inside the installed app
    from app.services.singer.install import REQUIREMENTS
    assert f"../studio-api/{REQUIREMENTS.name}" in sources
    targets = {r["from"]: r["to"] for r in build_cfg["extraResources"]}
    assert targets["../studio-api/app"] == "backend/app"
    assert targets[f"../studio-api/{REQUIREMENTS.name}"] == \
        f"backend/{REQUIREMENTS.name}"
