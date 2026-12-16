"""La versión debe estar sincronizada entre paquete, pyproject.toml y README."""

from pathlib import Path

from mctracker import __version__
from scripts.sync_version import bump, find_mismatches, read_package_version, sync_readme, sync_pyproject


def test_version_sincronizada_en_todo_el_repo():
    assert read_package_version() == __version__
    assert find_mismatches(__version__) == []


def test_readme_muestra_la_version_al_principio():
    lines = Path("README.md").read_text(encoding="utf-8").splitlines()
    # El título (# ...) seguido de la línea de versión
    assert lines[0].startswith("# ")
    assert lines[1].strip() == ""
    assert lines[2].startswith(f"**Versión {__version__}**")
    assert any(line.startswith(f"**Novedades en {__version__}**") for line in lines[:10])


def test_bump_semantico():
    assert bump("0.2.0", "patch") == "0.2.1"
    assert bump("0.2.0", "minor") == "0.3.0"
    assert bump("0.2.0", "major") == "1.0.0"
    assert bump("1.9.9", "minor") == "1.10.0"


def test_sync_readme_y_pyproject_en_copia(tmp_path: Path):
    readme = tmp_path / "README.md"
    readme.write_text(
        "# mctracker — Prueba\n\n"
        "**Versión 0.0.1** · Python 3.11+ · SQLite\n\n"
        "**Novedades en 0.0.1**: algo\n\n"
        "```bash\nmctracker --version                  # mctracker 0.0.1\n```\n",
        encoding="utf-8",
    )
    assert sync_readme("1.2.3", path=readme) is True
    text = readme.read_text(encoding="utf-8")
    assert "**Versión 1.2.3** · Python 3.11+" in text
    assert "**Novedades en 1.2.3**:" in text
    assert "# mctracker 1.2.3" in text
    assert "0.0.1" not in text
    assert sync_readme("1.2.3", path=readme) is False  # ya estaba al día

    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "mctracker"\nversion = "0.0.1"\n', encoding="utf-8")
    assert sync_pyproject("1.2.3", path=pyproject) is True
    assert 'version = "1.2.3"' in pyproject.read_text(encoding="utf-8")
    assert sync_pyproject("1.2.3", path=pyproject) is False
