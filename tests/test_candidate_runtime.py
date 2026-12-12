from importlib.metadata import PackageNotFoundError

import pytest

from supplypulse.models import candidate


@pytest.mark.parametrize("distribution", ["xgboost", "xgboost-cpu"])
def test_candidate_records_xgboost_version(monkeypatch, distribution):
    def lookup(name):
        if name == distribution:
            return "3.1.2"
        raise PackageNotFoundError(name)

    monkeypatch.setattr(candidate.importlib.metadata, "version", lookup)
    assert candidate._runtime_version("xgboost") == "3.1.2"
    with pytest.raises(PackageNotFoundError):
        candidate._runtime_version("pandas")


def test_candidate_requires_installed_distribution(monkeypatch):
    def missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(candidate.importlib.metadata, "version", missing)
    with pytest.raises(PackageNotFoundError, match="xgboost-cpu"):
        candidate._runtime_version("xgboost")
