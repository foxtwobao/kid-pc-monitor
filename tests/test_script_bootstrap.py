import shutil
import subprocess
import sys


def copy_src_tree(tmp_path):
    target = tmp_path / "install-root" / "src"
    shutil.copytree("src", target)
    return target


def test_helper_script_runs_from_installed_src_tree(tmp_path):
    src_dir = copy_src_tree(tmp_path)

    result = subprocess.run(
        [sys.executable, str(src_dir / "helper.py"), "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "--command-file" in result.stdout


def test_windows_service_script_reaches_pywin32_check_from_installed_src_tree(tmp_path):
    src_dir = copy_src_tree(tmp_path)

    result = subprocess.run(
        [sys.executable, str(src_dir / "windows_service.py")],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1
    if sys.platform == "win32":
        assert "Usage:" in result.stdout
    else:
        assert "pywin32 is required" in result.stderr


def test_install_script_runs_help_from_archived_tree(tmp_path):
    shutil.copytree("src", tmp_path / "src")
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    shutil.copy2("scripts/install_service.py", scripts_dir / "install_service.py")

    result = subprocess.run(
        [sys.executable, str(scripts_dir / "install_service.py"), "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "--uninstall-token" in result.stdout


def test_uninstall_script_runs_help_from_archived_tree(tmp_path):
    shutil.copytree("src", tmp_path / "src")
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    shutil.copy2("scripts/uninstall_service.py", scripts_dir / "uninstall_service.py")

    result = subprocess.run(
        [sys.executable, str(scripts_dir / "uninstall_service.py"), "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "--token" in result.stdout


def test_macos_agent_script_runs_help_from_installed_src_tree(tmp_path):
    src_dir = copy_src_tree(tmp_path)

    result = subprocess.run(
        [sys.executable, str(src_dir / "macos_agent.py"), "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0


def test_macos_helper_script_runs_help_from_installed_src_tree(tmp_path):
    src_dir = copy_src_tree(tmp_path)

    result = subprocess.run(
        [sys.executable, str(src_dir / "macos_helper.py"), "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0


def test_macos_install_scripts_run_help_from_archived_tree(tmp_path):
    shutil.copytree("src", tmp_path / "src")
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    shutil.copy2("scripts/install_macos_service.py", scripts_dir / "install_macos_service.py")
    shutil.copy2("scripts/uninstall_macos_service.py", scripts_dir / "uninstall_macos_service.py")

    install_result = subprocess.run(
        [sys.executable, str(scripts_dir / "install_macos_service.py"), "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    uninstall_result = subprocess.run(
        [sys.executable, str(scripts_dir / "uninstall_macos_service.py"), "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )

    assert install_result.returncode == 0
    assert "--parent-url" in install_result.stdout
    assert uninstall_result.returncode == 0
    assert "--token" in uninstall_result.stdout
