from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd


PROJECT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT / "tools" / "data" / "pull_namechange_data.py"


def _module():
    spec = importlib.util.spec_from_file_location("pull_namechange_data_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stock_basic(data_root: Path) -> None:
    path = data_root / "tushare" / "stock_basic" / "static.parquet"
    path.parent.mkdir(parents=True)
    pd.DataFrame({"stock_code": ["sh.688007"]}).to_parquet(path, index=False)


def test_empty_namechange_response_returns_nonzero(tmp_path: Path, monkeypatch) -> None:
    data_root = tmp_path / "data"
    _stock_basic(data_root)
    pro = SimpleNamespace(namechange=lambda **_kwargs: pd.DataFrame())
    monkeypatch.setitem(sys.modules, "tushare", SimpleNamespace(pro_api=lambda: pro))

    result = _module().main(["--data-root", str(data_root), "--stock-code", "sh.688007"])

    assert result == 1
    assert not (data_root / "tushare" / "namechange" / "sh_688007.parquet").exists()


def test_valid_namechange_response_is_written_and_returns_zero(tmp_path: Path, monkeypatch) -> None:
    data_root = tmp_path / "data"
    _stock_basic(data_root)
    frame = pd.DataFrame({
        "ts_code": ["688007.SH"],
        "name": ["光峰科技"],
        "start_date": ["20190722"],
        "end_date": [None],
        "ann_date": ["20190721"],
        "change_reason": ["上市"],
    })
    pro = SimpleNamespace(namechange=lambda **_kwargs: frame.copy())
    monkeypatch.setitem(sys.modules, "tushare", SimpleNamespace(pro_api=lambda: pro))

    result = _module().main(["--data-root", str(data_root), "--stock-code", "sh.688007"])

    output = data_root / "tushare" / "namechange" / "sh_688007.parquet"
    assert result == 0
    assert output.is_file()
    assert pd.read_parquet(output).loc[0, "stock_code"] == "sh.688007"


def test_invalid_existing_history_is_refetched_atomically(tmp_path: Path, monkeypatch) -> None:
    data_root = tmp_path / "data"
    _stock_basic(data_root)
    output = data_root / "tushare" / "namechange" / "sh_688007.parquet"
    output.parent.mkdir(parents=True)
    pd.DataFrame().to_parquet(output, index=False)
    frame = pd.DataFrame({
        "name": ["光峰科技"], "start_date": ["20190722"], "end_date": [None],
    })
    pro = SimpleNamespace(namechange=lambda **_kwargs: frame.copy())
    monkeypatch.setitem(sys.modules, "tushare", SimpleNamespace(pro_api=lambda: pro))

    result = _module().main(["--data-root", str(data_root), "--stock-code", "sh.688007"])

    assert result == 0
    assert len(pd.read_parquet(output)) == 1
    assert not output.with_suffix(".parquet.writing").exists()


def test_negative_request_rate_is_rejected(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    _stock_basic(data_root)

    try:
        _module().main(["--data-root", str(data_root), "--requests-per-minute", "-1"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("negative request rate must be rejected")
