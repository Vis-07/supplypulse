"""Unit tests for generator calibration on DataCo/Olist and scipy two-sample KS test."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from supplypulse.data_gen.calibration import (
    compare_generator_realism,
    fit_dataco_parameters,
    fit_olist_delay_parameters,
    get_calibrated_archetypes,
)
from supplypulse.ingestion.common import find_file


def test_fit_dataco_parameters_real_data():
    """Empirical calibration fits real parameters from DataCo CSV."""
    cal = fit_dataco_parameters(sample_size=5000)
    assert "overall_bias" in cal
    assert "overall_sigma" in cal
    assert "overall_late_rate" in cal
    assert "tiers" in cal

    assert 0.0 <= cal["overall_late_rate"] <= 1.0
    assert cal["overall_bias"] > 0.0
    assert cal["overall_sigma"] > 0.0

    # Ensure shipping modes are populated
    tiers = cal["tiers"]
    assert len(tiers) >= 1
    for mode, tc in tiers.items():
        assert tc.shipping_tier == mode
        assert tc.sigma > 0.0
        assert 0.0 <= tc.late_rate <= 1.0


def test_fit_olist_delay_parameters_real_data():
    """Empirical calibration fits real delivery delays from Olist CSV."""
    cal = fit_olist_delay_parameters(sample_size=5000)
    assert "median_delay_days" in cal
    assert "std_delay_days" in cal
    assert "late_delivery_share" in cal

    assert 0.0 <= cal["late_delivery_share"] <= 1.0
    assert cal["std_delay_days"] > 0.0


def test_get_calibrated_archetypes():
    """Calibrated archetypes derive realistic parameters across reliability classes."""
    archetypes = get_calibrated_archetypes()
    for arch in ["reliable", "average", "volatile", "deteriorating"]:
        assert arch in archetypes
        entry = archetypes[arch]
        assert "sigma" in entry
        assert "bias" in entry
        assert "p_partial" in entry
        assert "fin" in entry

    # Reliable archetype should have lower variance and lower partial delivery rate than volatile
    assert archetypes["reliable"]["sigma"] < archetypes["volatile"]["sigma"]
    assert archetypes["reliable"]["p_partial"] < archetypes["volatile"]["p_partial"]
    assert archetypes["reliable"]["fin"][0] > archetypes["volatile"]["fin"][0]


def test_compare_generator_realism_ks_test():
    """compare_generator_realism executes real scipy.stats.ks_2samp two-sample test."""
    try:
        find_file("dataco", "DataCoSupplyChainDataset.csv")
    except FileNotFoundError:
        pytest.skip("DataCo raw archive missing under data/raw/dataco/")
    rng = np.random.default_rng(42)
    synthetic_delays = rng.normal(0.5, 1.5, size=200)
    sim_df = pd.DataFrame({"delay_days": synthetic_delays})

    comparison = compare_generator_realism(sim_df)
    assert "generator" in comparison
    assert "real_dataco_benchmark" in comparison
    assert "kolmogorov_smirnov_test" in comparison

    ks = comparison["kolmogorov_smirnov_test"]
    assert "dataco_ks_statistic" in ks
    assert "dataco_ks_pvalue" in ks
    assert 0.0 <= ks["dataco_ks_statistic"] <= 1.0
    assert 0.0 <= ks["dataco_ks_pvalue"] <= 1.0

