from bench.data import generate
from portal_rpa.cli import main


def test_validate_exit_codes(tmp_path, capsys):
    good = generate(tmp_path / "g", valid=2, bad_total=0, unknown_po=0)
    bad = generate(tmp_path / "b", valid=1, bad_total=1, unknown_po=0)
    assert main(["validate", str(good)]) == 0
    assert main(["validate", str(bad)]) == 1
    assert "1 of 2 records ready" in capsys.readouterr().out


def test_run_requires_credentials_from_env(tmp_path, monkeypatch):
    monkeypatch.delenv("PORTAL_USERNAME", raising=False)
    monkeypatch.delenv("PORTAL_PASSWORD", raising=False)
    path = generate(tmp_path, valid=1, bad_total=0, unknown_po=0)
    assert main(["run", str(path)]) == 2
