import hashlib
from io import BytesIO
from pathlib import Path
import zipfile

import pytest

from src.agent_update import apply_agent_package, is_newer_version


def make_package() -> bytes:
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("src/version.py", 'AGENT_VERSION = "2.0.0"\n')
        archive.writestr("src/agent_polling.py", "# updated\n")
        archive.writestr("scripts/install.py", "# updated\n")
        archive.writestr("requirements.txt", "pytest\n")
        archive.writestr("tzdata/__init__.py", "# bundled timezone data\n")
        archive.writestr("tzdata/zoneinfo/Asia/Shanghai", "timezone-bytes")
    return output.getvalue()


def test_version_comparison_is_numeric():
    assert is_newer_version("1.10.0", "1.9.9") is True
    assert is_newer_version("1.0.0", "1.0.0") is False


def test_apply_agent_package_replaces_code_and_preserves_data(tmp_path):
    program_dir = tmp_path / "program"
    (program_dir / "src").mkdir(parents=True)
    (program_dir / "src" / "old.py").write_text("old", encoding="utf-8")
    (program_dir / "data").mkdir()
    (program_dir / "data" / "policy.json").write_text("{}", encoding="utf-8")
    package = make_package()

    apply_agent_package(package, hashlib.sha256(package).hexdigest(), program_dir)

    assert not (program_dir / "src" / "old.py").exists()
    assert (program_dir / "src" / "agent_polling.py").read_text(encoding="utf-8") == "# updated\n"
    assert (program_dir / "data" / "policy.json").exists()
    assert (program_dir / "tzdata" / "zoneinfo" / "Asia" / "Shanghai").read_text() == "timezone-bytes"


def test_apply_agent_package_rejects_wrong_hash(tmp_path):
    with pytest.raises(ValueError, match="checksum"):
        apply_agent_package(make_package(), "wrong", tmp_path / "program")
