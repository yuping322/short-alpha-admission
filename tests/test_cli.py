from __future__ import annotations

import pytest

from short_alpha_admission import __version__
from short_alpha_admission.cli import main


def test_cli_version_uses_package_version(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["short-alpha-admission", "--version"])

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"short-alpha-admission {__version__}"
