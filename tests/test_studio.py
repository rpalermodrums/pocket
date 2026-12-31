# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for Pocket Studio launcher, session discovery, deep links and modular skills."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from pocket_music.cli import parser as build_parser
from pocket_music.errors import PocketError
from pocket_music.studio import (
    SCHEMA,
    build_audition_lab_url,
    build_studio_deep_link,
    discover_default_apps_dirs,
    pick_workspace_folder_macos,
    read_studio_session,
    remove_studio_session,
    write_studio_session,
)


def _make_fake_app(root: Path, app_id: str) -> Path:
    app_dir = root / app_id
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "index.html").write_text("<!doctype html><title>Test</title>", encoding="utf-8")
    return app_dir


def test_discover_default_apps_dirs_env_and_sibling(tmp_path: Path) -> None:
    fake_repo = tmp_path / "pocket"
    fake_repo.mkdir()
    sibling_apps = tmp_path / "pocket-apps" / "apps"
    _make_fake_app(sibling_apps, "set-audit")

    # Sibling discovery when env is empty
    found = discover_default_apps_dirs(env={}, package_root=fake_repo, cwd=fake_repo)
    assert found == (sibling_apps.resolve(),)

    # POCKET_APPS_DIR pointing at repo root normalizes to apps/
    env_repo = tmp_path / "custom-apps-repo"
    _make_fake_app(env_repo / "apps", "pad-kit")
    found_env = discover_default_apps_dirs(
        env={"POCKET_APPS_DIR": str(env_repo)},
        package_root=fake_repo,
        cwd=fake_repo,
    )
    assert found_env[0] == (env_repo / "apps").resolve()

    # Missing explicit dir raises PocketError
    with pytest.raises(PocketError, match="Apps directory does not exist"):
        discover_default_apps_dirs([tmp_path / "does-not-exist"])


def test_pick_workspace_folder_macos_success_cancel_and_non_darwin(tmp_path: Path) -> None:
    music_dir = tmp_path / "my-music"
    music_dir.mkdir()

    def fake_ok(cmd, **kwargs):
        assert cmd[0] == "osascript"
        return SimpleNamespace(returncode=0, stdout=f"{music_dir}\n", stderr="")

    picked = pick_workspace_folder_macos(runner=fake_ok, platform="darwin")
    assert picked == music_dir.resolve()

    def fake_cancel(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="User canceled.")

    with pytest.raises(PocketError, match="No workspace folder selected"):
        pick_workspace_folder_macos(runner=fake_cancel, platform="darwin")

    with pytest.raises(PocketError, match="No workspace folder provided"):
        pick_workspace_folder_macos(runner=fake_ok, platform="linux")


def test_studio_session_write_read_stale_and_pid_guarded_remove(tmp_path: Path) -> None:
    state_file = tmp_path / ".pocket" / "studio.json"
    my_pid = os.getpid()
    payload = {
        "schema": SCHEMA,
        "pid": my_pid,
        "url": "http://127.0.0.1:41234/",
        "origin": "http://127.0.0.1:41234",
        "port": 41234,
        "workspaces": [{"alias": "set", "path": str(tmp_path), "read_only": False}],
        "apps": [{"app_id": "set-audit", "title": "Set Audit", "url": "http://127.0.0.1:41234/apps/set-audit/"}],
    }
    write_studio_session(state_file, payload)
    loaded = read_studio_session(state_file, check_alive=True)
    assert loaded is not None
    assert loaded["origin"] == "http://127.0.0.1:41234"

    # Removing with a mismatched PID must not delete our session file
    assert remove_studio_session(state_file, expected_pid=my_pid + 99999) is False
    assert state_file.is_file()

    # Stale PID returns None when check_alive=True
    stale_payload = dict(payload, pid=99999999)
    write_studio_session(state_file, stale_payload)
    assert read_studio_session(state_file, check_alive=True) is None
    assert read_studio_session(state_file, check_alive=False) is not None

    # Removing with matching PID cleans up
    assert remove_studio_session(state_file, expected_pid=99999999) is True
    assert not state_file.exists()


def test_build_studio_deep_link() -> None:
    url = build_studio_deep_link(
        "http://127.0.0.1:43210/",
        "set-audit",
        {
            "build_dir": "builds/set-01",
            "wav": "renders/master.wav",
            "transition": "T02",
            "autorun": True,
            "ignored_empty": "",
            "ignored_none": None,
        },
    )
    assert url.startswith("http://127.0.0.1:43210/apps/set-audit/?")
    assert "build_dir=builds%2Fset-01" in url
    assert "wav=renders%2Fmaster.wav" in url
    assert "transition=T02" in url
    assert "autorun=1" in url
    assert "ignored_empty" not in url
    assert "ignored_none" not in url


def test_build_audition_lab_url_stations_modes_and_validation() -> None:
    url = build_audition_lab_url(
        "http://127.0.0.1:43210/",
        "audition/audition_plan.json",
        station="c",
        transition="T03",
    )
    assert url.startswith("http://127.0.0.1:43210/apps/audition-lab/?")
    assert "audition_plan=audition%2Faudition_plan.json" in url
    assert "station=C" in url
    assert "mode=abx" in url
    assert "transition=T03" in url

    plain = build_audition_lab_url("http://127.0.0.1:1", "plan.json", station="D", mode="AB", app_id="custom")
    assert plain == "http://127.0.0.1:1/apps/custom/?audition_plan=plan.json&station=D&mode=ab"
    assert "transition" not in plain

    with pytest.raises(PocketError, match="Unknown audition station"):
        build_audition_lab_url("http://127.0.0.1:1", "plan.json", station="E")
    with pytest.raises(PocketError, match="Unknown audition mode"):
        build_audition_lab_url("http://127.0.0.1:1", "plan.json", mode="blind")
    with pytest.raises(PocketError, match="audition plan path is required"):
        build_audition_lab_url("http://127.0.0.1:1", "  ")


def test_read_studio_session_rejects_missing_corrupt_and_foreign_files(tmp_path: Path) -> None:
    assert read_studio_session(tmp_path / "absent.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert read_studio_session(bad, check_alive=False) is None
    foreign = tmp_path / "foreign.json"
    foreign.write_text('{"schema": "other/v1", "pid": 1}', encoding="utf-8")
    assert read_studio_session(foreign, check_alive=False) is None
    not_dict = tmp_path / "list.json"
    not_dict.write_text("[]", encoding="utf-8")
    assert read_studio_session(not_dict, check_alive=False) is None
    no_pid = tmp_path / "nopid.json"
    no_pid.write_text(f'{{"schema": "{SCHEMA}"}}', encoding="utf-8")
    assert read_studio_session(no_pid, check_alive=True) is None
    assert read_studio_session(no_pid, check_alive=False) is not None


def test_cli_studio_help_lists_options(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["studio", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for flag in ("--app", "--no-browser", "--port", "--read-only", "--apps-dir", "--app-dir"):
        assert flag in out


def test_cli_parses_studio_subcommand() -> None:
    p = build_parser()
    args = p.parse_args(["studio", "/tmp/music", "--app", "set-audit", "--no-browser", "--port", "0"])
    assert args.command == "studio"
    assert args.workspace_paths == ["/tmp/music"]
    assert args.app == "set-audit"
    assert args.no_browser is True
    assert args.port == 0


def test_modular_domain_skills_exist_and_reference_real_capabilities() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    from pocket_music.capabilities import PUBLIC_CAPABILITIES

    public_names = {row[0] for row in PUBLIC_CAPABILITIES} | {"capabilities_list", "identify_audio", "peek"}
    expected_refs = {
        "pocket-core": ("identify_audio", "capabilities_list", "studio.json"),
        "pocket-dj-set": ("set_render_audit", "set_build_als", "validate_als_integrity", "set-audit"),
        "pocket-pad-kit": ("identify_audio", "stem_extract_eq", "audio_hypotheses", "playable_export", "pad-kit"),
    }
    for skill_name, markers in expected_refs.items():
        skill_path = repo_root / "skills" / skill_name / "SKILL.md"
        assert skill_path.is_file(), f"Missing {skill_path}"
        text = skill_path.read_text(encoding="utf-8")
        for marker in markers:
            assert marker in text
            if "_" in marker and not marker.endswith(".json"):
                assert marker in public_names


def test_dj_set_skill_documents_audition_helper_and_stays_public_safe() -> None:
    text = (Path(__file__).resolve().parents[1] / "skills" / "pocket-dj-set" / "SKILL.md").read_text(encoding="utf-8")
    assert "build_audition_lab_url" in text
    assert "station" in text and "abx" in text
    assert "/Users/" not in text and "~/Music" not in text
