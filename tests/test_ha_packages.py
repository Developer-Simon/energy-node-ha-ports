from ha_ports_builder.ha_packages import extra_requirements


def test_adds_bare_package_names(tmp_path):
    (tmp_path / "api.py").write_text("import async_timeout\nfrom yaml import safe_load\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.py").write_text("import voluptuous as vol\n")
    assert extra_requirements(tmp_path, []) == ["PyYAML", "async-timeout", "voluptuous"]


def test_skips_declared_packages(tmp_path):
    (tmp_path / "a.py").write_text("import yaml\nimport async_timeout\n")
    assert extra_requirements(tmp_path, ["pyyaml>=6", "async_timeout==4.0.3"]) == []


def test_ignores_unknown_and_relative_imports(tmp_path):
    (tmp_path / "a.py").write_text("import evil_pkg\nimport os\nfrom .yaml import x\nfrom . import requests\n")
    assert extra_requirements(tmp_path, []) == []


def test_ignores_files_with_syntax_errors(tmp_path):
    (tmp_path / "bad.py").write_text("def (:\n")
    (tmp_path / "a.py").write_text("import requests\n")
    assert extra_requirements(tmp_path, []) == ["requests"]
