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


# --------------------------------------------------------------------------- #
# Página de GitHub Pages (docs/)
# --------------------------------------------------------------------------- #
def test_pagina_pages_versionada_y_autocontenida():
    from scripts.check_docs import PAGE, check

    assert PAGE.exists(), "falta docs/index.html (GitHub Pages)"
    assert check() == [], "docs/index.html no está al día (ejecuta: python scripts/check_docs.py)"


def test_pagina_pages_tiene_la_explicacion_facil_y_todas_las_secciones():
    from scripts.check_docs import PAGE, REQUIRED_IDS

    html = PAGE.read_text(encoding="utf-8")
    assert "Explicación fácil (para alguien de 10 años)" in html
    assert "para alguien de 10 años" in html
    for section_id in REQUIRED_IDS:
        assert f'id="{section_id}"' in html
    assert f"v{__version__}" in html


# --------------------------------------------------------------------------- #
# Ejecutables de la Release (Windows / Mac)
# --------------------------------------------------------------------------- #
def test_nombres_de_los_ejecutables():
    from scripts.build_exe import asset_name, release_filename

    v = __version__
    assert asset_name(v, "Windows") == f"Mctracker-{v}-Windows"
    assert release_filename(v, "Windows") == f"Mctracker-{v}-Windows.exe"
    assert asset_name(v, "Mac") == f"Mctracker-{v}-Mac"
    assert release_filename(v, "Mac") == f"Mctracker-{v}-Mac.zip"
    assert asset_name(v, "MacIntel") == f"Mctracker-{v}-MacIntel"
    assert release_filename(v, "MacIntel") == f"Mctracker-{v}-MacIntel.zip"
    # Las tres partes (nombre, versión, sistema) van separadas con guiones.
    for label in ("Windows", "Mac", "MacIntel"):
        assert release_filename(v, label).count("-") >= 2


def test_workflow_de_release_existe_y_publica_windows_y_mac():
    workflow = Path(".github/workflows/release.yml")
    assert workflow.exists(), "falta .github/workflows/release.yml"
    text = workflow.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "windows-latest" in text and "macos-latest" in text and "macos-15-intel" in text
    assert "actions/upload-artifact" in text
    assert "scripts/build_exe.py" in text and "scripts/smoke_exe.py" in text
    assert "scripts/publish_release.sh" in text
    assert "contents: write" in text


def test_index_raiz_redirige_a_la_pagina_de_docs():
    from scripts.check_docs import ROOT_INDEX

    assert ROOT_INDEX.exists(), "falta index.html en la raíz"
    html = ROOT_INDEX.read_text(encoding="utf-8")
    assert "docs/index.html" in html
